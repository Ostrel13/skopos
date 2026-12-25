"""Step 4: flag pairs of ships that stop side by side in open water.

This is how cargo is moved between ships at sea. It is often legal and routine,
so again a flag is a question, not an accusation. The rule, in full:

  Flagged   if two ships stay within MEET_KM of each other,
            both nearly stopped, for at least MEET_AFTER while we were
            listening, and both drift. A ship tied to a quay stays put, but one
            at anchor or adrift swings about, so drifting means "not docked".
            Only tankers, cargo ships and sanctioned ships are checked.
  Low       if both are cargo ships.
  Medium    if one is a tanker.
  High      if both are tankers.

It rises one level for each of these: either ship is on a sanctions list, a
ship's reported depth in the water (draught) changed, which suggests cargo
moved, or a ship also went silent around that time.

It drops one level in a busy anchorage: BUSY_SHIPS or more others stopped within
BUSY_KM. Neighbours there often lie within MEET_KM of each other.

A wider limit was tried on real data: 500 m added 26 pairs in one day, nearly all
of them ships at anchor 400 to 500 m apart.
"""
import math
import statistics
from collections import defaultdict

import sanctions
from detect import LOOK_BACK, distance_km, hours

MEET_KM = 0.3             # ships at anchor normally keep much further apart than this
APART_KM = 1              # beyond this the meeting is over
STOPPED_SPEED = 2         # knots
MEET_AFTER = 2 * 3600     # seconds spent together before we flag it
DRIFT_M = 40              # docked pairs in our data scored 16 or less, open-water pairs 92 or more
STEP = 5 * 60             # how often we compare positions
RECENT = 15 * 60          # ignore positions older than this
FORGET = 6 * 3600         # a pair not seen together for this long has parted
DRAUGHT_WAIT = 24 * 3600  # crews often update the draught late
BUSY_KM = 5
BUSY_SHIPS = 10
DRAUGHT_M = 0.3           # smaller changes are ignored

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    a INTEGER, b INTEGER, start REAL, last REAL, together REAL, ended INTEGER,
    PRIMARY KEY (a, b, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS meeting_progress (id INTEGER PRIMARY KEY, time REAL);
CREATE TABLE IF NOT EXISTS draughts (
    ship_id INTEGER, time REAL, draught REAL, PRIMARY KEY (ship_id, time)) WITHOUT ROWID;
"""


def save_draughts(db, ships, known, now):
    """Record each ship's draught when it changes."""
    new = [(s["id"], now, s["draught"]) for s in ships
           if s["draught"] and known.get(s["id"]) != s["draught"]]
    with db:
        db.executemany("INSERT OR IGNORE INTO draughts VALUES (?,?,?)", new)
    known.update((ship_id, draught) for ship_id, _, draught in new)


def close_pairs(ships):
    """Find stopped pairs within MEET_KM, comparing only ships in nearby grid squares."""
    grid = defaultdict(list)
    for ship_id, (lat, lon, speed) in ships.items():
        if speed is not None and speed <= STOPPED_SPEED:
            grid[int(lat / 0.01), int(lon / 0.02)].append((ship_id, lat, lon))
    for (row, col), here in grid.items():
        around = [s for r in (row - 1, row, row + 1) for c in (col - 1, col, col + 1)
                  for s in grid.get((r, c), ())]
        for a, lat1, lon1 in here:
            for b, lat2, lon2 in around:
                if a < b and distance_km(lat1, lon1, lat2, lon2) <= MEET_KM:
                    yield a, b


def detect(db, now, listings):
    """Go through history in steps, continuing from where we stopped last time."""
    row = db.execute("SELECT time FROM meeting_progress WHERE id = 1").fetchone()
    first = db.execute("SELECT MIN(time) FROM listening").fetchone()[0]
    if first is None:
        return
    time = max(row[0] if row else first, now - LOOK_BACK) + STEP
    big = {i for i, kind, imo in db.execute("SELECT ship_id, kind, imo FROM ships")
           if kind in ("Tanker", "Cargo") or imo in listings}
    open_ones = {(a, b): [start, last, together] for a, b, start, last, together in db.execute(
        "SELECT a, b, start, last, together FROM meetings WHERE ended = 0")}
    while time <= now:
        # Skip steps when we were not listening
        if db.execute("SELECT 1 FROM listening WHERE time BETWEEN ? AND ? LIMIT 1",
                      (time - STEP, time)).fetchone():
            ships = {i: (lat, lon, speed) for i, lat, lon, speed in db.execute(
                "SELECT ship_id, lat, lon, speed FROM positions WHERE heard BETWEEN ? AND ?"
                " ORDER BY heard", (time - RECENT, time)) if i in big}
            pairs = set(close_pairs(ships))
            for pair in list(open_ones):
                a, b = pair
                parted = (a in ships and b in ships
                          and distance_km(*ships[a][:2], *ships[b][:2]) > APART_KM)
                if parted or time - open_ones[pair][1] > FORGET:
                    store(db, pair, open_ones.pop(pair), ended=1)
            for pair in pairs:
                meeting = open_ones.setdefault(pair, [time, time, 0])
                if time > meeting[1]:
                    meeting[1] = time
                    meeting[2] += STEP
        time += STEP
    for pair, meeting in open_ones.items():
        store(db, pair, meeting, ended=0)
    db.execute("INSERT OR REPLACE INTO meeting_progress VALUES (1, ?)", (time - STEP,))
    db.commit()


def store(db, pair, meeting, ended):
    db.execute("INSERT OR REPLACE INTO meetings VALUES (?,?,?,?,?,?)", (*pair, *meeting, ended))


def drift(points):
    """How far a ship moved about, in metres, ignoring the odd bad position."""
    lat = statistics.median(p[0] for p in points)
    lon = statistics.median(p[1] for p in points)
    away = sorted(distance_km(lat, lon, *p) * 1000 for p in points)
    return away[int(len(away) * 0.9)] * 2


def others_stopped(db, pair, lat, lon, last):
    """Count other ships that lay stopped nearby in the last hour of a meeting."""
    dlat = BUSY_KM / 111.2
    dlon = dlat / math.cos(math.radians(lat))
    return len({i for i, a, b in db.execute(
        "SELECT ship_id, lat, lon FROM positions WHERE heard BETWEEN ? AND ? AND speed < 1"
        " AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
        (last - 3600, last, lat - dlat, lat + dlat, lon - dlon, lon + dlon))
        if i not in pair and distance_km(lat, lon, a, b) <= BUSY_KM})


def report(db, now, listings):
    flags = []
    names = {i: rest for i, *rest in db.execute("SELECT ship_id, name, kind, imo FROM ships")}
    silent = db.execute("SELECT ship_id, start, back FROM silences").fetchall()
    for a, b, start, last, together, ended in db.execute(
            "SELECT * FROM meetings WHERE together >= ? AND last > ?",
            (MEET_AFTER, now - LOOK_BACK)).fetchall():
        tracks = [db.execute("SELECT lat, lon FROM positions WHERE ship_id = ?"
                             " AND heard BETWEEN ? AND ? ORDER BY heard",
                             (ship, start - RECENT, last)).fetchall() for ship in (a, b)]
        if not all(tracks):
            continue
        moved = [drift(track) for track in tracks]
        if min(moved) < DRIFT_M:
            continue
        gap = distance_km(*tracks[0][-1], *tracks[1][-1]) * 1000
        kinds = [names[a][1], names[b][1]]
        level, quiet = kinds.count("Tanker"), 0      # quiet: rises that came from silences
        evidence = [f"Side by side for at least {hours(together)}, both nearly stopped.",
                    f"About {gap:.0f} m between their position sensors.",
                    f"They drifted about {moved[0]:.0f} m and {moved[1]:.0f} m, so they are"
                    " probably not tied to a quay."]
        listed = [names[ship] for ship in (a, b) if names[ship][2] in listings]
        level += any(listings[imo]["by"] for _, _, imo in listed)
        evidence += [f"{name}: {sanctions.describe(listings[imo], name)}" for name, _, imo in listed]
        for ship in (a, b):
            change = draught_change(db, ship, start, last)
            if change:
                level += 1
                evidence.append(f"{names[ship][0]} changed its reported draught from"
                                f" {change[0]:.1f} m to {change[1]:.1f} m, which suggests"
                                f" cargo was {'loaded' if change[1] > change[0] else 'unloaded'}.")
            if any(i == ship and s < last + FORGET and (e or now) > start - FORGET
                   for i, s, e in silent):
                quiet += 1
                evidence.append(f"{names[ship][0]} also went silent around that time.")
        innocent = ["Refuelling, or a legal cargo transfer. Both are routine."]
        if kinds == ["Cargo", "Cargo"]:
            innocent.append("Neither ship is a tanker, so this isn't an oil transfer.")
        innocent.append("Waiting at anchor unusually close together.")
        lat, lon = tracks[0][-1]
        crowd = others_stopped(db, (a, b), lat, lon, last)
        busy = crowd >= BUSY_SHIPS
        if busy:
            innocent.insert(0, f"Busy anchorage: {crowd} other ships were also stopped within {BUSY_KM} km.")
        title = f"{names[a][0]} + {names[b][0]}"
        priority, alone = (("Low", "Medium", "High")[max(0, min(min(n, 3) - busy, 2))] for n in (level + quiet, level))
        flags.append({
            "type": "meeting", "key": f"m{a}-{b}-{start}", "ids": [a, b], "lat": lat, "lon": lon,
            "time": start, "priority": priority, "alone": alone, "busy": busy, "title": f"{title} ({kinds[0]}, {kinds[1]})",
            "status": "They have parted." if ended else "Still together when last seen.",
            "label": f"{priority}: {title}, {hours(together)}",
            "evidence": evidence, "innocent": innocent})
    return flags


def draught_change(db, ship_id, start, last):
    """Return (before, after) if the draught changed during or soon after the meeting."""
    before = db.execute("SELECT draught FROM draughts WHERE ship_id = ? AND time <= ?"
                        " ORDER BY time DESC LIMIT 1", (ship_id, start)).fetchone()
    after = db.execute("SELECT draught FROM draughts WHERE ship_id = ? AND time > ? AND time < ?"
                       " ORDER BY time DESC LIMIT 1",
                       (ship_id, start, last + DRAUGHT_WAIT)).fetchone()
    if before and after and abs(after[0] - before[0]) >= DRAUGHT_M:
        return before[0], after[0]
    return None
