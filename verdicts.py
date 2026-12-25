"""Keep track of how often each rule turns out to be right.

You judge an alert once you have looked into it:

  explained   there was an ordinary reason
  open        you looked, and still can't tell
  odd         you looked, and no ordinary reason fits

People tend to judge only the alerts that look exciting, which makes the rules
seem better or worse than they are. So Skopos can also pick an alert at random
for you to judge, and it counts those separately. That second number is the fair
one.
"""
CHOICES = ("explained", "open", "odd")

SCHEMA = """
CREATE TABLE IF NOT EXISTS verdicts (
    key TEXT PRIMARY KEY, type TEXT, name TEXT, priority TEXT, verdict TEXT,
    reason TEXT, random INTEGER, time REAL);
"""


def attach(db, flags):
    """Add your verdict to each alert that has one."""
    saved = {key: {"verdict": verdict, "reason": reason} for key, verdict, reason in db.execute(
        "SELECT key, verdict, reason FROM verdicts")}
    for flag in flags:
        flag["verdict"] = saved.get(flag["key"])


def save(db, key, kind, name, priority, verdict, reason, random, now):
    if verdict not in CHOICES + ("",):
        raise ValueError("unknown verdict")
    with db:
        if not verdict:
            db.execute("DELETE FROM verdicts WHERE key = ?", (key,))
            return
        # An alert's priority and "random" mark stay as they were when first judged
        db.execute("INSERT INTO verdicts VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (key) DO UPDATE SET"
                   " verdict = excluded.verdict, reason = excluded.reason, time = excluded.time",
                   (key[:80], kind[:20], name[:80], priority[:10], verdict, reason[:1000],
                    int(bool(random)), now))


def record(db):
    """Count verdicts for each kind of alert, overall and for random picks alone."""
    result = {}
    for kind, verdict, random, count in db.execute(
            "SELECT type, verdict, random, COUNT(*) FROM verdicts GROUP BY type, verdict, random"):
        entry = result.setdefault(kind, {"all": dict.fromkeys(CHOICES, 0),
                                         "random": dict.fromkeys(CHOICES, 0)})
        entry["all"][verdict] += count
        if random:
            entry["random"][verdict] += count
    return result
