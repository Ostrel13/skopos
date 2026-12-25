"""Flag ships that slow down sharply over a pipeline and keep moving.

A dragging anchor slows a ship without stopping it. The rule, in full:

  Checked   tankers and cargo ships that had been cruising at CRUISING knots or
            more, within the two hours before.
  Flagged   if the ship's speed fell to SLOWED of its cruising speed or less, it
            kept moving for SLOW_FOR or more, and it was within NEAR_KM of a
            pipeline while slow.
  Medium    if so.
  Low       if it stopped within STOPS_SOON of slowing. That is how a ship
            normally comes in to anchor or dock.

It drops one level if at least STOPPING_SHIPS others stopped close by, because
that suggests a waiting area. It rises one level if the ship is on a sanctions
list.

"Under 4 knots within 1 nautical mile" was tried on real data first. It picked
out 25 ships in one night, mostly ships at anchor, where this rule picked out 5.

Pipelines: EMODnet Human Activities, Cogea Srl, CC BY 4.0. Limits to keep in mind:
  - It covers the Baltic. It has no pipelines in the Aegean, and it has no power
    or telecom cables in the Gulf of Finland, so cables are not checked at all.
  - Some routes, Nord Stream among them, are only schematic, so they can be off by
    more than the distance used here.
"""
import json
import math
import os
import statistics
import time
import urllib.parse
import urllib.request
from pathlib import Path

import sanctions
from detect import LOOK_BACK, distance_km, hours

URL = os.environ.get("PIPELINES_URL", "https://ows.emodnet-humanactivities.eu/wfs?" + urllib.parse.urlencode({
    "service": "WFS", "version": "1.1.0", "request": "GetFeature", "typeName": "emodnet:pipelines",
    "bbox": "53.5,9,66,31,urn:ogc:def:crs:EPSG::4326", "srsName": "EPSG:4326",
    "outputFormat": "application/json"}))
FILE = Path(os.environ.get("PIPELINES_FILE", str(Path(__file__).with_name("pipelines.json"))))
MAX_AGE = 30 * 24 * 3600
SHORTEST_KM = 10          # leave out small local pipes
DETAIL_KM = 0.1           # simplify the lines to within this distance

NEAR_KM = 1.852           # 1 nautical mile
CRUISING = 8              # knots
SLOWED = 0.6              # share of the cruising speed
STILL_SLOW = 0.7          # a little more, so that small changes don't end the event
MOVING = 1                # knots; below this it has stopped
SLOW_FOR = 20 * 60        # seconds
BEFORE = 2 * 3600         # how far back to look for its cruising speed
MAX_GAP = 30 * 60         # a longer silence ends the event
STOPS_SOON = 3600         # seconds
STOPPING_KM = 5
STOPPING_SHIPS = 3
REAL_SPEED = 40           # knots; faster readings are false
CELL = 0.05               # degrees; grid used to find ships near a pipeline quickly


def simplify(points):
    """Drop points that make no visible difference. Points are (lon, lat)."""
    keep, waiting = {0, len(points) - 1}, [(0, len(points) - 1)]
    while waiting:
        first, last = waiting.pop()
        far, at = max(((off_line(points[i], points[first], points[last]), i)
                       for i in range(first + 1, last)), default=(0, 0))
        if far > DETAIL_KM:
            keep.add(at)
            waiting += [(first, at), (at, last)]
    return [points[i] for i in sorted(keep)]


def off_line(point, a, b):
    """Kilometres from a point to the straight line between a and b. All are (lon, lat)."""
    wide = 111.2 * math.cos(math.radians(point[1]))
    ax, ay = (a[0] - point[0]) * wide, (a[1] - point[1]) * 111.2
    dx, dy = (b[0] - a[0]) * wide, (b[1] - a[1]) * 111.2
    length = dx * dx + dy * dy
    along = min(1, max(0, -(ax * dx + ay * dy) / length)) if length else 0
    return math.hypot(ax + along * dx, ay + along * dy)


def tidy(data):
    """Keep what we need from EMODnet's answer: [{name, schematic, lines}]."""
    pipes = []
    for item in data["features"]:
        p, shape = item["properties"], item["geometry"]
        medium, status = (p.get("medium") or "").lower(), (p.get("status") or "").lower()
        if (not shape or any(word in medium for word in ("water", "sewage", "geothermal"))
                or status == "application submitted"):
            continue
        lines = shape["coordinates"] if shape["type"] == "MultiLineString" else [shape["coordinates"]]
        lines = [simplify([tuple(x[:2]) for x in line]) for line in lines if len(line) > 1]
        length = sum(distance_km(a[1], a[0], b[1], b[0]) for line in lines for a, b in zip(line, line[1:]))
        if length < SHORTEST_KM:
            continue
        name = " ".join((p.get("name") or "").split())
        pipes.append({"name": name.title() if name.isupper() else name or f"an unnamed pipeline ({p.get('country')})",
                      "schematic": "schematic" in (p.get("notes") or "").lower(),
                      "lines": [[[round(x, 5) for x in point] for point in line] for line in lines]})
    return pipes


def refresh():
    """Download the pipelines if ours are missing or old. Returns a problem, or None."""
    if FILE.exists() and time.time() - FILE.stat().st_mtime < MAX_AGE:
        return None
    try:
        request = urllib.request.Request(URL, headers={"User-Agent": "Skopos/1.0"})
        with urllib.request.urlopen(request, timeout=60) as response:
            pipes = tidy(json.loads(response.read()))
        if not pipes:
            raise ValueError("no pipelines in the answer")
        temporary = FILE.with_suffix(".new")
        temporary.write_text(json.dumps(pipes), encoding="utf-8")
        temporary.replace(FILE)
        return None
    except Exception as error:
        return f"Could not download the pipelines: {error}"


def load():
    return json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else []


def cell(lat, lon):
    return math.floor(lat / CELL), math.floor(lon / CELL)


def build_index(pipes):
    """Return {grid square: pieces of pipeline in it or next to it}."""
    index = {}
    for number, pipe in enumerate(pipes):
        for line in pipe["lines"]:
            for a, b in zip(line, line[1:]):
                steps = max(1, math.ceil(max(abs(a[0] - b[0]), abs(a[1] - b[1])) / CELL))
                squares = {cell(a[1] + (b[1] - a[1]) * i / steps, a[0] + (b[0] - a[0]) * i / steps)
                           for i in range(steps + 1)}
                for row, column in squares:
                    for r in (row - 1, row, row + 1):
                        for c in (column - 1, column, column + 1):
                            index.setdefault((r, c), set()).add((number, tuple(a), tuple(b)))
    return index


def nearest(index, lat, lon):
    """Return (km, pipeline number) for the closest pipeline within NEAR_KM, or None."""
    found = min(((off_line((lon, lat), a, b), number) for number, a, b in index.get(cell(lat, lon), ())),
                default=None)
    return found if found and found[0] <= NEAR_KM else None


def find_slowdowns(points, index):
    """points: (time, lat, lon, speed), oldest first. Yields each time it slowed near a pipeline."""
    i = 0
    while i < len(points):
        start, _, _, speed = points[i]
        before = [p[3] for p in points[max(0, i - 200):i] if p[0] >= start - BEFORE]
        cruise = statistics.median(before) if len(before) >= 5 else 0
        if cruise < CRUISING or speed > SLOWED * cruise:
            i += 1
            continue
        end = i
        while (end + 1 < len(points) and MOVING <= points[end + 1][3] <= STILL_SLOW * cruise
               and points[end + 1][0] - points[end][0] <= MAX_GAP):
            end += 1
        slow = points[i:end + 1]
        if slow[-1][0] - start >= SLOW_FOR:
            close = [(*near, p) for p in slow if (near := nearest(index, p[1], p[2]))]
            if close:
                km, number, at = min(close)
                after = points[end + 1] if end + 1 < len(points) else None
                if after and after[0] - points[end][0] > MAX_GAP:
                    after = None
                yield {"start": start, "end": slow[-1][0], "cruise": cruise,
                       "slow": statistics.median(p[3] for p in slow), "km": km, "pipe": number, "at": at[:3],
                       "then": "unknown" if not after else "stopped" if after[3] < MOVING else "sped up"}
        i = end + 1


def report(db, now, listings, pipes, spots=()):
    """Return the alerts. spots: known false positions, from spoof.false_spots."""
    import spoof
    if not pipes:
        return []
    index = build_index(pipes)
    ships = {i: rest for i, *rest in db.execute(
        "SELECT ship_id, name, kind, imo FROM ships WHERE kind IN ('Tanker', 'Cargo')")}
    tracks, near, stopped = {}, set(), {}
    south = min(p[1] for pipe in pipes for line in pipe["lines"] for p in line) - 1
    for ship_id, heard, lat, lon, speed in db.execute(
            "SELECT ship_id, heard, lat, lon, speed FROM positions WHERE heard > ? AND lat > ?"
            " ORDER BY ship_id, heard", (now - LOOK_BACK, south)):
        if speed is None or speed > REAL_SPEED:
            continue
        square = cell(lat, lon)
        if speed < MOVING:
            stopped.setdefault(square, {})[ship_id] = (lat, lon)
        if ship_id in ships:
            tracks.setdefault(ship_id, []).append((heard, lat, lon, speed))
            if square in index:
                near.add(ship_id)
    flags = []
    for ship_id in near:
        points = [p for p in tracks[ship_id] if not spots or not spoof.near_any(p[1], p[2], spots)]
        for event in find_slowdowns(points, index):
            flags.append(make_flag(ship_id, ships[ship_id], event, pipes[event["pipe"]], stopped, listings, now))
    return flags


def others_stopped(stopped, ship_id, lat, lon):
    row, column = cell(lat, lon)
    return len({i for r in range(row - 1, row + 2) for c in range(column - 2, column + 3)
                for i, at in stopped.get((r, c), {}).items()
                if i != ship_id and distance_km(lat, lon, *at) <= STOPPING_KM})


def make_flag(ship_id, ship, event, pipe, stopped, listings, now):
    name, kind, imo = ship
    when, lat, lon = event["at"]
    lasted = event["end"] - event["start"]
    listing = listings.get(imo)
    waiting = others_stopped(stopped, ship_id, lat, lon)
    anchored = event["then"] == "stopped" and lasted <= STOPS_SOON
    level = 0 if anchored else 1 - (waiting >= STOPPING_SHIPS)
    level += bool(listing and listing["by"])
    priority = ("Low", "Medium", "High")[max(0, level)]
    evidence = [f"Slowed from about {event['cruise']:.0f} knots to {event['slow']:.1f} and kept moving for {hours(lasted)}.",
                f"Came within {event['km']:.1f} km of {pipe['name']} while slow."]
    innocent = []
    if event["then"] == "stopped":
        evidence.append("Then it stopped.")
    elif event["then"] == "sped up":
        evidence.append("Then it sped up again.")
    if anchored:
        innocent.append("It stopped soon after slowing, which is how ships normally come in to anchor or dock.")
    if waiting >= STOPPING_SHIPS:
        innocent.append(f"Waiting area: {waiting} other ships also stopped within {STOPPING_KM} km.")
    if pipe["schematic"]:
        innocent.append("The mapped route of this pipeline is only schematic, so the ship may not have been over it.")
    innocent += ["Slowing for traffic, weather, ice, a pilot or an arrival time.", "Engine trouble."]
    if listing:
        evidence.append(sanctions.describe(listing, name))
    recent = event["then"] == "unknown" and now - event["end"] <= MAX_GAP
    return {"type": "pipeline", "key": f"p{ship_id}-{event['start']}", "ids": [ship_id], "lat": lat, "lon": lon,
            "time": event["start"], "priority": priority, "title": f"{name} ({kind})",
            "status": "Ring: where it was closest to the pipeline." + (" Still slow when last heard." if recent else ""),
            "label": f"{priority}: {name}, slowed for {hours(lasted)} near {pipe['name']}",
            "evidence": evidence, "innocent": innocent}
