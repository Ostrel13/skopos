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
import detect
import feeds
import identity
import meet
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

    def listen(self, start, end=0, region="baltic"):
        """Record that the app was listening from start to end hours ago."""
        t = self.now - start * HOUR
        while t <= self.now - end * HOUR:
            self.db.execute("INSERT OR IGNORE INTO listening VALUES (?,?)", (region, t))
            t += 20

    def ship(self, ship_id, kind, points, imo=0):
        """points: (hours ago, lat, lon, speed)"""
        rows = [(ship_id, self.now - h * HOUR, lat, lon, speed, 90) for h, lat, lon, speed in points]
        self.db.executemany("INSERT INTO positions VALUES (?,?,?,?,?,?)", rows)
        self.db.execute("INSERT INTO ships VALUES (?,?,?,?,?,?,'baltic')",
                        (ship_id, f"SHIP {ship_id}", kind, "", max(r[1] for r in rows), imo))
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
        return detect.report(self.db, self.now, LISTINGS)["flags"]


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

    def test_listening_to_one_region_says_nothing_about_another(self):
        self.listen(4, region="aegean")
        self.ship(1, "Tanker", self.sailing(2, 1.5, 59.9, 24.9))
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


class FeedTests(unittest.TestCase):
    def test_aegean_feed_ignores_messages_that_carry_no_new_position(self):
        def message(kind, text, lat):
            seen = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            return {"geometry": {"coordinates": [28.8, lat]}, "properties": {
                "mmsi": 1, "kind": kind, "msg_type": text, "seen": seen, "sog": 0.1,
                "imo": 9348479, "type": 80, "to_bow": 200, "to_stern": 40, "eta": "12-25 08:00"}}
        feed, original = feeds.Aegean(), feeds.fetch
        try:
            feeds.fetch = lambda url: {"features": [message("vessel", "PositionReport", 40.9),
                                                    message("base", "BaseStationReport", 41)]}
            ship, = feed.get_ships()
            self.assertEqual((ship["kind"], ship["length"], ship["region"]), ("Tanker", 240, "aegean"))
            feeds.fetch = lambda url: {"features": [message("vessel", "ShipStaticData", 40.5)]}
            self.assertEqual(feed.get_ships()[0]["lat"], 40.9)
        finally:
            feeds.fetch = original


class VesselTests(unittest.TestCase):
    def test_ports_are_recognised_however_they_are_typed(self):
        self.assertEqual([vessel.port(x) for x in ("RU ULU", "RUULU", "UST-LUGA", "EETLL>RUULU")], ["Ust-Luga"] * 4)
        self.assertIsNone(vessel.port("FOR ORDER"))


if __name__ == "__main__":
    unittest.main()
