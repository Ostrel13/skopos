<img src="logo.svg" width="72" alt="">

# Skopos

**Skopos watches ships in the Baltic Sea and asks which ones deserve a closer look.** It tracks about 650 ships live, checks them against sanctions lists, and flags the ones that go silent, meet at sea or report impossible positions.

*Skopos* (σκοπός) is Greek for a lookout, and for a purpose.

![The globe view, with ships in the Baltic and two alerts](images/globe.jpg)

## Why I built it

I study History and Philosophy of Science, and Psychology with Neuroscience. An intelligence tool raises a question from both: **how do you get from weak evidence to a justified belief, without seeing patterns that aren't there?**

So Skopos never just says "suspicious". Every alert lists the evidence, the innocent explanations, and a priority set by rules anyone can read. If it can't show that receivers covered an area, a ship that vanished there stays at low priority, because being out of range is the simplest explanation.

## Case study: the tug that sailed at 67 knots

On 24 December 2026 at 13:42 (Athens time), a Russian tug called ASTERIY, near Vysotsk, appeared to jump 27 km in under four minutes. It then seemed to race around at 67 knots, which no tug can do.

![ASTERIY's reported path, which forms a circle](images/asteriy.jpg)

- **What the data showed:** 28 of its positions sat on a near-perfect circle, 5.4 km from one centre, give or take 80 metres. A second tug nearby, RATNIK, also jumped.
- **What I concluded:** the tug was probably a victim, not a cheat. Circles like this are a known sign of GPS spoofing. A [2025 investigation](https://christian.panton.org/posts/going-in-circles/) had already described a spoofer drawing circles centred about 7 km from this one, and argued that it was run from the Russian side of the border.
- **What Skopos does with it:** it flags the event, recognises the circle, and *lowers* the priority.

### And a false alarm

Skopos's first version gave a cargo ship near Ust-Luga a high priority: it had gone silent while "moving at 7.1 knots". Its positions showed that it had moved about 50 metres in 50 minutes. The speed was a bad reading. Skopos now checks that a ship really moved before it flags anything.

## What it does

![The live map](images/map.jpg)

| Alert | Raised when | Main innocent explanation |
|---|---|---|
| Went silent | A moving ship isn't heard for an hour while the app is listening | It sailed out of range |
| Side by side at sea | Two ships stay within 300 m for two hours, and both drift | Refuelling, or a legal cargo transfer |
| Impossible position | A ship jumps 5 km or more at over 60 knots | GPS interference |
| New name or flag | A ship changes how it identifies itself | It was sold |

It also has a profile for each vessel, a daily briefing, a 24-hour replay, a watchlist with notes, and breakdowns by flag, destination and type.

![A vessel profile](images/vessel.jpg)

Ships are matched to sanctions lists by IMO number, which stays with a ship for life. That matters: the tanker TIRAL, shown here, is listed as LUCKY FAIRY.

## Run it

You need [Python 3.10 or newer](https://www.python.org/downloads/) and an internet connection. There is nothing else to install, and no account or key.

- **Windows:** double-click `start.bat`.
- **Mac or Linux:** run `python3 app.py`.

The map opens at http://localhost:8000. Alerts need one to two hours of data, so leave it running.

To check the rules, run `python tests.py`.

## How it works

`app.py` collects positions every 20 seconds, saves them in a SQLite database and serves the map. Each rule lives in its own file, with the full rule in plain English at the top:

| File | What it does |
|---|---|
| `detect.py` | Silences |
| `meet.py` | Meetings at sea |
| `spoof.py` | Impossible positions and circles |
| `identity.py` | New names and flags |
| `sanctions.py` | Sanctions lists |
| `vessel.py`, `briefing.py` | Vessel profiles and the daily briefing |
| `page.html` | The globe and the interface |

Two details I care about:

- **It records when it was listening.** Otherwise, closing the app overnight would look like every ship going dark at once.
- **It uses drift to tell a meeting from a port.** In the first 90 minutes of data, docked pairs scored 16 m or less on the drift measure, and the two open-water pairs 92 m or more. The cut-off is 40 m.

## What it can't tell you

- An alert is a question, not proof. Being on a sanctions list doesn't make every voyage illegal.
- Coverage comes from Finnish shore stations and thins out at the edges.
- Ships type in their own name, number, size and destination, and can get them wrong or lie.
- The thresholds come from a small amount of data. I expect to change them.

## Credits

- Ship positions: [Fintraffic / Digitraffic](https://www.digitraffic.fi/en/marine-traffic/), CC BY 4.0.
- Sanctions: [OpenSanctions](https://www.opensanctions.org/datasets/maritime/), CC BY-NC 4.0, so non-commercial use only.
- Map: [OpenFreeMap](https://openfreemap.org/), © OpenMapTiles, data from OpenStreetMap, drawn with [MapLibre](https://maplibre.org/).

I built this with Claude, Anthropic's AI model, which wrote the code. The question, the direction and the choices about what to build are mine.
