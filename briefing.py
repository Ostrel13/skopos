"""Write the daily briefing: what an analyst should look at from the last 24 hours.

Every sentence is built from saved data by fixed rules. No AI writes any of it,
so each claim can be traced back to the database.
"""
import time
from collections import Counter
from html import escape
from pathlib import Path

import detect

FOLDER = Path(__file__).with_name("briefings")
HOUR = 7                  # write the morning briefing at the first chance after this hour
DAY = 24 * 3600
SHOW_LOW = 8              # low priority events listed in full for each type
REGIONS = {"baltic": "Baltic", "aegean": "Aegean and Istanbul"}
SECTIONS = [("jump", "Impossible positions"), ("meeting", "Met at sea"),
            ("silence", "Went silent"), ("pipeline", "Slowed near a pipeline"), ("identity", "New names and flags")]

STYLE = """
body { font: 16px/1.55 system-ui, sans-serif; color: #10202e; max-width: 760px; margin: 40px auto; padding: 0 20px; }
h1 { font-size: 28px; line-height: 1.2; margin: 0; } h2 { font-size: 20px; margin: 36px 0 8px; }
.when { color: #56636e; margin: 4px 0 24px; } .lead { font-size: 18px; }
table { border-collapse: collapse; width: 100%; font-size: 14px; } .wide { overflow-x: auto; }
th, td { text-align: left; padding: 7px 12px 7px 0; border-bottom: 1px solid #d9dfe4; vertical-align: top; }
article { border-top: 1px solid #d9dfe4; padding: 12px 0; } article h3 { font-size: 16px; margin: 0; }
article ul { margin: 4px 0 8px; padding-left: 20px; } article p { margin: 8px 0 0; font-weight: 600; }
.limits { font-size: 14px; color: #56636e; } a { color: #0b5cad; }
"""


def plural(count, word):
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def clock(when):
    return time.strftime("%d %b, %H:%M", time.localtime(when))


def build(db, now, listings, flags):
    """Return the briefing as a web page."""
    since = now - DAY
    flags = [f for f in flags if f["time"] >= since]
    listened = {region: x.totals[-1] for region, x in detect.listen_everywhere(db, since).items()}
    heard = db.execute("SELECT COUNT(*) FROM ships WHERE last_heard >= ?", (since,)).fetchone()[0]
    ships = [row for row in db.execute(
        "SELECT ship_id, name, kind, destination, last_heard, imo, region FROM ships"
        " WHERE last_heard >= ? ORDER BY name", (since,)) if row[5] in listings]
    listed = [row for row in ships if listings[row[5]]["by"]]
    ukraine = [row for row in ships if not listings[row[5]]["by"]]
    first_check = db.execute("SELECT MIN(time) FROM listening").fetchone()[0] or now
    top = [f for f in flags if f["priority"] != "Low"
           and (f.get("verdict") or {}).get("verdict") != "explained"]

    out = [f"<h1>Skopos: shipping briefing</h1><p class='when'>24 hours to {clock(now)}, local time</p>"]
    lead = (f"We heard {plural(heard, 'ship')}, including"
            f" {plural(len(listed), 'ship')} on government sanctions lists. ")
    lead += (f"{plural(len(top), 'event')} deserve{'s' if len(top) == 1 else ''} a closer look."
             if top else "Nothing rose above low priority.")
    out.append(f"<p class='lead'>{lead}</p>")

    if top:
        out.append("<h2>Look at these first</h2>" + "".join(article(f) for f in top))
    out.append("<h2>Sanctioned ships</h2>")
    if listed:
        out.append("<div class='wide'><table><tr><th>Ship</th><th>Region</th><th>Type</th><th>Sanctioned by</th>"
                   "<th>Stated destination</th><th>Last heard</th></tr>")
        for ship_id, name, kind, destination, last, imo, region in listed:
            first = db.execute("SELECT MIN(heard) FROM positions WHERE ship_id = ?",
                               (ship_id,)).fetchone()[0]
            # "New" only means something once we have more than a day of history
            new = " (new today)" if first_check < since - 3600 and first and first >= since else ""
            old = [n for n in listings[imo]["names"] if n != name.upper()]
            also = f"<br>also listed as {escape(', '.join(old))}" if old else ""
            out.append(f"<tr><td><a href='{escape(listings[imo]['url'], quote=True)}'>{escape(name)}</a>"
                       f"{new}{also}</td><td>{REGIONS[region]}</td><td>{kind}</td><td>{', '.join(listings[imo]['by'])}</td>"
                       f"<td>{escape(destination)}</td><td>{clock(last)}</td></tr>")
        out.append("</table></div>")
    else:
        out.append("<p>None heard.</p>" if listings else "<p>The sanctions list was not available.</p>")
    if ukraine:
        out.append(f"<p>Named by Ukraine only: {escape(', '.join(row[1] for row in ukraine))}.</p>")

    for kind, title in SECTIONS:
        low = [f for f in flags if f["type"] == kind and f["priority"] == "Low"]
        rest = [f for f in low if not f.get("aside")]
        aside = [f["aside"] for f in low if f.get("aside")]
        total = sum(f["type"] == kind for f in flags)
        if rest:
            out.append(f"<h2>{title}: low priority</h2><ul>"
                       + "".join(one_line(f) for f in rest[:SHOW_LOW]) + "</ul>")
            if len(rest) > SHOW_LOW:
                out.append(f"<p>And {len(rest) - SHOW_LOW} more like these. Skopos lists them all.</p>")
        elif not total:
            out.append(f"<h2>{title}</h2><p>None.</p>")
        if aside:
            if not rest:
                out.append(f"<h2>{title}: low priority</h2>")
            reasons = "; ".join(f"{reason.lower()}, {count}" for reason, count in Counter(aside).most_common())
            out.append(f"<p>Set aside, because they say more about our reception than about the ship:"
                       f" {len(aside)} ({escape(reasons)}).</p>")

    out.append("<h2>What this briefing can't tell you</h2><ul class='limits'>"
               f"<li>In the last 24 hours we listened to the Baltic for {detect.hours(listened['baltic'])}"
               f" and the Aegean for {detect.hours(listened['aegean'])}. Anything else is missing.</li>"
               "<li>Baltic coverage comes from Finnish shore stations and thins out at the edges."
               " Aegean coverage is good around Piraeus and Istanbul, but has large gaps.</li>"
               "<li>A flag is a question to look into, not proof. Being on a sanctions list does"
               " not make every voyage illegal.</li>"
               "<li>Ships type in their own name, IMO number and destination.</li>"
               "<li>Sources: Fintraffic / digitraffic.fi (CC BY 4.0), Open Waters AIS and"
               " AISHub contributors, OpenSanctions (CC BY-NC 4.0), and for pipelines"
               " EMODnet Human Activities, Cogea Srl (CC BY 4.0).</li></ul>")
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>Skopos briefing, {clock(now)}</title><style>{STYLE}</style></head><body>"
            + "".join(out) + "</body></html>")


def one_line(f):
    """Low priority flags get one line, with the likeliest innocent explanation."""
    label = f["label"].removeprefix("Low: ")
    return f"<li><strong>{escape(label)}</strong> ({clock(f['time'])}). {escape(f['innocent'][0])}</li>"


def article(f):
    lists = "".join(f"<p>{title}</p><ul>{''.join(f'<li>{escape(x)}</li>' for x in items)}</ul>"
                    for title, items in (("Evidence", f["evidence"]),
                                         ("Innocent explanations", f["innocent"])))
    return (f"<article><h3>{escape(f['label'])}</h3>{clock(f['time'])}, near"
            f" {f['lat']:.2f}, {f['lon']:.2f}{lists}</article>")


def due(now):
    """Return today's file if it is time to write it and it isn't written yet."""
    local = time.localtime(now)
    path = FOLDER / time.strftime("%Y-%m-%d.html", local)
    return path if local.tm_hour >= HOUR and not path.exists() else None


def write(path, page):
    FOLDER.mkdir(exist_ok=True)
    path.write_text(page, encoding="utf-8")
