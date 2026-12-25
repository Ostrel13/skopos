"""Build a printable case file about one ship.

Like the briefing, every line comes from saved data by fixed rules. The map
picture is added by the browser, which has it on screen.
"""
from html import escape

import identity
import sanctions
import vessel
from briefing import STYLE, clock

EXTRA = """
#map { width: 100%; border: 1px solid #d9dfe4; display: block; } figure { margin: 24px 0 0; } figcaption { font-size: 13px; color: #56636e; }
.facts td:first-child { color: #56636e; width: 190px; } .print { float: right; font: inherit; padding: 6px 16px; cursor: pointer; }
article, tr, figure { break-inside: avoid; } @media print { .print { display: none; } body { margin: 0 auto; } }
"""
VERDICTS = {"explained": "Explained", "open": "Still open", "odd": "Really odd"}


def build(db, now, ship_id, ship, listings, flags):
    """ship: the live record if we have one, otherwise None."""
    row = db.execute("SELECT name, kind, destination, last_heard, imo FROM ships WHERE ship_id = ?",
                     (ship_id,)).fetchone()
    if not row:
        return None
    name, kind, destination, last_heard, imo = row
    listing = listings.get(imo)
    profile = vessel.profile(db, ship_id, now)
    own = [f for f in flags if ship_id in f["ids"]]
    facts = [("Type", ship["type"] if ship else kind), ("Flag, from its radio ID", identity.flag(ship_id)),
             ("IMO number", imo or "Not given"), ("Radio ID (MMSI)", ship_id),
             ("Call sign", ship["call_sign"] if ship else ""),
             ("Size", f"{ship['length']} m long, {ship['beam']} m wide" if ship and ship["length"] else ""),
             ("Stated destination", destination), ("Last heard", clock(last_heard)),
             ("Sailed in the last 24 hours", f"{profile['sailed']} km recorded")]

    out = [f"<button class='print' onclick='print()'>Print or save as PDF</button>"
           f"<h1>{escape(name)}</h1><p class='when'>Skopos case file, {clock(now)}, local time</p>"]
    judged = [f for f in own if f.get("verdict")]
    out.append(f"<p class='lead'>{summary(own, judged, listing, bool(listings))}</p>")
    out.append("<figure><img id='map' alt='Map of the ship and its recorded path'><figcaption>Path over the last 24"
               " hours, dashed where there was no signal. Ships: Fintraffic / digitraffic.fi, Open Waters AIS and"
               " AISHub contributors. Map: OpenFreeMap, © OpenMapTiles, data from OpenStreetMap.</figcaption></figure>")
    out.append("<h2>The ship</h2><table class='facts'>" + "".join(
        f"<tr><td>{label}</td><td>{escape(str(value))}</td></tr>" for label, value in facts if value) + "</table>")
    out.append("<h2>Sanctions</h2>" + (
        f"<p>{escape(sanctions.describe(listing, name))}"
        f" <a href='{escape(listing['url'], quote=True)}'>See the listing</a>.</p>" if listing
        else "<p>Not on the lists we check.</p>" if listings
        else "<p>Not checked: the sanctions list was not available.</p>"))
    out.append("<h2>Alerts in the last 48 hours</h2>" + ("".join(alert(f) for f in own) or "<p>None.</p>"))
    if profile["note"]:
        out.append(f"<h2>Analyst's note</h2><p>{escape(profile['note'])}</p>")
    if profile["links"]:
        out.append("<h2>Ships it was side by side with</h2><ul>" + "".join(
            f"<li><strong>{escape(link['name'])}</strong>: {escape(link['text'])}</li>"
            for link in profile["links"]) + "</ul>")
    events = [(t["time"], t["text"]) for t in profile["timeline"]]
    events += [(f["time"], f"Alert: {f['label'].split(': ', 1)[1]}") for f in own]
    out.append("<h2>Timeline</h2><table>" + "".join(
        f"<tr><td style='white-space:nowrap'>{clock(t)}</td><td>{escape(text)}</td></tr>"
        for t, text in sorted(events)) + "</table>")
    out.append("<h2>Limits</h2><ul class='limits'><li>An alert is a question, not proof. Being on a sanctions list"
               " doesn't make every voyage illegal.</li><li>Ships type in their own name, number, size and"
               " destination.</li><li>Coverage has gaps, and Skopos only records while it is running.</li>"
               "<li>Sanctions data: OpenSanctions, CC BY-NC 4.0.</li></ul>")
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>{escape(name)}, Skopos case file</title><style>{STYLE}{EXTRA}</style></head><body>"
            + "".join(out) +
            "<script>let saved = null; try { saved = localStorage.getItem('case-map'); } catch {}"
            " const map = document.getElementById('map');"
            " if (saved) map.src = saved; else map.parentElement.remove();</script></body></html>")


def summary(own, judged, listing, checked):
    parts = ["On a government sanctions list." if listing and listing["by"]
             else "Not on a government sanctions list." if checked else "Sanctions not checked."]
    count = len(own)
    parts.append("No alerts in the last 48 hours." if not count
                 else f"{count} alert{'' if count == 1 else 's'} in the last 48 hours,"
                      f" the highest {own[0]['priority'].lower()} priority.")
    if judged:
        parts.append(f"The analyst has judged {len(judged)} of {count}.")
    return " ".join(parts)


def alert(f):
    verdict = f.get("verdict")
    judged = (f"<p>Analyst's verdict: {VERDICTS[verdict['verdict']]}</p>"
              + (f"<div>{escape(verdict['reason'])}</div>" if verdict["reason"] else "")) if verdict else ""
    lists = "".join(f"<p>{title}</p><ul>{''.join(f'<li>{escape(x)}</li>' for x in items)}</ul>"
                    for title, items in (("What we know", f["evidence"]), ("Innocent explanations", f["innocent"])))
    return (f"<article><h3>{escape(f['label'])}</h3>{clock(f['time'])}, near {f['lat']:.3f}, {f['lon']:.3f}"
            f"{lists}{judged}</article>")
