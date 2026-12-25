"""Spot ships that change their name or flag.

  Name change   the same radio ID (MMSI) starts broadcasting a clearly different
                name.
  Flag change   the same ship (IMO number) turns up with a new radio ID. The
                first three digits of a radio ID give the country.

Medium for tankers, Low otherwise, and one level higher if the ship is on a
sanctions list. If a radio ID switches back to a name it used before, that is
one alert about two names on the same ID, however often it switches: two
transmitters are probably sharing the ID. Ships are legally renamed and reflagged when they are sold, so
on its own this proves nothing.
"""
from difflib import SequenceMatcher

import sanctions
from detect import LOOK_BACK

SIMILAR = 0.75            # names this alike are treated as typing differences

SCHEMA = """
CREATE TABLE IF NOT EXISTS identities (
    ship_id INTEGER, time REAL, name TEXT, imo INTEGER, PRIMARY KEY (ship_id, time)) WITHOUT ROWID;
"""

COUNTRIES = {
    "Albania": "201", "Germany": "211 218", "Cyprus": "209 210 212", "Malta": "215 229 248 249 256",
    "Denmark": "219 220", "Spain": "224 225", "France": "226 227 228", "Finland": "230",
    "UK": "232 233 234 235", "Greece": "237 239 240 241", "Netherlands": "244 245 246",
    "Italy": "247", "Portugal (Madeira)": "255", "Norway": "257 258 259", "Poland": "261",
    "Sweden": "265 266", "Turkey": "271", "Ukraine": "272", "Russia": "273", "Latvia": "275",
    "Estonia": "276", "Lithuania": "277", "Antigua and Barbuda": "304 305",
    "Bahamas": "308 309 311", "Belize": "312", "Barbados": "314",
    "Panama": "351 352 353 354 355 356 357 370 371 372 373 374", "India": "419", "China": "412 413 414",
    "Iran": "422", "Hong Kong": "477", "Vietnam": "574", "Cook Islands": "518",
    "Marshall Islands": "538", "Singapore": "563 564 565 566", "Cameroon": "613", "Comoros": "616 620",
    "Gabon": "626", "Gambia": "629", "Guinea-Bissau": "630", "Liberia": "636 637",
    "Sierra Leone": "667", "Tanzania": "674 677",
}
FLAGS = {code: country for country, codes in COUNTRIES.items() for code in codes.split()}


def flag(ship_id):
    code = str(ship_id)[:3]
    return FLAGS.get(code, f"country code {code}")


def valid_imo(imo):
    """The last digit of a real IMO number is a checksum of the others."""
    digits = str(imo or 0)
    return len(digits) == 7 and sum(int(d) * w for d, w in zip(digits, range(7, 1, -1))) % 10 == int(digits[6])


def placeholder(imo):
    """True for numbers nobody was given, such as 1234567 or 7654321."""
    digits = str(imo or 0)
    return len(digits) == 7 and (digits in "0123456789" or digits in "9876543210"
                                 or digits.rstrip("0") in ("1234", "12345", "123456")
                                 or len(set(digits)) == 1)


def differ(a, b):
    a, b = a.upper().replace(" ", ""), b.upper().replace(" ", "")
    return SequenceMatcher(None, a, b).ratio() < SIMILAR


def save(db, ships, known, now):
    """Record a ship's name and IMO number when either one changes."""
    new = [(s["id"], now, s["name"], s["imo"]) for s in ships
           if s["name"] != "Unknown" and known.get(s["id"]) != (s["name"], s["imo"])]
    with db:
        db.executemany("INSERT OR IGNORE INTO identities VALUES (?,?,?,?)", new)
    known.update((ship_id, (name, imo)) for ship_id, _, name, imo in new)


def report(db, now, listings, look_back=LOOK_BACK):
    by_id, by_imo, flags = {}, {}, []
    used, switching = {}, {}
    where = {i: rest for i, *rest in db.execute("SELECT ship_id, kind, last_heard FROM ships")}
    for ship_id, time, name, imo in db.execute(
            "SELECT ship_id, time, name, imo FROM identities ORDER BY time"):
        before = by_id.get(ship_id)
        changes = []
        if before and differ(before, name):
            changes.append(("name", f"Changed its broadcast name from {before} to {name}."))
            earlier = used.setdefault(ship_id, [before])
            if ship_id in switching or not all(differ(name, old) for old in earlier):
                switching.setdefault(ship_id, []).append(time)
            earlier.append(name)
        by_id[ship_id] = name
        if valid_imo(imo) and not placeholder(imo):
            old = by_imo.get(imo)
            if old and old != ship_id:
                text = (f"IMO {imo} moved from radio ID {old} ({flag(old)})"
                        f" to {ship_id} ({flag(ship_id)}).")
                changes.append(("flag" if flag(old) != flag(ship_id) else "radio ID", text))
            by_imo[imo] = ship_id
        if not changes or time < now - look_back or ship_id not in where:
            continue
        place = db.execute("SELECT lat, lon FROM positions WHERE ship_id = ? ORDER BY"
                           " ABS(heard - ?) LIMIT 1", (ship_id, time)).fetchone()
        if not place:
            continue
        kind = where[ship_id][0]
        listing = listings.get(imo)
        evidence = [text for _, text in changes]
        if placeholder(imo):
            evidence.append(f"Its IMO number, {imo}, looks like a placeholder and not a real one.")
        if listing:
            evidence.append(sanctions.describe(listing, name))
        level = (kind == "Tanker") + bool(listing and listing["by"])
        priority = ("Low", "Medium", "High")[level]
        flags.append({
            "type": "identity", "key": f"i{ship_id}-{time}", "ids": [ship_id], "lat": place[0], "lon": place[1],
            "time": time, "priority": priority, "title": f"{name} ({kind})",
            "status": "Ring: where it was when we noticed.",
            "label": f"{priority}: {name}, new {' and '.join(what for what, _ in changes)}",
            "evidence": evidence,
            "innocent": ["Ships are legally renamed and reflagged, often when sold.",
                         "A crew member may have corrected or mistyped the details."]})
    return merge_switching(flags, used, switching)


def merge_switching(flags, used, switching):
    """Turn repeated switches between the same names into one alert per ship."""
    kept, merged = [], {}
    for f in flags:
        ship_id = f["ids"][0]
        if ship_id not in switching:
            kept.append(f)
        elif ship_id in merged:
            merged[ship_id].update(time=f["time"])      # keep the first key, so it stays one alert
        else:
            names = list(dict.fromkeys(used[ship_id]))
            count = {2: "two", 3: "three"}.get(len(names), str(len(names)))
            merged[ship_id] = {
                **f, "title": f"{names[0]} ({f['title'].rsplit('(', 1)[1]}",
                "label": f"{f['priority']}: {names[0]}, {count} names on the same ID",
                "evidence": [f"The same radio ID has switched between {' and '.join(names)}"
                             f" {len(used[ship_id]) - 1} times."] + f["evidence"][1:],
                "innocent": ["Two transmitters may be sharing one ID, for example on ships that are"
                             " still being built or fitted out.",
                             "The equipment may be being tested or set up."]}
    return kept + list(merged.values())
