<img src="logo.svg" width="72" alt="">

# Skopos

**Skopos watches ships in the Baltic and the Aegean and asks which ones deserve a closer look.** It tracks them live, checks them against sanctions lists, and flags the ones that go silent, meet at sea, slow down over a pipeline or report impossible positions.

*Skopos* (σκοπός) is Greek for a lookout, and for a purpose.

![The globe view, with ships in the Baltic and the Aegean](images/globe.jpg)

## Why I built it

I study History and Philosophy of Science, and Psychology with Neuroscience. An intelligence tool raises a question from both: **how do you get from weak evidence to a justified belief, without seeing patterns that aren't there?**

So Skopos never just says "suspicious". Every alert lists the evidence, the innocent explanations, and a priority set by rules anyone can read. If it can't show that receivers covered an area, a ship that vanished there stays at low priority, because being out of range is the simplest explanation.

## Case study: the tug that sailed at 67 knots

On 24 December 2026 at 13:42 (Athens time), a Russian tug called ASTERIY, near Vysotsk, appeared to jump 27 km in under four minutes. It then seemed to race around at 67 knots, which no tug can do.

![ASTERIY's reported path, which forms a circle](images/asteriy.jpg)

- **What the data showed:** 28 of its positions sat on a near-perfect circle, 5.4 km from one centre, give or take 80 metres. A second tug nearby, RATNIK, also jumped.
- **What I concluded:** the tug was probably a victim, not a cheat. Circles like this are a known sign of GPS spoofing. A [2025 investigation](https://christian.panton.org/posts/going-in-circles/) had already described a spoofer drawing circles centred about 7 km from this one, and argued that it was run from the Russian side of the border.
- **What Skopos does with it:** it flags the event, recognises the circle, and *lowers* the priority.

### Five ships on dry land

That evening, four ships lying off the Russian oil port of Primorsk stopped reporting their positions at about 18:00. When they came back between 19:19 and 19:27, all four appeared at the same spot, about 370 km away and far inland. A fifth ship, near St Petersburg, had appeared there earlier in the afternoon.

![Paths of the five ships, all leading to one point inland](images/false-spot.jpg)

One of them, OPHELIA, is on the EU and Canadian sanctions lists. On its own, "sanctioned tanker fakes its position" would have been an easy story. Five ships sharing one false spot tells a different one: they were being fed the same false signal. [Similar cases near Ust-Luga](https://estonianworld.com/security/ships-anchored-off-russias-ust-luga-port-appear-hundreds-of-kilometres-inland-on-tracking-maps/) have been reported in the press.

Skopos first raised a separate alert for each ship. It now groups them into one, about the interference and not the ships.

By the next morning, 14 ships had appeared at that spot. It had also misled my own rules. The sanctioned tanker ODIN went silent near St Petersburg and "came back 286 km away", which earned it a high priority. It had come back at the false spot. Skopos now recognises known false spots, and no longer uses them as evidence against a ship.

### And a false alarm

Skopos's first version gave a cargo ship near Ust-Luga a high priority: it had gone silent while "moving at 7.1 knots". Its positions showed that it had moved about 50 metres in 50 minutes. The speed was a bad reading. Skopos now checks that a ship really moved before it flags anything.

## Case study: 533 alerts, and why most were wrong

After its first night, Skopos had 533 alerts: 7 high, 26 medium and 500 low. A list that long is useless, and the high ones didn't hold up. Four of the five silent tankers at the top had vanished where many other ships had vanished too.

I was counting the wrong thing. "Other ships were heard nearby" shows that receivers work there *sometimes*. The better question is a base rate: **of all the ships that sailed through here, how many also went silent?** For one of those tankers it was 19 of 51.

| Same night of data | First rules | Current rules |
|---|---|---|
| High | 7 | 0 |
| Medium | 26 | 18 |
| Low | 500 | 54 |
| Set aside, with the reason | 0 | 461 |

Nothing is deleted. Silences that say more about the receivers than the ship are set aside with a reason, and can still be opened and judged. Sanctioned ships are never set aside.

This has a cost: a ship that goes dark on purpose where reception is poor now ranks lower. And a shorter list isn't a more accurate one. None of these alerts has been confirmed as a real case, which is why Skopos also asks me to judge alerts picked at random and keeps score.

### Ideas I tested and dropped

- **Flag any ship under 4 knots within a nautical mile of a pipeline.** It picked out 25 ships in one night, mostly at anchor. Looking for a cruising ship that slows sharply *and keeps moving* picked out 5.
- **Widen meetings from 300 m to 500 m.** It added 26 pairs in a day, nearly all of them neighbours in an anchorage.
- **Ignore jumps that run exactly north-south or east-west, as data errors.** It removed 11 jumps, and only 2 were errors.

## What it does

![The Baltic, with pipelines shown in purple](images/map.jpg)

![The Aegean and Istanbul, with a cluster of sanctioned ships south of the city](images/aegean.jpg)

| Alert | Raised when | Main innocent explanation |
|---|---|---|
| Went silent | A moving ship isn't heard for an hour while the app is listening | It sailed out of range |
| Side by side at sea | Two ships stay within 300 m for two hours, and both drift | Refuelling, or a legal cargo transfer |
| Impossible position | A ship jumps 5 km or more at over 60 knots | GPS interference |
| Slowed near a pipeline | A cruising tanker or cargo ship slows by 40% or more within a nautical mile of a pipeline, and keeps moving for 20 minutes | Traffic, weather or an arrival time |
| New name or flag | A ship changes how it identifies itself | It was sold |
| Critical | One ship sets off two different kinds of alert within a day | Two ordinary events, close together |

It also has a profile and a printable case file for each vessel, a daily briefing, a 24-hour replay, and a watchlist with notes. The map can show where Skopos can and can't hear, where GPS is being disturbed, and Baltic pipelines.

![A vessel profile](images/vessel.jpg)

Ships are matched to sanctions lists by IMO number, which stays with a ship for life. That matters: the tanker TIRAL, shown here, is listed as LUCKY FAIRY.

## Run it

You need [Python 3.10 or newer](https://www.python.org/downloads/) and an internet connection. There is nothing else to install, and no account or key.

- **Windows:** double-click `start.bat`.
- **Mac or Linux:** run `python3 app.py`.

The map opens at http://localhost:8000. Alerts need one to two hours of data, so leave it running.

To check the rules, run `python tests.py`.

## How it works

`feeds.py` collects positions for each region. `app.py` saves them in a SQLite database and serves the map. Each rule lives in its own file, with the full rule in plain English at the top:

| File | What it does |
|---|---|
| `detect.py` | Silences |
| `meet.py` | Meetings at sea |
| `spoof.py` | Impossible positions and circles |
| `identity.py` | New names and flags |
| `pipelines.py` | Slowing down near pipelines |
| `combine.py` | Several signs on one ship |
| `coverage.py` | Where we can hear, learned from the ships themselves |
| `sanctions.py` | Sanctions lists |
| `verdicts.py` | Keeps score of how often each rule turns out to be right |
| `vessel.py`, `casefile.py`, `briefing.py` | Vessel profiles, case files and the daily briefing |
| `page.html` | The globe and the interface |

Two details I care about:

- **It records when it was listening, separately for each region.** Otherwise, closing the app overnight, or one feed failing, would look like every ship going dark at once.
- **It uses drift to tell a meeting from a port.** Over the first eight hours, docked pairs scored up to 31 m on the drift measure, and the two open-water pairs 123 m and 372 m. The cut-off is 40 m.

One early check on the rules: in those eight hours, 13 ships that Skopos had flagged as silent came back. Eleven had kept the speed they left with, so they had probably just sailed through a gap in coverage. Skopos now says so, and ranks them low.

## What it can't tell you

- An alert is a question, not proof. Being on a sanctions list doesn't make every voyage illegal.
- Baltic coverage comes from Finnish shore stations and thins out at the edges.
- Aegean coverage comes from volunteers. It is good around Piraeus and Istanbul, thin in open water, and missing south of Crete and in the Laconian Gulf, a known spot for oil transfers.
- Pipelines cover the Baltic only, and some routes, Nord Stream among them, are only schematic. Undersea cables aren't checked, because I haven't found an open map of them for these waters.
- Ships type in their own name, number, size and destination, and can get them wrong or lie.
- The thresholds come from a small amount of data. I expect to change them.

## Similar projects

I'm not the first to do this, and these are worth a look: [shadowfleet.watch](https://shadowfleet.watch/), [NordicWarden](https://nordicwarden.no/), [Fyrvakt](https://www.fyrvakt.se/en/shadow-fleet) and [Shadow Fleet Tracker Light](https://github.com/FormerLab/shadow-fleet-tracker-light). They cover more, and some have better reception. Skopos concentrates on the reasoning: evidence and innocent explanations side by side, for every alert.

## Credits

- Baltic ship positions: [Fintraffic / Digitraffic](https://www.digitraffic.fi/en/marine-traffic/), CC BY 4.0.
- Aegean ship positions: [Open Waters AIS](https://openwaters.io/ais/) and [AISHub](https://www.aishub.net) contributors. Contains information from the Open Waters AIS volunteer database, under ODbL 1.0. AISHub doesn't allow its positions to be passed on, so this repository contains none, and you shouldn't publish your `history.db`.
- Sanctions: [OpenSanctions](https://www.opensanctions.org/datasets/maritime/), CC BY-NC 4.0, so non-commercial use only.
- Pipelines: [EMODnet Human Activities](https://emodnet.ec.europa.eu/en/human-activities), Cogea Srl, CC BY 4.0. Simplified, and small local pipes left out.
- Map: [OpenFreeMap](https://openfreemap.org/), © OpenMapTiles, data from OpenStreetMap, drawn with [MapLibre](https://maplibre.org/).

I built this with Claude, Anthropic's AI model, which wrote the code. The question, the direction and the choices about what to build are mine.
