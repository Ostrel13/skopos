"""Checks that the rules do what they say, using made-up ships.

Run with: python tests.py
"""
import math
import os
import tempfile
import time
import unittest

FOLDER = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DB_FILE"] = os.path.join(FOLDER.name, "start.db")

import app
import combine
import detect
import identity
import meet
import pipelines
import spoof
import vessel

HOUR = 3600
LISTINGS = {77: {"by": ["EU"], "names": ["OLD NAME"], "url": ""}}


class RuleTest(unittest.TestCase):
    count = 0

    def setUp(self):
        RuleTest.count += 1
        app.DB_FILE = os.path.join(FOLDER.name, f"{RuleTest.count}.db")
        self.db = app.open_db()
        self.now = time.time()

    def tearDown(self):
        self.db.close()

    def listen(self, start, end=0):
        """Record that the app was listening from start to end hours ago."""
        t = self.now - start * HOUR
        while t <= self.now - end * HOUR:
            self.db.execute("INSERT OR IGNORE INTO listening VALUES (?,?)", ("baltic", t))
            t += 20

    def ship(self, ship_id, kind, points, imo=0):
        """points: (hours ago, lat, lon, speed)"""
        rows = [(ship_id, self.now - h * HOUR, lat, lon, speed, 90) for h, lat, lon, speed in points]
        self.db.executemany("INSERT INTO positions VALUES (?,?,?,?,?,?)", rows)
        self.db.execute("INSERT INTO ships VALUES (?,?,?,?,?,?,?)",
                        (ship_id, f"SHIP {ship_id}", kind, "", max(r[1] for r in rows), imo, "baltic"))
        self.db.commit()

    def sailing(self, start, end, lat, lon):
        steps = int((start - end) * 60)
        return [(start - i / 60, lat, lon + i / 60 * .4, 12) for i in range(steps + 1)]

    def crowd(self, lat=59.9, lon=25):
        """Ships at anchor that show receivers are covering an area."""
        for k in range(6):
            self.ship(100 + k, "Cargo", [(3 - i / 12, lat, lon + k * .1, 0.1) for i in range(36)])

    def silences(self):
        detect.detect(self.db, self.now)
        return self.report()

    def report(self, spots=()):
        return detect.report(self.db, self.now, LISTINGS, traffic=detect.count_traffic(self.db, self.now),
                             spots=spots)["flags"]


class SilenceTests(RuleTest):
    def test_moving_ship_that_vanishes_is_flagged(self):
        self.listen(4)
        self.crowd()
        self.ship(1, "Tanker", self.sailing(2, 1.5, 59.9, 24.9))
        self.assertEqual([f["priority"] for f in self.silences()], ["High"])

    def test_no_coverage_means_low(self):
        self.listen(4)
        self.ship(1, "Tanker", self.sailing(2, 1.5, 58.5, 20), imo=77)
        self.assertEqual([f["priority"] for f in self.silences()], ["Low"])

    def test_sanctions_raise_the_priority(self):
        self.listen(4)
        self.crowd()
        self.ship(1, "Cargo", self.sailing(2, 1.5, 59.9, 24.9), imo=77)
        self.assertEqual([f["priority"] for f in self.silences()], ["High"])

    def test_not_flagged_if_we_were_not_listening(self):
        self.listen(5, 2)
        self.listen(1.2)
        self.ship(1, "Tanker", self.sailing(3, 2, 59.9, 25))
        self.assertEqual(self.silences(), [])

    def test_not_flagged_on_a_bad_speed_reading(self):
        self.listen(4)
        self.ship(1, "Tanker", [(2.5, 59.9, 25, 0.1), (1.5, 59.9, 25.0005, 7.1)])
        self.assertEqual(self.silences(), [])


    def test_low_if_it_came_back_having_kept_its_speed(self):
        self.listen(5)
        self.crowd()
        track = self.sailing(3.5, 2.5, 59.9, 24.7)
        gone_km = 12 * 1.852 * 2          # two hours at 12 knots
        lon = track[-1][2] + gone_km / (111.2 * math.cos(math.radians(59.9)))
        self.ship(1, "Tanker", track)
        self.assertEqual([f["priority"] for f in self.silences()], ["High"])
        self.db.execute("INSERT INTO positions VALUES (1,?,59.9,?,12,90)", (self.now - HOUR / 2, lon))
        self.db.execute("UPDATE ships SET last_heard = ? WHERE ship_id = 1", (self.now - HOUR / 2,))
        self.assertEqual([f["priority"] for f in self.silences()], ["Low"])


    def lose_ships(self, lost, kept):
        """Traffic through one area, some of which vanishes there."""
        self.listen(6)
        self.crowd()
        for n in range(lost):
            self.ship(200 + n, "Cargo", self.sailing(3, 2.5, 59.9, 24.9 + n / 100))
        for n in range(kept):
            self.ship(300 + n, "Cargo", self.sailing(3, 0, 59.9, 24.9 + n / 1000))

    def tanker(self, lost, kept, imo=0):
        self.lose_ships(lost, kept)
        self.ship(1, "Tanker", self.sailing(2, 1.5, 59.9, 24.9), imo=imo)
        return next(f for f in self.silences() if f["ids"] == [1])

    def test_often_lost_there_is_set_aside(self):
        flag = self.tanker(lost=4, kept=6)
        self.assertEqual((flag["priority"], flag["aside"]), ("Low", "Ships are often lost there"))

    def test_sanctioned_tanker_where_ships_are_often_lost_is_not_high_and_not_set_aside(self):
        flag = self.tanker(lost=4, kept=6, imo=77)
        self.assertEqual((flag["priority"], flag["aside"]), ("Medium", None))

    def test_sanctioned_tanker_stays_high_where_ships_are_rarely_lost(self):
        self.assertEqual(self.tanker(lost=3, kept=40, imo=77)["priority"], "High")

    def test_out_of_range_is_set_aside_unless_watched(self):
        self.listen(4)
        self.ship(1, "Cargo", self.sailing(2, 1.5, 58.5, 20))
        self.assertEqual([f["aside"] for f in self.silences()], ["Probably out of range"])
        vessel.watch(self.db, 1, "SHIP 1", "", self.now)
        self.assertEqual([f["aside"] for f in self.report()], [None])

    def test_coming_back_at_a_false_spot_is_interference(self):
        self.listen(5)
        self.crowd()
        self.ship(1, "Tanker", self.sailing(2.5, 2, 59.9, 24.9))
        self.silences()
        self.db.execute("INSERT INTO positions VALUES (1,?,57.67,32.52,80,90)", (self.now - HOUR / 2,))
        self.db.execute("UPDATE ships SET last_heard = ? WHERE ship_id = 1", (self.now - HOUR / 2,))
        detect.detect(self.db, self.now)
        self.assertEqual([f["priority"] for f in self.report()], ["High"])
        flag, = self.report([(57.67, 32.52)])
        self.assertEqual(flag["priority"], "Medium")
        self.assertIn("only with a false position", flag["status"])
        self.assertFalse(any("further than" in line for line in flag["evidence"]))

    def test_silence_starting_at_a_false_spot_is_set_aside(self):
        self.listen(4)
        self.crowd()
        self.ship(1, "Tanker", self.sailing(2, 1.5, 59.9, 24.9), imo=77)
        self.silences()
        flag, = self.report([(59.9, 25.1)])
        self.assertEqual(flag["priority"], "Low")
        self.assertIsNone(flag["aside"])          # sanctioned ships are never set aside


class MeetingTests(RuleTest):
    def pair(self, swing, gap=.001, kinds=("Tanker", "Tanker")):
        self.listen(5)
        for n, kind in enumerate(kinds):
            self.ship(n + 1, kind, [(5 - i / 12, 59.9 + n * gap + swing * math.sin(i / 8),
                                     25 + swing * math.sin(i / 8), 0.2) for i in range(60)])
        meet.detect(self.db, self.now, LISTINGS)
        return meet.report(self.db, self.now, LISTINGS)

    def test_drifting_tankers_side_by_side(self):
        self.assertEqual([f["priority"] for f in self.pair(.0006)], ["High"])

    def test_a_busy_anchorage_lowers_it(self):
        for n in range(10):
            self.ship(50 + n, "Cargo", [(.3, 59.9 + n / 500, 25.02, 0)])
        flag, = [f for f in self.pair(.0006) if f["ids"] == [1, 2]]
        self.assertEqual(flag["priority"], "Medium")
        self.assertIn("Busy anchorage", flag["innocent"][0])

    def test_docked_ships_are_ignored(self):
        self.assertEqual(self.pair(.00004), [])

    def test_ships_further_apart_are_ignored(self):
        self.assertEqual(self.pair(.0006, gap=.01), [])


class SpoofTests(RuleTest):
    def test_circle_is_recognised(self):
        points = [(2, 60.5, 28.35, 11)]
        points += [(1.9 - i / 60, 60.47 + .049 * math.sin(i * 2.2), 27.95 + .099 * math.cos(i * 2.2), 67)
                   for i in range(20)]
        self.ship(1, "Tanker", points)
        spoof.detect(self.db, self.now)
        flag, = spoof.report(self.db, self.now, {})
        self.assertIn("circling", flag["label"])
        self.assertEqual(flag["priority"], "Low")   # the ship is probably the victim

    def test_ships_sent_to_the_same_false_spot_become_one_alert(self):
        for n in range(4):
            self.ship(n + 1, "Tanker", [(2, 60.34, 28.6 + n / 50, 0), (1, 57.67, 32.52, 80)])
        spoof.detect(self.db, self.now)
        flag, = spoof.report(self.db, self.now, {})
        self.assertEqual((flag["priority"], len(flag["ids"])), ("Medium", 4))

    def test_jumping_back_home_together_is_not_a_second_alert(self):
        for n in range(4):
            home = (60.34, 28.6 + n / 100)
            self.ship(n + 1, "Tanker", [(6, *home, 0), (5, 57.67, 32.52, 80), (2, *home, 0), (1, *home, 0)])
        spoof.detect(self.db, self.now)
        flag, = spoof.report(self.db, self.now, {})
        self.assertAlmostEqual(flag["to"][0], 57.67)

    def test_recovering_from_a_false_spot_is_not_a_second_alert(self):
        for n in range(3):
            self.ship(n + 1, "Tanker", [(9, 60.34, 28.6 + n / 50, 0), (8, 57.67, 32.52, 80)])
        # This one sailed on meanwhile, so it comes back somewhere it has never been
        self.ship(9, "Tanker", [(9, 60.34, 28.6, 12), (8, 57.67, 32.52, 80), (4, 57.67, 32.52, 80),
                                (3.9, 60.1, 27.5, 12)], imo=77)
        spoof.detect(self.db, self.now)
        flag, = spoof.report(self.db, self.now, LISTINGS)
        self.assertEqual(len(flag["ids"]), 4)

    def test_repeated_jumps_are_one_alert(self):
        away, home = (59.57, 28.25), (59.3, 28.23)
        self.ship(1, "Tanker", [(8, *home, 0), (7.95, *away, 0), (7.9, *home, 0), (5, *home, 0), (4.95, 59.6, 28.0, 0),
                                (4.9, *home, 0)])
        spoof.detect(self.db, self.now)
        self.assertEqual(len(spoof.report(self.db, self.now, {})), 1)

    def test_speed_while_lying_still(self):
        noisy = [(4 - n / 20, 59.915, 28.605 + (n % 3) / 5000, 9 if n % 8 == 0 else 1) for n in range(70)]
        self.ship(1, "Cargo", noisy)
        self.ship(2, "Other", noisy)                                        # tugs do this all day
        self.ship(3, "Cargo", [(h, la, lo, 0.1) for h, la, lo, _ in noisy])  # an ordinary ship at anchor
        self.ship(4, "Cargo", self.sailing(4, 1, 59, 24))                   # an ordinary ship sailing
        self.assertEqual([e["name"] for e in spoof.interference(self.db, self.now)], ["SHIP 1"])
        self.assertEqual(spoof.report(self.db, self.now, {}), [])            # it is a victim, so no alert

    def test_a_spot_where_ships_normally_sail_is_not_called_false(self):
        for n in range(3):
            self.ship(n + 1, "Tanker", [(2, 60.34, 28.6 + n / 50, 0), (1, 59.9, 25, 10)])
        spoof.detect(self.db, self.now)
        self.assertEqual(len(spoof.false_spots(self.db, self.now)), 1)
        self.crowd()
        for n in range(4):
            self.ship(50 + n, "Cargo", [(2, 59.9, 25 + n / 100, 8)])
        self.assertEqual(spoof.false_spots(self.db, self.now), [])

    def test_rescue_helicopters_are_not_ships(self):
        self.ship(111265585, "Other", [(1, 63, 22, 80), (.97, 63, 23, 80)])
        spoof.detect(self.db, self.now)
        self.assertEqual(spoof.report(self.db, self.now, {}), [])


class IdentityTests(RuleTest):
    def test_rename_is_flagged_but_a_typo_is_not(self):
        self.ship(1, "Cargo", [(1, 59.9, 25, 5)])
        for hours, name in ((3, "AURORA"), (2, "AURORA 1"), (1, "NEW MOON")):
            identity.save(self.db, [{"id": 1, "name": name, "imo": 0}], {}, self.now - hours * HOUR)
        flag, = identity.report(self.db, self.now, {})
        self.assertIn("from AURORA 1 to NEW MOON", flag["evidence"][0])

    def test_imo_checksum(self):
        self.assertTrue(identity.valid_imo(9348479))
        self.assertFalse(identity.valid_imo(9348478))


PIPES = [{"name": "Test Pipe", "schematic": False, "lines": [[[25.0, 59.0], [25.0, 60.5]]]}]


class PipelineTests(RuleTest):
    def track(self, speeds, lon=24.5, ship_id=1, imo=0, kind="Tanker"):
        """speeds: one per minute, sailing east along 59.9 and across the pipeline at 25.0."""
        points = []
        for n, speed in enumerate(speeds):
            points.append(((len(speeds) - n) / 60, 59.9, lon, speed))
            lon += speed / 60 * 1.852 / (111.2 * math.cos(math.radians(59.9)))
        self.ship(ship_id, kind, points, imo=imo)

    def flags(self):
        return pipelines.report(self.db, self.now, LISTINGS, PIPES)

    def test_slowing_over_a_pipeline_and_carrying_on_is_flagged(self):
        self.track([12] * 70 + [5] * 60 + [12] * 30)
        flag, = self.flags()
        self.assertEqual(flag["priority"], "Medium")
        self.assertIn("sped up again", " ".join(flag["evidence"]))

    def test_sanctions_raise_it(self):
        self.track([12] * 70 + [5] * 60 + [12] * 30, imo=77)
        self.assertEqual([f["priority"] for f in self.flags()], ["High"])

    def test_coming_in_to_anchor_is_low(self):
        self.track([12] * 70 + [5] * 30 + [0] * 60)
        self.assertEqual([f["priority"] for f in self.flags()], ["Low"])

    def test_a_waiting_area_lowers_it(self):
        self.track([12] * 70 + [5] * 60 + [12] * 30)
        for n in range(3):
            self.ship(10 + n, "Cargo", [(2, 59.9, 25 + n / 100, 0)])
        self.assertEqual([f["priority"] for f in self.flags()], ["Low"])

    def test_nothing_to_flag(self):
        self.track([12] * 160)                                           # never slowed
        self.track([4] * 300, ship_id=2)                                 # always slow
        self.track([12] * 70 + [5] * 10 + [12] * 60, ship_id=3)          # slow only briefly
        self.track([12] * 70 + [5] * 60 + [12] * 30, lon=22, ship_id=4)  # nowhere near
        self.track([0] * 160, lon=25, ship_id=5)                         # at anchor on top of it
        self.track([12] * 70 + [5] * 60, ship_id=6, kind="Other")        # a tug or fishing boat
        self.assertEqual(self.flags(), [])

    def test_reading_the_download(self):
        def item(name, medium, status, line, notes=""):
            return {"properties": {"name": name, "medium": medium, "status": status, "notes": notes, "country": "X"},
                    "geometry": {"type": "MultiLineString", "coordinates": [line]}}
        straight = [[24, 59], [24.1, 59.1], [24.2, 59.2]]
        found = pipelines.tidy({"features": [
            item("BIG PIPE", "Gas", "Active", straight, "Schematic Route"), item(None, None, "Active", straight),
            item("Drain", "Sewage", "Active", straight), item("Stub", "Gas", "Active", [[24, 59], [24.01, 59]]),
            item("Plan", None, "Application submitted", straight)]})
        self.assertEqual([(p["name"], p["schematic"]) for p in found],
                         [("Big Pipe", True), ("an unnamed pipeline (X)", False)])
        self.assertEqual(len(found[0]["lines"][0]), 2)                    # the middle point adds nothing


class CombineTests(unittest.TestCase):
    def critical(self, meeting, silence="Medium"):
        flags = [{"type": kind, "ids": [1], "time": time, "lat": 0, "lon": 0, "evidence": ["x"], "innocent": ["y"], **rest}
                 for kind, time, rest in (("silence", 0, {"priority": silence}), ("meeting", 3600, meeting))]
        return combine.find_critical(flags, {1: ("SHIP", "Tanker")})

    def test_two_separate_signs_are_critical(self):
        self.assertEqual(len(self.critical({"priority": "High", "alone": "High", "busy": False})), 1)

    def test_one_silence_is_not_counted_twice(self):
        self.assertEqual(self.critical({"priority": "High", "alone": "Medium", "busy": False}), [])
        self.assertEqual(len(self.critical({"priority": "High", "alone": "Medium", "busy": False}, "High")), 1)

    def test_a_busy_anchorage_never_leads_to_critical(self):
        self.assertEqual(self.critical({"priority": "High", "alone": "High", "busy": True}), [])


class VesselTests(unittest.TestCase):
    def test_ports_are_recognised_however_they_are_typed(self):
        self.assertEqual([vessel.port(x) for x in ("RU ULU", "RUULU", "UST-LUGA", "EETLL>RUULU")], ["Ust-Luga"] * 4)
        self.assertIsNone(vessel.port("FOR ORDER"))


if __name__ == "__main__":
    unittest.main()
