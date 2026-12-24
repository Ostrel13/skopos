"""Everything we know about one ship: what it is, what it has done, who it met."""
import re
import time

import meet
from detect import distance_km, hours

DAY = 24 * 3600
STOPPED = 0.5             # knots
STOP_AFTER = 60 * 60      # shorter stops are left off the timeline
JUMP_SPEED = 60           # knots; faster steps are false positions, so not counted as distance
MET_AFTER = 30 * 60       # seconds side by side before two ships count as connected

SCHEMA = """
CREATE TABLE IF NOT EXISTS destinations (
    ship_id INTEGER, time REAL, destination TEXT, PRIMARY KEY (ship_id, time)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS watchlist (
    ship_id INTEGER PRIMARY KEY, name TEXT, note TEXT, added REAL);
"""

STATUS = {0: "Under way", 1: "At anchor", 2: "Not under command", 3: "Restricted in moving",
          4: "Limited by depth", 5: "Moored", 6: "Aground", 7: "Fishing", 8: "Sailing",
          11: "Towing astern", 12: "Pushing or towing", 14: "Emergency beacon"}
TYPES = {30: "Fishing boat", 31: "Towing vessel", 32: "Large towing vessel", 33: "Dredger",
         34: "Diving vessel", 35: "Military vessel", 36: "Sailing boat", 37: "Pleasure boat",
         50: "Pilot boat", 51: "Search and rescue", 52: "Tug", 53: "Port tender",
         54: "Pollution control", 55: "Law enforcement", 58: "Medical transport"}
FAMILIES = {4: "High-speed craft", 6: "Passenger ship", 7: "Cargo ship", 8: "Tanker"}

# UN port codes and spellings seen in the feed
PORTS = {
    "Piraeus": "GRPIR PIRAEUS", "Istanbul": "TRIST ISTANBUL", "Izmir": "TRIZM IZMIR",
    "Novorossiysk": "RUNVS NOVOROSSIYSK", "Aliaga": "TRALI ALIAGA",
    "Ust-Luga": "RUULU RUUST USTLUGA ULU", "St Petersburg": "RULED LED STPETERSBURG SAINTPETERSBURG SPB",
    "Primorsk": "RUPRI PRIMORSK", "Vysotsk": "RUVYS VYSOTSK", "Vyborg": "RUVYB VYBORG",
    "Kaliningrad": "RUKGD KALININGRAD", "Helsinki": "FIHEL HELSINKI", "Turku": "FITKU TURKU",
    "Rauma": "FIRAU RAUMA", "Uusikaupunki": "FIUKI UUSIKAUPUNKI", "Kotka": "FIKTK KOTKA",
    "Hamina": "FIHMN HAMINA", "Hanko": "FIHKO HANKO", "Kokkola": "FIKOK KOKKOLA", "Raahe": "FIRAA RAAHE",
    "Porvoo": "FISKV FIPRV SKOLDVIK PORVOO", "Mariehamn": "FIMHQ MARIEHAMN", "Oulu": "FIOUL OULU",
    "Kemi": "FIKEM KEMI", "Pori": "FIPOR PORI", "Vaasa": "FIVAA VAASA", "Loviisa": "FILOV LOVIISA VALKO",
    "Tallinn": "EETLL TALLINN", "Muuga": "EEMUG MUUGA", "Paldiski": "EEPLA EEPAS PALDISKI",
    "Stockholm": "SESTO STOCKHOLM", "Gävle": "SEGVX GAVLE", "Luleå": "SELLA LULEA", "Riga": "LVRIX RIGA",
    "Klaipeda": "LTKLJ KLAIPEDA", "Gdansk": "PLGDN GDANSK", "Port Said": "EGPSD PORTSAID",
    "Singapore": "SGSIN SINGAPORE", "Rotterdam": "NLRTM ROTTERDAM", "Antwerp": "BEANR ANTWERP",
    "Hamburg": "DEHAM HAMBURG",
}
PORT_NAMES = {code: name for name, codes in PORTS.items() for code in codes.split()}


def port(destination):
    """Turn a typed destination such as 'RU ULU' into a port name, if we know it."""
    last = re.split(r"[<>=]+", destination.upper())[-1]
    return PORT_NAMES.get(re.sub(r"[^A-Z]", "", last))


def eta(number):
    """Unpack the arrival time, which AIS squeezes into one number."""
    month, day, hour, minute = number >> 16 & 15, number >> 11 & 31, number >> 6 & 31, number & 63
    if not (1 <= month <= 12 and 1 <= day <= 31 and hour < 24 and minute < 60):
        return None
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    # The year isn't given, so a date in the last half year is one that has passed
    today = time.gmtime()
    days = (today.tm_mon - month) * 30.4 + today.tm_mday - day
    passed = 1 < days < 182 or days < -182
    return (f"{day} {months[month - 1]}, {hour:02d}:{minute:02d} UTC"
            + (" (out of date)" if passed else ""))


def details(d, p):
    """Fields for the map and profile, from the feed's vessel and position records."""
    number = d.get("shipType") or 0
    heading = p.get("heading")
    return {
        "type": TYPES.get(number) or FAMILIES.get(number // 10) or "Type not given",
        "hazard": "ABCD"[number % 10 - 1] if number // 10 in (4, 6, 7, 8) and 1 <= number % 10 <= 4 else None,
        "length": (d.get("referencePointA") or 0) + (d.get("referencePointB") or 0),
        "beam": (d.get("referencePointC") or 0) + (d.get("referencePointD") or 0),
        # Where the position sensor sits, measured from the bow and the port side
        "bow": d.get("referencePointA") or 0, "port_side": d.get("referencePointC") or 0,
        "heading": heading if heading is not None and heading < 360 else None,
        "nav": STATUS.get(p.get("navStat"), "Not given"),
        "call_sign": (d.get("callSign") or "").strip(), "eta": eta(d.get("eta") or 0),
        "port": port(d.get("destination") or ""),
    }


def save_destinations(db, ships, known, now):
    new = [(s["id"], now, s["destination"]) for s in ships
           if s["destination"] != "Not given" and known.get(s["id"]) != s["destination"]]
    with db:
        db.executemany("INSERT OR IGNORE INTO destinations VALUES (?,?,?)", new)
    known.update((ship_id, destination) for ship_id, _, destination in new)


def find_stops(points):
    """Return (start, end) for each long stop. end is None if it is still stopped."""
    stops, start, last = [], None, None
    for heard, _, _, speed in points:
        if speed is not None and speed <= STOPPED:
            start = start or heard
            last = heard
        elif start:
            if last - start >= STOP_AFTER:
                stops.append((start, heard))
            start = None
    if start and last - start >= STOP_AFTER:
        stops.append((start, None))
    return stops


def profile(db, ship_id, now):
    points = db.execute("SELECT heard, lat, lon, speed FROM positions WHERE ship_id = ? AND heard > ?"
                        " ORDER BY heard", (ship_id, now - DAY)).fetchall()
    first = db.execute("SELECT MIN(heard) FROM positions WHERE ship_id = ?", (ship_id,)).fetchone()[0]
    sailed = 0
    for a, b in zip(points, points[1:]):
        km = distance_km(a[1], a[2], b[1], b[2])
        if km / 1.852 / ((b[0] - a[0]) / 3600) <= JUMP_SPEED:
            sailed += km

    events = [(first, "First heard by this app")] if first else []
    for start, end in find_stops(points):
        # A stop at the very start of our data began earlier than we can know
        begun = "Already stopped" if start == points[0][0] else "Stopped"
        events.append((start, f"{begun}, for {hours(end - start)}" if end else f"{begun}, and hasn't moved since"))
    for table, column, text in (("destinations", "destination", "Destination changed from {} to {}"),
                                ("draughts", "draught", "Reported depth in the water went from {} m to {} m")):
        rows = db.execute(f"SELECT time, {column} FROM {table} WHERE ship_id = ? ORDER BY time",
                          (ship_id,)).fetchall()
        events += [(b[0], text.format(a[1], b[1])) for a, b in zip(rows, rows[1:])]

    links = []
    for a, b, start, last, together in db.execute(
            "SELECT a, b, start, last, together FROM meetings WHERE (a = ? OR b = ?) AND together >= ?"
            " ORDER BY last DESC LIMIT 12", (ship_id, ship_id, MET_AFTER)).fetchall():
        other = b if a == ship_id else a
        found = db.execute("SELECT name, kind FROM ships WHERE ship_id = ?", (other,)).fetchone()
        place = db.execute("SELECT lat, lon FROM positions WHERE ship_id = ? ORDER BY heard DESC LIMIT 1",
                           (other,)).fetchone()
        tracks = [db.execute("SELECT lat, lon FROM positions WHERE ship_id = ? AND heard BETWEEN ? AND ?",
                             (ship, start - meet.RECENT, last)).fetchall() for ship in (a, b)]
        if not found or not place or not all(tracks):
            continue
        at_sea = min(meet.drift(track) for track in tracks) >= meet.DRIFT_M
        links.append({"id": other, "name": found[0], "kind": found[1], "lat": place[0], "lon": place[1],
                      "at_sea": at_sea, "text": f"Side by side for {hours(together)},"
                      f" {'in open water' if at_sea else 'probably in port'}"})
    links.sort(key=lambda link: not link["at_sea"])

    step = max(1, len(points) // 160)
    note = db.execute("SELECT note FROM watchlist WHERE ship_id = ?", (ship_id,)).fetchone()
    return {"first": first, "sailed": round(sailed), "links": links,
            "watched": note is not None, "note": note[0] if note else "",
            "speeds": [[round(p[0]), p[3]] for p in points[::step] if p[3] is not None],
            "timeline": [{"time": t, "text": text} for t, text in sorted(events, reverse=True)]}


def watch(db, ship_id, name, note, now):
    """Add a ship to the watchlist, or update its note."""
    with db:
        db.execute("INSERT INTO watchlist VALUES (?,?,?,?) ON CONFLICT (ship_id)"
                   " DO UPDATE SET note = excluded.note, name = excluded.name",
                   (ship_id, name[:80], note[:2000], now))


def unwatch(db, ship_id):
    with db:
        db.execute("DELETE FROM watchlist WHERE ship_id = ?", (ship_id,))
