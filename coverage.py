"""Work out where we can hear ships, from the ships themselves.

The sea is split into squares of roughly 11 km. The rule, in full:

  Heard     a ship sent us a position from the square.
  Missed    a ship was silent for SILENT or more, then came back having kept its
            speed. It must have sailed straight through, so every square on the
            way was crossed without us hearing it. Time when the feed was down
            doesn't count.
  Dead      at least MIN_MISSED ships were missed there, and they are at least
            DEAD_SHARE of all the ships known to have crossed it.
  Patchy    ships were missed there, but not enough to call it dead.
  Good      ships were heard there and none were missed.

Squares with no ships at all are left blank. That means "we don't know": it may
be land, or a place where nobody sails, or somewhere far out of reach.
"""
import math
from collections import defaultdict

from detect import distance_km, is_aircraft, listen_everywhere, move

LOOK_BACK = 7 * 24 * 3600
ROW = 0.1                 # degrees of latitude, about 11 km
COLUMN = {"baltic": 0.2, "aegean": 0.125}   # degrees of longitude, also about 11 km
SILENT = 30 * 60          # seconds
LONGEST = 12 * 3600       # over longer gaps a straight path is only a guess
SAME_SPEED = 0.2          # how closely the speed must match
MIN_SPEED = 4             # knots
MAX_SPEED = 60            # faster positions are false
MIN_MISSED = 2
DEAD_SHARE = 0.6


def region_of(lat):
    return "baltic" if lat > 50 else "aegean"


def square(lat, lon):
    region = region_of(lat)
    return region, math.floor(lat / ROW), math.floor(lon / COLUMN[region])


def crossed(a, b):
    """The squares on a straight line between two positions, without the end ones."""
    steps = max(2, int(distance_km(*a, *b) / 3))
    line = [square(a[0] + (b[0] - a[0]) * i / steps, a[1] + (b[1] - a[1]) * i / steps)
            for i in range(steps + 1)]
    return set(line) - {line[0], line[-1]}


def measure(db, now):
    """Return {square: (ships heard, ships missed)}."""
    heard, missed = defaultdict(set), defaultdict(set)
    listening = listen_everywhere(db, now - LOOK_BACK)
    last = None
    for ship, time, lat, lon, speed in db.execute(
            "SELECT ship_id, heard, lat, lon, speed FROM positions WHERE heard > ?"
            " ORDER BY ship_id, heard", (now - LOOK_BACK,)):
        if is_aircraft(ship) or (speed or 0) > MAX_SPEED:
            continue
        here = (ship, time, lat, lon, speed or 0)
        if last and last[0] == ship:
            hours = (time - last[1]) / 3600
            km = distance_km(last[2], last[3], lat, lon)
            average = km / 1.852 / hours if hours else 0
            if average > MAX_SPEED and km > 5:
                continue                      # a false position: ignore it, keep the last good one
            region = region_of(lat)
            if (SILENT <= time - last[1] <= LONGEST and last[4] >= MIN_SPEED
                    and abs(average - last[4]) <= SAME_SPEED * last[4]
                    and region == region_of(last[2])
                    and listening[region].seconds(last[1], time) >= 0.9 * (time - last[1]) - 120):
                for s in crossed(last[2:4], (lat, lon)):
                    missed[s].add(ship)
        heard[square(lat, lon)].add(ship)
        last = here
    return {s: (len(heard[s]), len(missed[s])) for s in set(heard) | set(missed)}


def grade(ships_heard, ships_missed):
    if not ships_missed:
        return "good"
    share = ships_missed / (ships_heard + ships_missed)
    return "dead" if ships_missed >= MIN_MISSED and share >= DEAD_SHARE else "patchy"


def summarise(squares):
    """Shape the result for the map: the squares, and the outer edge of what we have heard."""
    reached = {s for s, (ships_heard, _) in squares.items() if ships_heard}
    edge = []
    for region, row, column in reached:
        width = COLUMN[region]
        south, west = row * ROW, column * width
        north, east = south + ROW, west + width
        for neighbour, line in (((row + 1, column), (west, north, east, north)),
                                ((row - 1, column), (west, south, east, south)),
                                ((row, column + 1), (east, south, east, north)),
                                ((row, column - 1), (west, south, west, north))):
            if (region, *neighbour) not in reached:
                edge.append([round(x, 4) for x in line])
    return {"squares": [[region, round(row * ROW, 4), round(column * COLUMN[region], 4), COLUMN[region],
                         grade(h, m), h, m] for (region, row, column), (h, m) in squares.items()],
            "height": ROW, "edge": edge}


def dead_ahead(squares, lat, lon, course):
    """Ships missed in a dead square where this ship vanished or was heading, or 0."""
    places = [(lat, lon)]
    if course is not None:
        places += [move(lat, lon, course, km) for km in (6, 12, 18, 24)]
    counts = [squares.get(square(*place), (0, 0)) for place in places]
    return max((m for h, m in counts if grade(h, m) == "dead"), default=0)
