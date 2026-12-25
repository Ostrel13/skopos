"""Find positions that can't be true: ships that jump impossibly far.

The rule, in full:

  Flagged   if a ship's position moves JUMP_KM or more between two signals at an
            average of more than MAX_SPEED knots. One ship's jumps count as one
            event until EPISODE passes without another. Rescue aircraft are skipped.
  Medium    if it is a tanker.
  Low       otherwise.

It rises one level if the ship is on a sanctions list. It drops one level if
the false positions form a circle, or if other ships nearby jumped too. Both
suggest that someone is interfering with GPS in the area, so the ship is more
likely a victim than a cheat.

If SPOT_SHIPS or more ships land on the same false spot, they become one Medium
alert instead. No ship is singled out, but the interference is worth a look.
A ship that jumps away from a known false spot is only getting its real position
back, so that is not a second alert.

A shared spot counts as known to be false only if few other ships sail there
normally (see false_spots). Other rules use it to ignore positions there.

False speed is a second sign: a tanker or cargo ship that stays within STILL_KM
for STILL_FOR or more, yet at least FALSE_READINGS times in that spell reports
FALSE_SPEED or more. Its GPS is probably being disturbed. That says something about
the place and not the ship, so it goes on the GPS interference map and is not an alert.

Ideas tried on real data and left out: comparing speed with movement for every
kind of ship flagged mostly ferries and pilot boats; very straight tracks are
normal for a ship on autopilot; and ignoring jumps that run exactly north-south or
east-west threw away 9 real jumps to catch 2 glitches.
"""
import math
import statistics

import sanctions
from detect import LOOK_BACK, distance_km, is_aircraft

JUMP_KM = 5
MAX_SPEED = 60            # knots; faster than any ferry in the area
SAME_EVENT = 3600         # seconds
EPISODE = 6 * 3600        # a ship's jumps closer together than this are one event
STILL_KM = 0.5
STILL_FOR = 2 * 3600
FALSE_SPEED = 5           # knots
FALSE_READINGS = 5
AREA_KM = 50              # other ships jumping this close suggest interference
SPOT_KM = 3               # false positions this close count as the same spot
SPOT_SHIPS = 3            # how many ships must land there to show coordinated interference
CIRCLE_POINTS = 6         # how many false positions are needed to test for a circle
CIRCLE_FIT = 0.1          # how evenly they must sit around the centre

SCHEMA = """
CREATE TABLE IF NOT EXISTS jumps (
    ship_id INTEGER, heard REAL, from_time REAL, from_lat REAL, from_lon REAL,
    lat REAL, lon REAL, km REAL, knots REAL, PRIMARY KEY (ship_id, heard)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS jump_progress (id INTEGER PRIMARY KEY, time REAL);
"""


def detect(db, now):
    """Compare each new position with the one before it."""
    row = db.execute("SELECT time FROM jump_progress WHERE id = 1").fetchone()
    since = max(row[0] - 2 * SAME_EVENT if row else 0, now - LOOK_BACK)
    previous, found = {}, []
    for ship_id, heard, lat, lon in db.execute(
            "SELECT ship_id, heard, lat, lon FROM positions WHERE heard > ? ORDER BY heard",
            (since,)):
        before = previous.get(ship_id)
        previous[ship_id] = (heard, lat, lon)
        if not before or is_aircraft(ship_id):
            continue
        km = distance_km(before[1], before[2], lat, lon)
        knots = km / 1.852 / ((heard - before[0]) / 3600)
        if km >= JUMP_KM and knots > MAX_SPEED:
            found.append((ship_id, heard, *before, lat, lon, km, knots))
    with db:
        db.executemany("INSERT OR IGNORE INTO jumps VALUES (?,?,?,?,?,?,?,?,?)", found)
        db.execute("INSERT OR REPLACE INTO jump_progress VALUES (1, ?)", (now,))


def find_events(db, since):
    """Group each ship's jumps into events."""
    events = []
    for jump in db.execute("SELECT ship_id, heard, from_time, from_lat, from_lon, lat, lon, km,"
                           " knots FROM jumps WHERE heard > ? ORDER BY ship_id, heard", (since,)):
        if events and events[-1][-1][0] == jump[0] and jump[1] - events[-1][-1][1] < EPISODE:
            events[-1].append(jump)
        else:
            events.append([jump])
    return events


def is_return(db, jump):
    """True if a jump goes back to where the ship had already been, so it ends a false position."""
    ship_id, _, from_time, _, _, lat, lon = jump[:7]
    dlat = SPOT_KM / 111.2
    dlon = dlat / math.cos(math.radians(lat))
    return db.execute("SELECT 1 FROM positions WHERE ship_id = ? AND heard < ? AND speed <= ?"
                      " AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? LIMIT 1",
                      (ship_id, from_time, MAX_SPEED, lat - dlat, lat + dlat,
                       lon - dlon, lon + dlon)).fetchone() is not None


def drop_returns(db, events):
    """Start each event at its first jump away, and drop events that only go back."""
    kept = []
    for event in events:
        while event and is_return(db, event[0]):
            event = event[1:]
        if event:
            kept.append(event)
    return kept


def find_shared_spots(events):
    """Group events where several ships were moved to the same false position."""
    groups, used = [], set()
    for event in events:
        spot = event[0][5:7]
        group = [e for e in events if id(e) not in used
                 and any(distance_km(*spot, *jump[5:7]) <= SPOT_KM for jump in e)]
        if len({e[0][0] for e in group}) >= SPOT_SHIPS:
            groups.append((spot, group))
            used.update(id(e) for e in group)
    return groups, [e for e in events if id(e) not in used]


def near_any(lat, lon, spots):
    return any(distance_km(lat, lon, *spot) <= SPOT_KM for spot in spots)


def visitors(db, spot, since):
    """Return {ship: highest speed it reported} for ships that gave a position at this spot."""
    dlat = SPOT_KM / 111.2
    dlon = dlat / math.cos(math.radians(spot[0]))
    top = {}
    for ship_id, lat, lon, speed in db.execute(
            "SELECT ship_id, lat, lon, speed FROM positions WHERE heard > ?"
            " AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
            (since, spot[0] - dlat, spot[0] + dlat, spot[1] - dlon, spot[1] + dlon)):
        if distance_km(*spot, lat, lon) <= SPOT_KM:
            top[ship_id] = max(top.get(ship_id, 0), speed or 0)
    return top


def false_spots(db, now, look_back=LOOK_BACK):
    """Shared spots that can't be real: hardly any ship is there except those moved to it."""
    spots, _ = find_shared_spots(drop_returns(db, find_events(db, now - look_back)))
    known = []
    for spot, group in spots:
        moved = {event[0][0] for event in group}
        # A ship that got there without a measurable jump gives itself away by an impossible speed
        others = [i for i, top in visitors(db, spot, now - look_back).items()
                  if i not in moved and top <= MAX_SPEED]
        if len(others) < len(moved) / 2:
            known.append(spot)
    return known


def drop_recoveries(events, spots):
    """Remove jumps that start at a known false spot: the ship is getting its real position back."""
    kept = []
    for event in events:
        while event and near_any(*event[0][3:5], spots):
            event = event[1:]
        if event:
            kept.append(event)
    return kept


def report_spot(db, spot, group, listings, now):
    """Describe one false position shared by several ships."""
    ships = {}
    for event in group:
        ship_id = event[0][0]
        if ship_id not in ships:
            name, kind, imo = db.execute("SELECT name, kind, imo FROM ships WHERE ship_id = ?",
                                         (ship_id,)).fetchone()
            ships[ship_id] = (name, kind, listings.get(imo), event[0])
    # Lead with a sanctioned ship if there is one, then with a named one
    lead = max(ships, key=lambda i: (bool(ships[i][2]), ships[i][0] != "Unknown"))
    others = len(ships) - 1
    jump = ships[lead][3]
    start = min(event[0][1] for event in group)
    away = [distance_km(*x[3][3:5], *spot) for x in ships.values()]
    names = [x[0] for x in ships.values() if x[0] != "Unknown"]
    evidence = [f"{len(ships)} ships appeared at the same false spot, near"
                f" {spot[0]:.2f}, {spot[1]:.2f}. They were really {min(away):.0f} to"
                f" {max(away):.0f} km away.",
                f"Named ships: {', '.join(names)}."]
    evidence += [f"{name}: {sanctions.describe(listing, name)}"
                 for name, _, listing, _ in ships.values() if listing]
    title = f"{ships[lead][0]} and {others} other ships"
    return {
        "type": "jump", "key": f"j{lead}-{start}", "ids": list(ships), "lat": jump[3], "lon": jump[4],
        "to": spot, "time": start, "priority": "Medium", "title": f"{title} (GPS interference)",
        "status": "Ring: last believable position of the first ship named.",
        "label": f"Medium: {title}, moved to the same false spot",
        "evidence": evidence,
        "innocent": ["GPS interference: ships that share one false spot are being fed the same false"
                     " signal. They are almost certainly victims.",
                     "The interference may be aimed at something else, such as drones. This data"
                     " can't show who sent it or why."]}


def find_circle(points):
    """Return (radius in km, number of points) if the points sit on a circle."""
    if len(points) < CIRCLE_POINTS:
        return None
    lat = (min(p[0] for p in points) + max(p[0] for p in points)) / 2
    lon = (min(p[1] for p in points) + max(p[1] for p in points)) / 2
    radii = [distance_km(lat, lon, *p) for p in points]
    radius = statistics.mean(radii)
    if radius < 0.5 or statistics.pstdev(radii) / radius > CIRCLE_FIT:
        return None
    # They must go most of the way round, not sit in one arc
    sides = {int((math.atan2(p[0] - lat, p[1] - lon) + math.pi) / (math.pi / 2)) % 4 for p in points}
    return (radius, len(points)) if len(sides) == 4 else None


def find_false_speeds(db, since):
    """Ships that stayed put while reporting speed. Returns (ship, start, end, lat, lon, readings, top)."""
    found, spell = [], []

    def finish():
        fast = [p for p in spell if FALSE_SPEED <= p[4] <= MAX_SPEED]
        if len(fast) >= FALSE_READINGS and spell[-1][1] - spell[0][1] >= STILL_FOR:
            found.append((spell[0][0], fast[0][1], fast[-1][1], *spell[0][2:4], len(fast), max(p[4] for p in fast)))

    for point in db.execute(
            "SELECT ship_id, heard, lat, lon, speed FROM positions JOIN ships USING (ship_id)"
            " WHERE heard > ? AND speed IS NOT NULL AND kind IN ('Tanker', 'Cargo') ORDER BY ship_id, heard", (since,)):
        if spell and (point[0] != spell[0][0] or distance_km(*spell[0][2:4], *point[2:4]) > STILL_KM):
            finish()
            spell = []
        spell.append(point)
    if spell:
        finish()
    return found


def interference(db, now, days=7):
    """Where ships really were when their positions went wrong, and where they seemed to be."""
    result = []
    look_back = days * 24 * 3600
    events = drop_returns(db, find_events(db, now - look_back))
    for event in drop_recoveries(events, false_spots(db, now, look_back)):
        ship_id, first = event[0][:2]
        name = db.execute("SELECT name FROM ships WHERE ship_id = ?", (ship_id,)).fetchone()[0]
        result.append({"name": name, "time": first, "from": event[0][3:5],
                       "to": [jump[5:7] for jump in event if not is_return(db, jump)]})
    names = dict(db.execute("SELECT ship_id, name FROM ships"))
    result += [{"name": names[ship_id], "time": start, "from": (lat, lon), "to": []}
               for ship_id, start, _, lat, lon, *_ in find_false_speeds(db, now - look_back)]
    return result


def report(db, now, listings, look_back=LOOK_BACK, known=None):
    """known: the result of false_spots, if we already have it."""
    events = drop_returns(db, find_events(db, now - look_back))
    spots, single = find_shared_spots(events)
    known = false_spots(db, now, look_back) if known is None else known
    single = drop_recoveries(single, known)
    flags = [report_spot(db, spot, group, listings, now) for spot, group in spots]
    for event in single:
        ship_id, first, start, lat, lon = event[0][:5]
        last = event[-1][1]
        name, kind, imo = db.execute("SELECT name, kind, imo FROM ships WHERE ship_id = ?",
                                     (ship_id,)).fetchone()
        top = max(event, key=lambda jump: jump[7])
        landed = event[0][5:7]
        others = {e[0][0] for e in events if e[0][0] != ship_id
                  and e[0][2] < last + SAME_EVENT and e[-1][1] > start - SAME_EVENT
                  and distance_km(lat, lon, *e[0][3:5]) <= AREA_KM}
        track = db.execute("SELECT lat, lon FROM positions WHERE ship_id = ? AND heard BETWEEN"
                           " ? AND ? AND speed > ?", (ship_id, start, last, MAX_SPEED)).fetchall()
        circle = find_circle(track)
        listing = listings.get(imo)

        count = "1 impossible jump" if len(event) == 1 else f"{len(event)} impossible jumps"
        evidence = [f"{count}. The longest was {top[7]:.0f} km, an average of {top[8]:.0f} knots."]
        innocent = []
        if circle:
            evidence.append(f"{circle[1]} of the positions form a circle about"
                            f" {circle[0]:.1f} km in radius.")
            innocent.append("GPS interference: circles like this are a known sign of it, and"
                            " the ship is usually the victim.")
        if others:
            ships = "1 other ship" if len(others) == 1 else f"{len(others)} other ships"
            innocent.append(f"GPS interference: {ships} within {AREA_KM} km also jumped"
                            " around that time.")
        if not innocent:
            innocent.append("GPS interference in the area.")
        innocent.append("Two ships using the same ID by mistake.")
        if listing:
            evidence.append(sanctions.describe(listing, name))
        level = ((kind == "Tanker") + bool(listing and listing["by"])
                 - bool(circle or others))
        priority = ("Low", "Medium", "High")[max(level, 0)]
        ongoing = now - last < SAME_EVENT
        flags.append({
            "type": "jump", "key": f"j{ship_id}-{first}", "ids": [ship_id], "lat": lat, "lon": lon,
            "to": landed, "time": first, "priority": priority, "title": f"{name} ({kind})",
            "status": "Ring: last believable position."
                      + (" Jumped within the last hour." if ongoing else ""),
            "label": f"{priority}: {name}, jumped {top[7]:.0f} km"
                     + (", circling" if circle else ""),
            "evidence": evidence, "innocent": innocent})
    return flags
