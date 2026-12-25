"""Skopos: live map of ships in the Baltic and the Aegean, with saved history.

Every position is recorded in history.db while the app is running.
The map itself is page.html. The rules are in their own files:
detect.py (silences), meet.py (meetings), spoof.py (impossible positions),
identity.py (new names and flags), pipelines.py (slowing near pipelines), combine.py (several signs at once), coverage.py (where we can hear), sanctions.py (sanctions lists).
vessel.py builds the profile of one ship, briefing.py the daily report, and
casefile.py a printable report. verdicts.py keeps score of how the rules are doing.

Ship data: Fintraffic / digitraffic.fi, licence CC BY 4.0. No key needed.
Needs only Python itself, no extra packages.
"""
import json
import os
import sqlite3
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import briefing
import casefile
import combine
import coverage
import detect
import feeds
import identity
import meet
import pipelines
import sanctions
import spoof
import verdicts
import vessel

PORT = int(os.environ.get("PORT", "8000"))
DB_FILE = os.environ.get("DB_FILE", str(Path(__file__).with_name("history.db")))

SAVE_MOVING = 60          # save a moving ship at most this often (seconds)
SAVE_STILL = 5 * 60       # save a stopped ship at most this often (seconds)
DETECT_EVERY = 60         # seconds between searches for silent ships and meetings
COVERAGE_EVERY = 10 * 60  # seconds between updates of the coverage map
REPLAY_STEP = 5 * 60      # keep one position per ship for each step of the replay
TRAIL_HOURS = 24          # how much history to draw when a ship is clicked

state = {"regions": {feed.name: {"status": "Starting", "ships": [], "updated": None}
                     for feed in feeds.FEEDS},
         "saved": 0, "coverage": {}, "traffic": {}, "spots": [], "pipes": [], "slowed": [], "listings": {}, "sanctions_problem": None}

# "listening" records each time a region's feed answered. Without it, a gap caused by
# this app being closed, or by a feed being down, would look like ships going silent.
SCHEMA = """
CREATE TABLE IF NOT EXISTS positions (
    ship_id INTEGER, heard REAL, lat REAL, lon REAL, speed REAL, course REAL,
    PRIMARY KEY (ship_id, heard)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ships (
    ship_id INTEGER PRIMARY KEY, name TEXT, kind TEXT, destination TEXT, last_heard REAL,
    imo INTEGER, region TEXT DEFAULT 'baltic');
CREATE TABLE IF NOT EXISTS listening (
    region TEXT, time REAL, PRIMARY KEY (region, time)) WITHOUT ROWID;
"""


def open_db():
    db = sqlite3.connect(DB_FILE, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'ships'").fetchone():
        columns = [c[1] for c in db.execute("PRAGMA table_info(ships)")]
        if "imo" not in columns:
            db.execute("ALTER TABLE ships ADD COLUMN imo INTEGER")
        if "region" not in columns:
            db.execute("ALTER TABLE ships ADD COLUMN region TEXT DEFAULT 'baltic'")
    db.executescript(SCHEMA + detect.SCHEMA + meet.SCHEMA + spoof.SCHEMA + identity.SCHEMA + vessel.SCHEMA
                     + verdicts.SCHEMA)
    # Earlier versions covered only the Baltic and called this table "checks"
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'checks'").fetchone():
        with db:
            db.execute("INSERT OR IGNORE INTO listening SELECT 'baltic', time FROM checks")
            db.execute("DROP TABLE checks")
    return db


def save(db, region, ships, last_saved, now):
    """Save new positions, skipping ones too close in time to the last saved."""
    rows = []
    for s in ships:
        gap = SAVE_MOVING if (s["speed"] or 0) > 0.5 else SAVE_STILL
        if s["heard"] - last_saved.get(s["id"], 0) >= gap:
            rows.append((s["id"], s["heard"], s["lat"], s["lon"], s["speed"], s["course"]))
    with db:
        db.executemany("INSERT OR IGNORE INTO positions VALUES (?,?,?,?,?,?)", rows)
        db.executemany("INSERT OR REPLACE INTO ships (ship_id, name, kind, destination, last_heard, imo, region)"
                       " VALUES (?,?,?,?,?,?,?)", [
            (s["id"], s["name"], s["kind"], s["destination"], s["heard"], s["imo"], region)
            for s in ships])
        # If the feed is stuck on old data, we are not really listening
        if any(now - s["heard"] < 300 for s in ships):
            db.execute("INSERT OR IGNORE INTO listening VALUES (?,?)", (region, now))
    last_saved.update((row[0], row[1]) for row in rows)
    return len(rows)


def newest_code():
    """When the program files last changed, to notice an update while we are running."""
    return max(file.stat().st_mtime for file in Path(__file__).parent.glob("*.py"))


CODE_AT_START = newest_code()


def find_flags(db, now):
    """Run every report and return all flags, most important first."""
    listings = state["listings"]
    spots = state["spots"]
    silences = detect.report(db, now, listings, state["coverage"], state["traffic"], spots)
    flags = (silences["flags"] + meet.report(db, now, listings)
             + spoof.report(db, now, listings, known=spots) + identity.report(db, now, listings)
             + [dict(f) for f in state["slowed"]])
    names = {i: rest for i, *rest in db.execute("SELECT ship_id, name, kind FROM ships")}
    verdicts.attach(db, flags)
    critical = combine.find_critical(flags, names)
    verdicts.attach(db, critical)
    flags += critical
    order = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
    flags.sort(key=lambda f: (order[f["priority"]], -f["time"]))
    return flags, silences["listened"]


def get_flags(db):
    flags, listened = find_flags(db, time.time())
    listings = state["listings"]
    seen = db.execute("SELECT DISTINCT imo, region FROM ships WHERE imo > 0").fetchall()
    return {"flags": flags, "listened": listened, "record": verdicts.record(db),
            "restart": newest_code() > CODE_AT_START,
            "sanctioned_seen": {name: sum(1 for i, region in seen if region == name
                                         and i in listings and listings[i]["by"])
                               for name in state["regions"]},
            "sanctions_problem": state["sanctions_problem"]}


def get_briefing(db):
    now = time.time()
    return briefing.build(db, now, state["listings"], find_flags(db, now)[0])


def get_vessel(db, ship_id):
    return vessel.profile(db, ship_id, time.time())


def get_case(db, ship_id):
    now = time.time()
    ship = next((s for r in state["regions"].values() for s in r["ships"] if s["id"] == ship_id), None)
    return casefile.build(db, now, ship_id, ship, state["listings"], find_flags(db, now)[0])


def get_interference(db):
    return spoof.interference(db, time.time())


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


def update_pipelines():
    """Load the pipelines, and fetch them again once a month."""
    while True:
        try:
            problem = pipelines.refresh()
            state["pipes"] = pipelines.load()
            if problem:
                print(problem)
        except Exception as error:
            print(f"Problem with the pipelines: {error}")
        time.sleep(3600)


def fill_numbers(db, ships):
    """Add missing IMO numbers, so ships that vanished early can still be matched."""
    missing = {i for (i,) in db.execute("SELECT ship_id FROM ships WHERE imo IS NULL")}
    with db:
        db.executemany("UPDATE ships SET imo = ? WHERE ship_id = ?", [
            (s["imo"], s["id"]) for s in ships if s["id"] in missing])


def update_forever():
    db = open_db()
    memory = {
        "saved": dict(db.execute("SELECT ship_id, MAX(heard) FROM positions GROUP BY ship_id")),
        "draughts": dict(db.execute("SELECT ship_id, draught FROM draughts ORDER BY time")),
        "destinations": dict(db.execute("SELECT ship_id, destination FROM destinations ORDER BY time")),
        "names": {i: (name, imo) for i, name, imo in db.execute(
            "SELECT ship_id, name, imo FROM identities ORDER BY time")},
    }
    state["saved"] = db.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
    due = {feed.name: 0 for feed in feeds.FEEDS}
    detected_at = covered_at = 0
    while True:
        for feed in feeds.FEEDS:
            if time.time() >= due[feed.name]:
                due[feed.name] = time.time() + feed.every
                update_region(db, feed, memory)
        if time.time() - covered_at > COVERAGE_EVERY:
            covered_at = time.time()
            try:
                state["coverage"] = coverage.measure(db, covered_at)
                state["traffic"] = detect.count_traffic(db, covered_at)
            except Exception as error:
                print(f"Problem while mapping coverage: {error}")
        if time.time() - detected_at > DETECT_EVERY:
            detected_at = time.time()
            try:
                look_for_events(db, detected_at)
            except Exception as error:
                print(f"Problem while looking for events: {error}")
        time.sleep(5)


def update_region(db, feed, memory):
    """Fetch one region. A problem in one region doesn't stop the others."""
    region = state["regions"][feed.name]
    try:
        ships = feed.get_ships()
        now = time.time()
        fill_numbers(db, ships)
        state["saved"] += save(db, feed.name, ships, memory["saved"], now)
        meet.save_draughts(db, ships, memory["draughts"], now)
        vessel.save_destinations(db, ships, memory["destinations"], now)
        identity.save(db, ships, memory["names"], now)
        region.update(ships=ships, updated=now, status="Connected")
    except Exception as error:
        region["status"] = f"Problem: {error}, retrying"
        print(f"{feed.name}: {region['status']}")


def look_for_events(db, now):
    detect.detect(db, now)
    meet.detect(db, now, state["listings"])
    spoof.detect(db, now)
    state["spots"] = spoof.false_spots(db, now)
    state["slowed"] = pipelines.report(db, now, state["listings"], state["pipes"], state["spots"])
    path = briefing.due(now)
    if path and state["listings"]:
        briefing.write(path, get_briefing(db))
        print(f"Wrote today's briefing: {path}")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            self.reply(PAGE_FILE.read_text(encoding="utf-8"), "text/html")
        elif url.path == "/ships":
            now = time.time()
            ships = [{**with_listing(s), "flag": identity.flag(s["id"]),
                      "age": max(0, round(now - s["heard"]))}
                     for region in state["regions"].values() for s in region["ships"]]
            regions = {name: {"status": r["status"],
                              "updated": round(now - r["updated"]) if r["updated"] else None}
                       for name, r in state["regions"].items()}
            self.reply({"regions": regions, "ships": ships, "saved": state["saved"]})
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
        elif url.path == "/case":
            ship_id = parse_qs(url.query).get("id", [""])[0]
            page = self.ask(get_case, int(ship_id)) if ship_id.isdigit() and len(ship_id) <= 10 else None
            if page:
                self.reply(page, "text/html")
            else:
                self.send_error(404)
        elif url.path == "/interference":
            self.reply(self.ask(get_interference))
        elif url.path == "/pipelines":
            self.reply(state["pipes"])
        elif url.path == "/coverage":
            self.reply(coverage.summarise(state["coverage"]))
        elif url.path == "/replay":
            self.reply(self.ask(get_replay))
        elif url.path == "/briefing":
            self.reply(self.ask(get_briefing), "text/html")
        else:
            self.send_error(404)

    def do_POST(self):
        """Save a change to the watchlist or a verdict. Only our own page may do this."""
        size = self.headers.get("Content-Length", "")
        if (self.path not in ("/watchlist", "/verdict") or self.headers.get("Content-Type") != "application/json"
                or not size.isdigit() or int(size) > 10000):
            self.send_error(400)
            return
        try:
            data = json.loads(self.rfile.read(int(size)))
            if self.path == "/verdict":
                self.ask(verdicts.save, str(data["key"]), str(data["type"]), str(data["name"]),
                         str(data["priority"]), str(data["verdict"]), str(data["reason"]),
                         data["random"], time.time())
                self.reply({"ok": True})
                return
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
    threading.Thread(target=update_pipelines, daemon=True).start()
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
