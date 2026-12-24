"""Where the ship positions come from, one feed for each region.

Every feed returns ships in the same shape, so the rules don't need to know
which feed a ship came from.

  baltic   Fintraffic / digitraffic.fi, CC BY 4.0. Good coverage from official
           Finnish shore stations.
  aegean   Open Waters AIS, mostly from AISHub's volunteer stations. Good around
           Piraeus and Istanbul, thin in the open Aegean, and close to nothing
           south of Crete or in the Laconian Gulf.

AISHub allows credited maps, but not passing its positions on to others. Don't
publish history.db.
"""
import calendar
import gzip
import json
import os
import re
import time
import urllib.request

import vessel

BALTIC_URL = os.environ.get("AIS_URL", "https://meri.digitraffic.fi/api/ais/v1")
AEGEAN_URL = os.environ.get("AEGEAN_URL", "https://ais.openwaters.io/v1/vessels")
AEGEAN_BOX = "34.5,19,41.2,29.5"    # south, west, north, east
MAX_AGE = 30 * 60         # leave out ships not heard from in this many seconds
DETAILS_EVERY = 10 * 60   # seconds between Baltic name and type updates


def fetch(url):
    request = urllib.request.Request(url, headers={
        "Accept-Encoding": "gzip",
        "Digitraffic-User": "Skopos/1.0",
        "User-Agent": "Skopos/1.0",
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return json.loads(body)


def kind(ship_type):
    """Turn the AIS type number into a word."""
    names = {6: "Passenger", 7: "Cargo", 8: "Tanker"}
    return names.get((ship_type or 0) // 10, "Other")


def make_ship(region, ship_id, heard, lat, lon, d, p):
    """Build one ship from its details (d) and its position report (p)."""
    speed, course = p.get("sog"), p.get("cog")
    return {
        "id": ship_id,
        "region": region,
        "name": (d.get("name") or "").strip() or "Unknown",
        "kind": kind(d.get("shipType")),
        "imo": d.get("imo") or 0,
        "destination": (d.get("destination") or "").strip() or "Not given",
        "draught": (d.get("draught") or 0) / 10,  # metres, 0 if not given
        "lat": lat,
        "lon": lon,
        # AIS uses 102.3 knots and 360 degrees to mean "not available"
        "speed": speed if speed is not None and speed < 102 else None,
        "course": course if course is not None and course < 360 else None,
        "heard": heard,
        **vessel.details(d, p),
    }


class Baltic:
    name = "baltic"
    every = 20            # seconds between updates

    def __init__(self):
        self.details = {}
        self.details_at = 0

    def get_ships(self):
        if time.time() - self.details_at > DETAILS_EVERY:
            self.details = {v["mmsi"]: v for v in fetch(BALTIC_URL + "/vessels")}
            self.details_at = time.time()
        ships = []
        for feature in fetch(BALTIC_URL + "/locations")["features"]:
            p = feature["properties"]
            heard = p["timestampExternal"] / 1000
            if time.time() - heard <= MAX_AGE:
                lon, lat = feature["geometry"]["coordinates"]
                ships.append(make_ship(self.name, feature["mmsi"], heard, lat, lon,
                                       self.details.get(feature["mmsi"], {}), p))
        return ships


class Aegean:
    name = "aegean"
    every = 60            # this feed changes slowly, and asks for few requests

    def __init__(self):
        self.last = {}

    def get_ships(self):
        data = fetch(f"{AEGEAN_URL}?bbox={AEGEAN_BOX}&max_age={MAX_AGE}")
        for feature in data["features"]:
            p = feature["properties"]
            # Other messages, such as a change of name, repeat the last position
            # with a new time. Used as positions, they would look like jumps.
            if p.get("kind") != "vessel" or "PositionReport" not in (p.get("msg_type") or ""):
                continue
            heard = calendar.timegm(time.strptime(p["seen"][:19], "%Y-%m-%dT%H:%M:%S"))
            lon, lat = feature["geometry"]["coordinates"]
            self.last[p["mmsi"]] = make_ship(self.name, p["mmsi"], heard, lat, lon, {
                "name": p.get("name"), "shipType": p.get("type"), "imo": p.get("imo"),
                "destination": p.get("destination"), "draught": (p.get("draught") or 0) * 10,
                "callSign": p.get("callsign"), "eta": pack_eta(p.get("eta")),
                "referencePointA": p.get("to_bow"), "referencePointB": p.get("to_stern"),
                "referencePointC": p.get("to_port"), "referencePointD": p.get("to_starboard"),
            }, {"sog": p.get("sog"), "cog": p.get("cog"), "heading": p.get("heading"),
                "navStat": p.get("nav_status")})
        now = time.time()
        self.last = {i: s for i, s in self.last.items() if now - s["heard"] <= MAX_AGE}
        return list(self.last.values())


def pack_eta(text):
    """Turn '12-25 08:00' into the single number that AIS and the Baltic feed use."""
    found = re.fullmatch(r"(\d\d)-(\d\d) (\d\d):(\d\d)", text or "")
    if not found:
        return 0
    month, day, hour, minute = map(int, found.groups())
    return month << 16 | day << 11 | hour << 6 | minute


FEEDS = [Baltic(), Aegean()]
