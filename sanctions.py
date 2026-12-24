"""Step 5: check ships against public sanctions lists.

Ships are matched by IMO number, which stays with a ship for life, not by name,
because sanctioned ships are often renamed.

Data: OpenSanctions maritime collection (opensanctions.org), CC BY-NC 4.0, so
non-commercial use only. Downloaded once a day and kept in sanctions.csv.

Limits to keep in mind:
  - Being listed does not make every voyage illegal. That depends on whose law applies.
  - Ukraine's list is kept separate: it names ships but is not one of the
    government sanctions lists counted here.
  - A ship types in its own IMO number, so it can broadcast a false one.
"""
import csv
import os
import time
import urllib.request
from pathlib import Path

URL = os.environ.get("SANCTIONS_URL",
                     "https://data.opensanctions.org/datasets/latest/maritime/maritime.csv")
FILE = Path(os.environ.get("SANCTIONS_FILE", str(Path(__file__).with_name("sanctions.csv"))))
MAX_AGE = 24 * 3600
RETRY = 3600

GOVERNMENTS = {
    "eu_journal_sanctions": "EU", "eu_sanctions_map": "EU", "eu_fsf": "EU",
    "gb_fcdo_sanctions": "UK", "us_ofac_sdn": "US", "ca_dfatd_sema_sanctions": "Canada",
    "ch_seco_sanctions": "Switzerland", "un_1718_vessels": "UN",
}
UKRAINE = "ua_war_sanctions"

_tried_at = 0


def refresh():
    """Download the list if ours is missing or old. Returns a problem, or None."""
    global _tried_at
    if FILE.exists() and time.time() - FILE.stat().st_mtime < MAX_AGE:
        return None
    if time.time() - _tried_at < RETRY:
        return None
    _tried_at = time.time()
    try:
        request = urllib.request.Request(URL, headers={"User-Agent": "Skopos/1.0"})
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
        if not body.startswith(b'"type"') and not body.startswith(b"type"):
            raise ValueError("unexpected file format")
        temporary = FILE.with_suffix(".new")
        temporary.write_bytes(body)
        temporary.replace(FILE)
        return None
    except Exception as error:
        return f"Could not download the sanctions list: {error}"


def load():
    """Return {IMO number: listing}, merging the entries from each source."""
    if not FILE.exists():
        return {}
    listings = {}
    with open(FILE, encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            imo = row["imo"].removeprefix("IMO")
            sources = set(row["datasets"].split(";"))
            by = {GOVERNMENTS[s] for s in sources if s in GOVERNMENTS}
            if "sanction" not in row["risk"].split(";"):
                by = set()
            if row["type"] != "VESSEL" or not imo.isdigit() or not (by or UKRAINE in sources):
                continue
            listing = listings.setdefault(int(imo), {"by": set(), "names": set(), "url": ""})
            listing["by"] |= by
            listing["names"].add(row["caption"].strip().upper())
            if by or not listing["url"]:
                listing["url"] = row["url"]
    return {imo: {"by": sorted(x["by"]), "names": sorted(x["names"]), "url": x["url"]}
            for imo, x in listings.items()}


def describe(listing, name):
    """One plain sentence about a listing."""
    text = (f"Sanctioned by: {', '.join(listing['by'])}." if listing["by"]
            else "Named by Ukraine, but not on the government sanctions lists we check.")
    others = [n for n in listing["names"] if n != name.strip().upper()]
    return text + (f" Also listed as {', '.join(others)}." if others else "")
