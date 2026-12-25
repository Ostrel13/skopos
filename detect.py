"""Step 3: flag moving ships that go silent, and explain each flag.

A flag is a question, not an accusation. The rule, in full:

  Flagged   if the ship was moving when last heard, its last two positions
            confirm that, and we then listened for
            the next hour without hearing it. If this app was closed or the
            feed was down during that hour, the ship is not flagged.
  Low       if we cannot show that receivers covered the area. Being out of
            range is then the simplest explanation.
  Medium    if other ships were heard both where it vanished and where it was
            heading, so being out of range is less likely.
  High      if it is Medium and is a tanker. This means "look at this first",
            not "this ship is guilty".

Then it drops one level for each strong innocent explanation:
  - it was arriving at or leaving a port
  - another ship also vanished close by, which suggests the edge of coverage.
    Two levels if ships are often lost there: at least OFTEN_SHIPS others, and
    OFTEN_SHARE of all the ships that sailed within COVER_KM
  - it came back with a false position that other ships were also given, so GPS
    interference hit it
  - it is a small or service craft, or its type is unknown

It is always Low if the ship came back having kept its speed. It then almost
certainly just sailed through a gap in coverage. It is also always Low if it
vanished in or just before a known dead zone (see coverage.py), or if the last
position itself was a known false one (see spoof.py).

It rises one level if the ship came back further away than it can sail, going by
the highest speed we have ever recorded for it.

It rises one level if the ship is on a sanctions list, unless it is Low because
it may just have been out of range.

Most Low silences say more about the receivers than about the ship. Those are
"set aside": still saved, listed and open to your verdict, but not counted as
alerts. Never set aside: sanctioned ships, ships on your watchlist, and
anything above Low.
"""
import bisect
import json
import math

import sanctions

SILENT_AFTER = 60 * 60    # seconds of listening without a signal
MOVING_SPEED = 3          # knots; stopped ships often switch off for normal reasons
LOOK_BACK = 48 * 3600     # only consider ships last heard within this many seconds
COVER_KM = 15             # how close another ship must be to show receivers work there
COVER_SHIPS = 3           # how many other ships are needed to show that
CLUSTER_KM = 30           # another ship vanishing this close suggests a coverage edge
OFTEN_SHIPS = 3           # at least this many others lost close by ...
OFTEN_SHARE = 0.1         # ... and this share of the traffic, means ships are often lost there
SAME_SPEED = 0.15         # a ship that comes back within this share of its old speed kept going
NEARBY_KM = 5             # a ship that comes back this close may just have stopped
TOO_FAST = 1.2            # allow this much over its top recorded speed
REAL_SPEED = 40           # knots; ignore faster readings when looking for its top speed
PORT_KM = 60              # mention an oil port if it is this close
ARRIVAL_KM = 15           # this close, the ship was probably arriving or leaving
MAX_CHECK_GAP = 120       # longer gaps between checks mean we were not listening

OIL_PORTS = {
    "Primorsk": (60.34, 28.72),
    "Ust-Luga": (59.68, 28.40),
    "Vysotsk": (60.62, 28.57),
}

SCHEMA = """
CREATE INDEX IF NOT EXISTS positions_by_time ON positions (heard);
CREATE TABLE IF NOT EXISTS silences (
    ship_id INTEGER, start REAL, lat REAL, lon REAL, speed REAL, course REAL,
    facts TEXT, back REAL, back_lat REAL, back_lon REAL,
    PRIMARY KEY (ship_id, start)) WITHOUT ROWID;
"""


def distance_km(lat1, lon1, lat2, lon2):
    a, b = math.radians(lat1), math.radians(lat2)
    h = (math.sin((b - a) / 2) ** 2
         + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 12742 * math.asin(math.sqrt(h))


def move(lat, lon, course, km):
    """Return the point reached by travelling km along a course."""
    angle = math.radians(course)
    return (lat + km * math.cos(angle) / 111.2,
            lon + km * math.sin(angle) / (111.2 * math.cos(math.radians(lat))))


class Listening:
    """Works out how long we were really listening between two times."""

    def __init__(self, db, since, region):
        self.times = [t for (t,) in db.execute(
            "SELECT time FROM listening WHERE region = ? AND time >= ? ORDER BY time",
            (region, since))]
        self.totals = [0]
        for a, b in zip(self.times, self.times[1:]):
            self.totals.append(self.totals[-1] + (b - a if b - a <= MAX_CHECK_GAP else 0))

    def seconds(self, start, end):
        first = bisect.bisect_left(self.times, start)
        last = bisect.bisect_right(self.times, end) - 1
        return self.totals[last] - self.totals[first] if last > first else 0


def listen_everywhere(db, since):
    return {region: Listening(db, since, region) for region in ("baltic", "aegean")}


def others_heard(db, ship_id, lat, lon, start):
    """Count other ships heard near a point during the first hour of silence."""
    dlat = COVER_KM / 111.2
    dlon = dlat / math.cos(math.radians(lat))
    rows = db.execute(
        "SELECT ship_id, lat, lon FROM positions WHERE heard BETWEEN ? AND ? AND ship_id != ?"
        " AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
        (start, start + SILENT_AFTER, ship_id, lat - dlat, lat + dlat, lon - dlon, lon + dlon))
    return len({i for i, a, b in rows if distance_km(lat, lon, a, b) <= COVER_KM})


def is_aircraft(ship_id):
    """Rescue aircraft also broadcast on AIS, with IDs that start with 111."""
    return len(str(ship_id)) == 9 and str(ship_id).startswith("111")


def really_moved(db, ship_id, start):
    """Check movement from positions, since the reported speed can be wrong."""
    points = db.execute("SELECT heard, lat, lon FROM positions WHERE ship_id = ? AND heard <= ?"
                        " ORDER BY heard DESC LIMIT 2", (ship_id, start)).fetchall()
    if len(points) < 2 or is_aircraft(ship_id):
        return False
    (t2, *b), (t1, *a) = points
    return distance_km(*a, *b) / 1.852 / ((t2 - t1) / 3600) >= MOVING_SPEED / 2


def gather_facts(db, ship_id, lat, lon, speed, course, start):
    """Record the evidence as it stood when the ship was flagged."""
    ahead = None
    if course is not None:
        ahead = others_heard(db, ship_id, *move(lat, lon, course, speed * 1.852 / 2), start)
    port, km = min(((name, distance_km(lat, lon, *at)) for name, at in OIL_PORTS.items()),
                   key=lambda item: item[1])
    return {"near": others_heard(db, ship_id, lat, lon, start), "ahead": ahead,
            "port": port, "port_km": round(km)}


def detect(db, now):
    """Close silences that have ended, then look for new ones."""
    # Drop flags saved by an earlier version that fail the movement check
    for ship_id, start in db.execute("SELECT ship_id, start FROM silences").fetchall():
        if not really_moved(db, ship_id, start):
            with db:
                db.execute("DELETE FROM silences WHERE ship_id = ? AND start = ?", (ship_id, start))

    open_ones = db.execute("SELECT ship_id, start FROM silences WHERE back IS NULL").fetchall()
    for ship_id, start in open_ones:
        back = db.execute("SELECT heard, lat, lon FROM positions WHERE ship_id = ? AND heard > ?"
                          " ORDER BY heard LIMIT 1", (ship_id, start)).fetchone()
        if back:
            with db:
                db.execute("UPDATE silences SET back = ?, back_lat = ?, back_lon = ?"
                           " WHERE ship_id = ? AND start = ?", (*back, ship_id, start))

    listening = listen_everywhere(db, now - LOOK_BACK)
    quiet = db.execute(
        "SELECT ship_id, last_heard, region FROM ships WHERE last_heard BETWEEN ? AND ?",
        (now - LOOK_BACK, now - SILENT_AFTER)).fetchall()
    for ship_id, start, region in quiet:
        # We must have been listening right through the first hour. Otherwise the
        # ship may just have sailed off while this app was closed.
        if listening[region].seconds(start, start + SILENT_AFTER) < SILENT_AFTER * 0.9:
            continue
        if db.execute("SELECT 1 FROM silences WHERE ship_id = ? AND start = ?",
                      (ship_id, start)).fetchone():
            continue
        last = db.execute("SELECT lat, lon, speed, course FROM positions WHERE ship_id = ?"
                          " ORDER BY heard DESC LIMIT 1", (ship_id,)).fetchone()
        if (not last or (last[2] or 0) < MOVING_SPEED
                or not really_moved(db, ship_id, start)):
            continue
        facts = gather_facts(db, ship_id, *last, start)
        with db:
            db.execute("INSERT INTO silences (ship_id, start, lat, lon, speed, course, facts)"
                       " VALUES (?,?,?,?,?,?,?)", (ship_id, start, *last, json.dumps(facts)))


def kept_speed(s):
    """True if a ship that came back had kept roughly the speed it left with."""
    if not s["back"]:
        return False
    return abs(average_speed(s) - s["speed"]) <= SAME_SPEED * s["speed"]


def average_speed(s):
    """Knots needed to get from where it vanished to where it came back, in a straight line."""
    km = distance_km(s["lat"], s["lon"], s["back_lat"], s["back_lon"])
    return km / 1.852 / ((s["back"] - s["start"]) / 3600)


def too_far(s):
    """True if it came back further away than its top recorded speed allows."""
    return bool(s["back"]) and average_speed(s) > s["top_speed"] * TOO_FAST + 2


CELL = 0.05               # degrees; the grid used to count passing ships


def count_traffic(db, now):
    """Return {grid square: ships that sailed through it}, to compare silences with."""
    cells = {}
    for ship_id, row, column in db.execute(
            "SELECT DISTINCT ship_id, CAST(lat / ? AS INTEGER), CAST(lon / ? AS INTEGER) FROM positions"
            " WHERE heard > ? AND speed BETWEEN ? AND ?", (CELL, CELL, now - LOOK_BACK, MOVING_SPEED, REAL_SPEED)):
        cells.setdefault((row, column), set()).add(ship_id)
    return cells


def passing(traffic, ship_id, lat, lon):
    """How many other ships sailed within COVER_KM."""
    ships = set()
    high, wide = COVER_KM / 111.2, COVER_KM / 111.2 / math.cos(math.radians(lat))
    for row in range(int((lat - high) / CELL), int((lat + high) / CELL) + 1):
        for column in range(int((lon - wide) / CELL), int((lon + wide) / CELL) + 1):
            if distance_km(lat, lon, (row + .5) * CELL, (column + .5) * CELL) <= COVER_KM:
                ships |= traffic.get((row, column), set())
    return len(ships - {ship_id})


def often_lost(lost, passed):
    return lost >= OFTEN_SHIPS and lost >= OFTEN_SHARE * passed


def priority(kind, facts, neighbours, sanctioned, often=False, interference=False):
    here = facts["near"] >= COVER_SHIPS
    ahead = (facts["ahead"] or 0) >= COVER_SHIPS
    if not (here and ahead):
        return "Low"
    level = 2 if kind == "Tanker" else 1
    level -= facts["port_km"] <= ARRIVAL_KM
    level -= 2 if often else neighbours > 0
    level -= interference
    level -= kind == "Other"
    return ("Low", "Medium", "High")[min(max(level, 0) + sanctioned, 2)]


def explain(s, kind, facts, listened, neighbours, heard_again):
    """Return (evidence, innocent explanations) as plain sentences."""
    end = heard_again or s["now"]
    evidence = [f"Moving at {s['speed']:.1f} knots when last heard.",
                f"Silent for {hours(end - s['start'])}, and we were listening for"
                f" {hours(listened)} of that."]
    innocent = []
    if facts["near"] >= COVER_SHIPS:
        evidence.append(f"{facts['near']} other ships were heard within {COVER_KM} km of where"
                        " it vanished, so receivers were working there.")
    else:
        innocent.append(f"Out of range: {few(facts['near'])} heard near"
                        " where it vanished.")
    if facts["ahead"] is None:
        innocent.append("Out of range: its course is unknown, so we can't check where it went.")
    elif facts["ahead"] >= COVER_SHIPS:
        evidence.append(f"{facts['ahead']} other ships were heard where it was heading.")
    else:
        innocent.append(f"Out of range: {few(facts['ahead'])} heard where"
                        " it was heading.")
    if facts["port_km"] <= PORT_KM:
        evidence.append(f"Last heard {facts['port_km']} km from {facts['port']},"
                        " a Russian oil port.")
    if facts["port_km"] <= ARRIVAL_KM:
        innocent.append("It was probably arriving at or leaving port.")
    if neighbours:
        ships = "1 other ship" if neighbours == 1 else f"{neighbours} other ships"
        innocent.append(f"Edge of coverage: {ships} also vanished within {CLUSTER_KM} km.")
    if s["back"]:
        km = distance_km(s["lat"], s["lon"], s["back_lat"], s["back_lon"])
        average = km / 1.852 / ((s["back"] - s["start"]) / 3600)
        evidence.append(f"Came back {km:.0f} km away, an average of {average:.1f} knots"
                        " in a straight line.")
        if km <= NEARBY_KM:
            innocent.insert(0, "It came back almost where it vanished, so it may have stopped or"
                               " docked nearby.")
        if too_far(s):
            evidence.append(f"That is further than it should be able to sail: the fastest we have"
                            f" recorded for it is {s['top_speed']:.1f} knots.")
            innocent.append("One of the two positions may be false, or its top speed may be higher"
                            " than we have seen.")
        if kept_speed(s):
            innocent.insert(0, "It kept its speed the whole time, so it probably just sailed"
                               " through a gap in coverage.")
    if kind == "Other":
        innocent.append("It isn't listed as a tanker, cargo or passenger ship, and"
                        " small craft don't always have to transmit.")
    innocent.append("Equipment fault, or radio or GPS interference.")
    return evidence, innocent


def few(count):
    return {0: "no other ships were", 1: "only 1 other ship was"}.get(
        count, f"only {count} other ships were")


def hours(seconds):
    minutes = round(seconds / 60)
    return f"{minutes // 60}h {minutes % 60:02d}m"


def true_return(db, s, spots):
    """The first position after a silence that isn't a known false one, or None."""
    import spoof
    for heard, lat, lon in db.execute(
            "SELECT heard, lat, lon FROM positions WHERE ship_id = ? AND heard >= ? AND speed <= ?"
            " ORDER BY heard", (s["id"], s["back"], spoof.MAX_SPEED)):
        if not spoof.near_any(lat, lon, spots):
            return heard, lat, lon
    return None


def why_set_aside(s, facts, lost, often, false_start):
    """The short reason a Low silence tells us nothing about the ship, or None."""
    if false_start:
        return "Its last position was false"
    if kept_speed(s):
        return "Sailed through a gap at the same speed"
    if lost:
        return "Known dead zone"
    if facts["near"] < COVER_SHIPS or (facts["ahead"] or 0) < COVER_SHIPS:
        return "Probably out of range"
    if often:
        return "Ships are often lost there"
    return None


def report(db, now, listings, squares=None, traffic=None, spots=()):
    """Return everything the page needs, most important first.

    squares comes from coverage.measure, traffic from count_traffic and spots
    from spoof.false_spots.
    """
    import coverage           # here, because these files use this one too
    import spoof
    watched = {i for (i,) in db.execute("SELECT ship_id FROM watchlist")}
    listening = listen_everywhere(db, now - LOOK_BACK)
    rows = db.execute(
        "SELECT s.ship_id, s.start, s.lat, s.lon, s.speed, s.course, s.facts, s.back, s.back_lat,"
        " s.back_lon, ships.name, ships.kind, ships.imo, ships.region FROM silences s JOIN ships USING (ship_id)"
        " WHERE s.start > ?", (now - LOOK_BACK,)).fetchall()
    names = ("id", "start", "lat", "lon", "speed", "course", "facts", "back", "back_lat", "back_lon",
             "name", "kind", "imo", "region")
    flags = []
    for row in rows:
        apart = [(r[0], distance_km(row[2], row[3], r[2], r[3])) for r in rows if r[0] != row[0]
                 and abs(r[2] - row[2]) * 111 <= CLUSTER_KM]
        neighbours = len({i for i, km in apart if km <= CLUSTER_KM})
        close = len({i for i, km in apart if km <= COVER_KM})
        s = dict(zip(names, row), now=now)
        passed = passing(traffic, s["id"], s["lat"], s["lon"]) if traffic else 0
        often = bool(passed) and often_lost(close, passed)
        false_start = spoof.near_any(s["lat"], s["lon"], spots)
        heard_again = s["back"]
        false_back = bool(s["back"]) and not false_start and spoof.near_any(s["back_lat"], s["back_lon"], spots)
        if false_back:        # judge the voyage by where it really came back, if we know
            s["back"], s["back_lat"], s["back_lon"] = true_return(db, s, spots) or (None, None, None)
        facts = json.loads(s.pop("facts"))
        s["top_speed"] = max(s["speed"], db.execute(
            "SELECT MAX(speed) FROM positions WHERE ship_id = ? AND speed <= ?",
            (s["id"], REAL_SPEED)).fetchone()[0] or 0)
        listened = listening[s["region"]].seconds(s["start"], heard_again or now)
        s["evidence"], s["innocent"] = explain(s, s["kind"], facts, listened, neighbours, heard_again)
        if often:
            s["innocent"].insert(0, f"Ships are often lost here: {close} of the {max(passed, close)} others that sailed"
                                    f" within {COVER_KM} km also went silent in the last 48 hours.")
        if false_back:
            s["innocent"].insert(0, "GPS interference: the first position it came back with is a false one that"
                                    " other ships were given too.")
        if false_start:
            s["innocent"].insert(0, "GPS interference: its last position is a false one that other ships were"
                                    " given too, so we don't know where it really was.")
        listing = listings.get(s["imo"])
        if listing:
            s["evidence"].append(sanctions.describe(listing, s["name"]))
        s["priority"] = priority(s["kind"], facts, neighbours, bool(listing and listing["by"]),
                                 often, false_back)
        lost = coverage.dead_ahead(squares or {}, s["lat"], s["lon"], s["course"])
        if lost:
            s["innocent"].insert(0, f"Known dead zone: {lost} ships have already sailed through"
                                    " here without being heard.")
        if lost or kept_speed(s) or false_start:
            s["priority"] = "Low"
        elif too_far(s):
            s["priority"] = {"Low": "Medium"}.get(s["priority"], "High")
        silent_for = hours((heard_again or now) - s["start"])
        aside = None
        if s["priority"] == "Low" and s["id"] not in watched and not (listing and listing["by"]):
            aside = why_set_aside(s, facts, lost, often, false_start)
        status = "Heard again since." if heard_again else "Still silent."
        if false_back and not s["back"]:
            status = "Heard again, but only with a false position."
        flags.append({
            "type": "silence", "key": f"s{s['id']}-{s['start']}", "ids": [s["id"]], "lat": s["lat"], "lon": s["lon"],
            "time": s["start"], "priority": s["priority"], "title": f"{s['name']} ({s['kind']})",
            "status": status, "aside": aside,
            "label": f"{s['priority']}: {s['name']},"
                     f" {'was silent' if heard_again else 'silent'} {silent_for}",
            "evidence": s["evidence"], "innocent": s["innocent"],
            "reach": {"start": s["start"], "back": s["back"], "speed": s["speed"], "course": s["course"],
                      "top_speed": s["top_speed"]}})
    return {"flags": flags, "listened": {region: hours(x.totals[-1]) for region, x in listening.items()}}
