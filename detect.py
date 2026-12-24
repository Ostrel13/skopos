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
  - another ship also vanished close by, which suggests the edge of coverage
  - it is a small or service craft, or its type is unknown

It is always Low if the ship came back having kept its speed. It then almost
certainly just sailed through a gap in coverage.

It rises one level if the ship is on a sanctions list, unless it is Low because
it may just have been out of range.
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
SAME_SPEED = 0.15         # a ship that comes back within this share of its old speed kept going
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
    km = distance_km(s["lat"], s["lon"], s["back_lat"], s["back_lon"])
    average = km / 1.852 / ((s["back"] - s["start"]) / 3600)
    return abs(average - s["speed"]) <= SAME_SPEED * s["speed"]


def priority(kind, facts, neighbours, sanctioned):
    here = facts["near"] >= COVER_SHIPS
    ahead = (facts["ahead"] or 0) >= COVER_SHIPS
    if not (here and ahead):
        return "Low"
    level = 2 if kind == "Tanker" else 1
    level -= facts["port_km"] <= ARRIVAL_KM
    level -= neighbours > 0
    level -= kind == "Other"
    return ("Low", "Medium", "High")[min(max(level, 0) + sanctioned, 2)]


def explain(s, kind, facts, listened, neighbours):
    """Return (evidence, innocent explanations) as plain sentences."""
    end = s["back"] or s["now"]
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


def report(db, now, listings):
    """Return everything the page needs, most important first."""
    listening = listen_everywhere(db, now - LOOK_BACK)
    rows = db.execute(
        "SELECT s.ship_id, s.start, s.lat, s.lon, s.speed, s.facts, s.back, s.back_lat,"
        " s.back_lon, ships.name, ships.kind, ships.imo, ships.region FROM silences s JOIN ships USING (ship_id)"
        " WHERE s.start > ?", (now - LOOK_BACK,)).fetchall()
    names = ("id", "start", "lat", "lon", "speed", "facts", "back", "back_lat", "back_lon",
             "name", "kind", "imo", "region")
    flags = []
    for row in rows:
        neighbours = len({r[0] for r in rows if r[0] != row[0]
                          and distance_km(row[2], row[3], r[2], r[3]) <= CLUSTER_KM})
        s = dict(zip(names, row), now=now)
        facts = json.loads(s.pop("facts"))
        listened = listening[s["region"]].seconds(s["start"], s["back"] or now)
        s["evidence"], s["innocent"] = explain(s, s["kind"], facts, listened, neighbours)
        listing = listings.get(s["imo"])
        if listing:
            s["evidence"].append(sanctions.describe(listing, s["name"]))
        s["priority"] = priority(s["kind"], facts, neighbours, bool(listing and listing["by"]))
        if kept_speed(s):
            s["priority"] = "Low"
        silent_for = hours((s["back"] or now) - s["start"])
        flags.append({
            "type": "silence", "key": f"s{s['id']}-{s['start']}", "lat": s["lat"], "lon": s["lon"],
            "time": s["start"], "priority": s["priority"], "title": f"{s['name']} ({s['kind']})",
            "status": "Heard again since." if s["back"] else "Still silent.",
            "label": f"{s['priority']}: {s['name']},"
                     f" {'was silent' if s['back'] else 'silent'} {silent_for}",
            "evidence": s["evidence"], "innocent": s["innocent"]})
    return {"flags": flags, "listened": {region: hours(x.totals[-1]) for region, x in listening.items()}}
