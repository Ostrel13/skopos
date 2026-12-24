"""Find positions that can't be true: ships that jump impossibly far.

The rule, in full:

  Flagged   if a ship's position moves JUMP_KM or more between two signals at an
            average of more than MAX_SPEED knots. Jumps less than an hour apart
            count as one event. Rescue aircraft are skipped.
  Medium    if it is a tanker.
  Low       otherwise.

It rises one level if the ship is on a sanctions list. It drops one level if
the false positions form a circle, or if other ships nearby jumped too. Both
suggest that someone is interfering with GPS in the area, so the ship is more
likely a victim than a cheat.

Two ideas were tried on real data and left out: comparing reported speed with
actual movement flagged mostly ferries and pilot boats, and very straight tracks
are normal for a ship on autopilot.
"""
import math
import statistics

import sanctions
from detect import LOOK_BACK, distance_km, is_aircraft

JUMP_KM = 5
MAX_SPEED = 60            # knots; faster than any ferry in the area
SAME_EVENT = 3600         # seconds
AREA_KM = 50              # other ships jumping this close suggest interference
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
        if events and events[-1][-1][0] == jump[0] and jump[1] - events[-1][-1][1] < SAME_EVENT:
            events[-1].append(jump)
        else:
            events.append([jump])
    return events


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


def report(db, now, listings, look_back=LOOK_BACK):
    events = find_events(db, now - look_back)
    flags = []
    for event in events:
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
            "type": "jump", "key": f"j{ship_id}-{first}", "lat": lat, "lon": lon,
            "to": landed, "time": first, "priority": priority, "title": f"{name} ({kind})",
            "status": "Ring: last believable position."
                      + (" Jumped within the last hour." if ongoing else ""),
            "label": f"{priority}: {name}, jumped {top[7]:.0f} km"
                     + (", circling" if circle else ""),
            "evidence": evidence, "innocent": innocent})
    return flags
