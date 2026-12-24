"""Skopos: live map of ships in the Gulf of Finland and northern Baltic, with saved history.

Every position is recorded in history.db while the app is running.
The map itself is page.html. The rules are in their own files:
detect.py (silences), meet.py (meetings), spoof.py (impossible positions),
identity.py (new names and flags), sanctions.py (sanctions lists).
vessel.py builds the profile of one ship, and briefing.py the daily report.

Ship data: Fintraffic / digitraffic.fi, licence CC BY 4.0. No key needed.
Needs only Python itself, no extra packages.
"""
import gzip
import json
import os
import sqlite3
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import briefing
import detect
import identity
import meet
import sanctions
import spoof
import vessel

API = os.environ.get("AIS_URL", "https://meri.digitraffic.fi/api/ais/v1")
PORT = int(os.environ.get("PORT", "8000"))
DB_FILE = os.environ.get("DB_FILE", str(Path(__file__).with_name("history.db")))

POSITIONS_EVERY = 20      # seconds between position updates
DETAILS_EVERY = 10 * 60   # seconds between name/type updates
MAX_AGE = 30 * 60         # hide ships not heard from in this many seconds
SAVE_MOVING = 60          # save a moving ship at most this often (seconds)
SAVE_STILL = 5 * 60       # save a stopped ship at most this often (seconds)
DETECT_EVERY = 60         # seconds between searches for silent ships and meetings
REPLAY_STEP = 5 * 60      # keep one position per ship for each step of the replay
TRAIL_HOURS = 24          # how much history to draw when a ship is clicked

state = {"status": "Starting", "ships": [], "details": {}, "updated": None, "saved": 0,
         "listings": {}, "sanctions_problem": None}

# "checks" records each time we successfully asked for data. Without it, a gap
# caused by this app being closed would look like a ship going silent.
SCHEMA = """
CREATE TABLE IF NOT EXISTS positions (
    ship_id INTEGER, heard REAL, lat REAL, lon REAL, speed REAL, course REAL,
    PRIMARY KEY (ship_id, heard)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ships (
    ship_id INTEGER PRIMARY KEY, name TEXT, kind TEXT, destination TEXT, last_heard REAL,
    imo INTEGER);
CREATE TABLE IF NOT EXISTS checks (time REAL PRIMARY KEY) WITHOUT ROWID;
"""


def fetch(path):
    request = urllib.request.Request(API + path, headers={
        "Accept-Encoding": "gzip",
        "Digitraffic-User": "Skopos/1.0",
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


def build_ships(positions, details, now):
    """Join positions with names, dropping ships that are too old."""
    ships = []
    for feature in positions["features"]:
        p = feature["properties"]
        heard = p["timestampExternal"] / 1000
        if now - heard > MAX_AGE:
            continue
        lon, lat = feature["geometry"]["coordinates"]
        d = details.get(feature["mmsi"], {})
        ships.append({
            "id": feature["mmsi"],
            "name": (d.get("name") or "").strip() or "Unknown",
            "kind": kind(d.get("shipType")),
            "imo": d.get("imo") or 0,
            "destination": (d.get("destination") or "").strip() or "Not given",
            "draught": (d.get("draught") or 0) / 10,  # metres, 0 if not given
            "lat": lat,
            "lon": lon,
            # AIS uses 102.3 knots and 360 degrees to mean "not available"
            "speed": p["sog"] if p["sog"] < 102 else None,
            "course": p["cog"] if p["cog"] < 360 else None,
            "heard": heard,
            **vessel.details(d, p),
        })
    return ships


def open_db():
    db = sqlite3.connect(DB_FILE, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'ships'").fetchone():
        if "imo" not in [c[1] for c in db.execute("PRAGMA table_info(ships)")]:
            db.execute("ALTER TABLE ships ADD COLUMN imo INTEGER")
    db.executescript(SCHEMA + detect.SCHEMA + meet.SCHEMA + spoof.SCHEMA + identity.SCHEMA + vessel.SCHEMA)
    return db


def save(db, ships, last_saved, now):
    """Save new positions, skipping ones too close in time to the last saved."""
    rows = []
    for s in ships:
        gap = SAVE_MOVING if (s["speed"] or 0) > 0.5 else SAVE_STILL
        if s["heard"] - last_saved.get(s["id"], 0) >= gap:
            rows.append((s["id"], s["heard"], s["lat"], s["lon"], s["speed"], s["course"]))
    with db:
        db.executemany("INSERT OR IGNORE INTO positions VALUES (?,?,?,?,?,?)", rows)
        db.executemany("INSERT OR REPLACE INTO ships (ship_id, name, kind, destination, last_heard, imo)"
                       " VALUES (?,?,?,?,?,?)", [
            (s["id"], s["name"], s["kind"], s["destination"], s["heard"], s["imo"])
            for s in ships])
        # If the feed is stuck on old data, we are not really listening
        if any(now - s["heard"] < 180 for s in ships):
            db.execute("INSERT OR IGNORE INTO checks VALUES (?)", (now,))
    last_saved.update((row[0], row[1]) for row in rows)
    return len(rows)


def find_flags(db, now):
    """Run every report and return all flags, most important first."""
    listings = state["listings"]
    silences = detect.report(db, now, listings)
    flags = (silences["flags"] + meet.report(db, now, listings)
             + spoof.report(db, now, listings) + identity.report(db, now, listings))
    order = {"High": 0, "Medium": 1, "Low": 2}
    flags.sort(key=lambda f: (order[f["priority"]], -f["time"]))
    return flags, silences["listened"]


def get_flags(db):
    flags, listened = find_flags(db, time.time())
    listings = state["listings"]
    seen = [i for (i,) in db.execute("SELECT DISTINCT imo FROM ships WHERE imo > 0")]
    return {"flags": flags, "listened": listened,
            "sanctioned_seen": sum(1 for i in seen if i in listings and listings[i]["by"]),
            "sanctions_problem": state["sanctions_problem"]}


def get_briefing(db):
    now = time.time()
    return briefing.build(db, now, state["listings"], find_flags(db, now)[0])


def get_vessel(db, ship_id):
    return vessel.profile(db, ship_id, time.time())


def get_watchlist(db):
    return [{"id": i, "name": name, "note": note} for i, name, note in db.execute(
        "SELECT ship_id, name, note FROM watchlist ORDER BY name")]


def get_replay(db):
    """Return a thinned track for every ship over the last TRAIL_HOURS."""
    now = time.time()
    ships = {}
    for ship_id, heard, lat, lon in db.execute(
            "SELECT ship_id, MAX(heard), lat, lon FROM positions WHERE heard > ?"
            " GROUP BY ship_id, CAST(heard / ? AS INTEGER) ORDER BY ship_id, 2",
            (now - TRAIL_HOURS * 3600, REPLAY_STEP)):
        ships.setdefault(ship_id, []).append([round(heard), round(lat, 4), round(lon, 4)])
    result = []
    for ship_id, name, kind, imo in db.execute("SELECT ship_id, name, kind, imo FROM ships"):
        if ship_id in ships:
            listing = state["listings"].get(imo)
            result.append({"name": name, "kind": kind, "track": ships[ship_id],
                           "sanctioned": bool(listing and listing["by"])})
    return result


def get_trail(db, ship_id):
    """Return recent saved positions for one ship, oldest first."""
    return db.execute(
        "SELECT lat, lon, heard FROM positions WHERE ship_id = ? AND heard > ? ORDER BY heard",
        (ship_id, time.time() - TRAIL_HOURS * 3600)).fetchall()


def with_listing(ship):
    """Add the ship's sanctions listing, if it has one."""
    listing = state["listings"].get(ship["imo"])
    if not listing:
        return ship
    return {**ship, "listing": {"sanctioned": bool(listing["by"]), "url": listing["url"],
                                "text": sanctions.describe(listing, ship["name"])}}


def update_sanctions():
    """Keep the sanctions list fresh without holding up the ship positions."""
    while True:
        try:
            problem = sanctions.refresh()
            state["listings"] = sanctions.load()
            if problem or state["listings"]:
                state["sanctions_problem"] = problem
        except Exception as error:
            state["sanctions_problem"] = f"Problem with the sanctions list: {error}"
        time.sleep(sanctions.RETRY)


def fill_numbers(db, details):
    """Add missing IMO numbers, so ships that vanished early can still be matched."""
    missing = db.execute("SELECT ship_id FROM ships WHERE imo IS NULL").fetchall()
    with db:
        db.executemany("UPDATE ships SET imo = ? WHERE ship_id = ?", [
            (details[i].get("imo") or 0, i) for (i,) in missing if i in details])


def update_forever():
    db = open_db()
    last_saved = dict(db.execute("SELECT ship_id, MAX(heard) FROM positions GROUP BY ship_id"))
    draughts = dict(db.execute("SELECT ship_id, draught FROM draughts ORDER BY time"))
    destinations = dict(db.execute("SELECT ship_id, destination FROM destinations ORDER BY time"))
    names = {i: (name, imo) for i, name, imo in db.execute(
        "SELECT ship_id, name, imo FROM identities ORDER BY time")}
    state["saved"] = db.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
    details_at = None
    detected_at = 0
    while True:
        try:
            if details_at is None or time.time() - details_at > DETAILS_EVERY:
                state["details"] = {v["mmsi"]: v for v in fetch("/vessels")}
                fill_numbers(db, state["details"])
                details_at = time.time()
            positions = fetch("/locations")
            now = time.time()
            state["ships"] = build_ships(positions, state["details"], now)
            state["updated"] = now
            state["saved"] += save(db, state["ships"], last_saved, now)
            meet.save_draughts(db, state["ships"], draughts, now)
            vessel.save_destinations(db, state["ships"], destinations, now)
            identity.save(db, state["ships"], names, now)
            if now - detected_at > DETECT_EVERY:
                detect.detect(db, now)
                meet.detect(db, now, state["listings"])
                spoof.detect(db, now)
                detected_at = now
                path = briefing.due(now)
                if path and state["listings"]:
                    briefing.write(path, get_briefing(db))
                    print(f"Wrote today's briefing: {path}")
            state["status"] = "Connected"
        except Exception as error:
            state["status"] = f"Problem: {error}, retrying"
            print(state["status"])
        time.sleep(POSITIONS_EVERY)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            self.reply(PAGE_FILE.read_text(encoding="utf-8"), "text/html")
        elif url.path == "/ships":
            now = time.time()
            ships = [{**with_listing(s), "flag": identity.flag(s["id"]),
                      "age": max(0, round(now - s["heard"]))}
                     for s in state["ships"]]
            updated = round(now - state["updated"]) if state["updated"] else None
            self.reply({"status": state["status"], "ships": ships,
                        "updated": updated, "saved": state["saved"]})
        elif url.path in ("/trail", "/vessel"):
            ship_id = parse_qs(url.query).get("id", [""])[0]
            if ship_id.isdigit() and len(ship_id) <= 10:
                question = get_trail if url.path == "/trail" else get_vessel
                self.reply(self.ask(question, int(ship_id)))
            else:
                self.send_error(400)
        elif url.path == "/flags":
            self.reply(self.ask(get_flags))
        elif url.path == "/watchlist":
            self.reply(self.ask(get_watchlist))
        elif url.path == "/replay":
            self.reply(self.ask(get_replay))
        elif url.path == "/briefing":
            self.reply(self.ask(get_briefing), "text/html")
        else:
            self.send_error(404)

    def do_POST(self):
        """Add or remove a ship on the watchlist. Only our own page may do this."""
        size = self.headers.get("Content-Length", "")
        if (self.path != "/watchlist" or self.headers.get("Content-Type") != "application/json"
                or not size.isdigit() or int(size) > 10000):
            self.send_error(400)
            return
        try:
            data = json.loads(self.rfile.read(int(size)))
            ship_id = int(data["id"])
            if data["watch"]:
                self.ask(vessel.watch, ship_id, str(data["name"]), str(data["note"]), time.time())
            else:
                self.ask(vessel.unwatch, ship_id)
        except (ValueError, KeyError, TypeError):
            self.send_error(400)
            return
        self.reply({"ok": True})

    def ask(self, question, *args):
        """Answer a question from the database, using a connection of our own."""
        db = sqlite3.connect(DB_FILE, timeout=30)
        try:
            return question(db, *args)
        finally:
            db.close()

    def reply(self, content, content_type="application/json"):
        body = (content if isinstance(content, str) else json.dumps(content)).encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


PAGE_FILE = Path(__file__).with_name("page.html")


class Server(ThreadingHTTPServer):
    # On Windows, reusing the address would let two copies run at once
    allow_reuse_address = os.name != "nt"


def main():
    try:
        server = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        raise SystemExit("The app is already running. Close its other window first.")
    open_db().close()
    threading.Thread(target=update_sanctions, daemon=True).start()
    threading.Thread(target=update_forever, daemon=True).start()
    url = f"http://localhost:{PORT}"
    print(f"Skopos is running at {url}\nClose this window to stop it.")
    if not os.environ.get("NO_BROWSER"):
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
