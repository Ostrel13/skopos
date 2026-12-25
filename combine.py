"""The top level, Critical: several independent signs on the same ship.

The rule, in full:

  Critical  if one ship has two or more different kinds of alert that began
            within a day of each other, each at least Medium and at least one
            High. Position jumps shared by several ships don't count, because
            those ships are victims of GPS interference. Meetings in a busy
            anchorage don't count, because ships lie close together there and
            refuel there every day. Alerts you marked as explained don't
            count either.

Each silence counts once. A silence can raise a meeting by one level (see
meet.py), so here a meeting is judged without that rise. Otherwise one silence
would make both halves of its own Critical alert.

One sign usually has an innocent explanation. Two different ones on the same
ship are much harder to explain away, but this is still a question and not
proof. It is meant to be rare: if it shows up often, the rule is too loose.
"""
WITHIN = 24 * 3600
WORDS = {"silence": "went silent", "meeting": "met another ship at sea",
         "jump": "reported an impossible position", "identity": "changed its name or flag",
         "pipeline": "slowed sharply near a pipeline"}


def on_its_own(flag):
    """The alert's level, without any rise that came from another alert."""
    return flag.get("alone", flag["priority"])


def find_critical(flags, names):
    """names: {ship ID: (name, kind)}. Returns one Critical alert per ship."""
    by_ship = {}
    for flag in flags:
        explained = (flag.get("verdict") or {}).get("verdict") == "explained"
        if explained or flag.get("busy") or on_its_own(flag) == "Low" or (flag["type"] == "jump" and len(flag["ids"]) > 1):
            continue
        for ship_id in flag["ids"]:
            by_ship.setdefault(ship_id, []).append(flag)
    found = []
    for ship_id, own in by_ship.items():
        own.sort(key=lambda f: f["time"])
        latest = own[-1]
        close = [f for f in own if latest["time"] - f["time"] <= WITHIN]
        kinds = list(dict.fromkeys(f["type"] for f in close))
        if len(kinds) < 2 or not any(on_its_own(f) == "High" for f in close) or ship_id not in names:
            continue
        name, kind = names[ship_id]
        found.append({
            "type": "combined", "key": f"c{ship_id}-{close[0]['time']}", "ids": [ship_id],
            "lat": latest["lat"], "lon": latest["lon"], "time": latest["time"],
            "priority": "Critical", "title": f"{name} ({kind})",
            "label": f"Critical: {name}, {' and '.join(WORDS[k] for k in kinds)}",
            "status": "Ring: where the latest of these happened.",
            "evidence": [f"{WORDS[f['type']].capitalize()} ({on_its_own(f)} on its own). {line}"
                         for f in close for line in f["evidence"][:2]],
            "innocent": list(dict.fromkeys(line for f in close for line in f["innocent"]))
                        + ["These could still be separate, ordinary events that happened close together."]})
    return found
