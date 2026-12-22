"""Motion, attribution and numeric traces. All fixtures stay local."""

import csv
from tempfile import TemporaryDirectory
from unittest import TestCase

from activity_log import Recorder
from capture import Stream, LAN
from daily_samples import example
from group_panel import GroupRecorder
from motion36 import MovingArms
from rtsp_camera import View
from workout import Workout


def person(t=0, x=0, key="overhead"):
    row = example(t / 2, key)[0]
    for p in row["keypoints"]:
        p["pixel_x"] += x
    return dict(row, bbox=(150 + x, 40, 490 + x, 480), confidence=0.97)


class GroupTest(TestCase):
    def test_order_independent_reps(self):
        s = Stream(LAN, 100, "auto", False, multi=True)
        for i in range(91):
            t = i / 15
            rows = [person(t), person(t, 560, "lateral")]
            r = s.process(t, rows[::-1] if i % 2 else rows)
        self.assertEqual(r["people"]["P01"]["counts"], {"overhead": 3})
        self.assertEqual(r["people"]["P02"]["counts"], {"lateral": 3})
        for out in r["people"].values():
            self.assertIsNone(out["energy"]["active_kcal"])
            self.assertGreater(out["energy"]["active_kcal_per_kg"], 0)
        self.assertFalse(s.recheck.is_set())

    def test_short_loss_then_new_id(self):
        s = Stream(LAN, 100, "auto", False, multi=True)
        for i in range(61):
            t = i / 15
            r = s.process(t, [person(t)] if i < 33 or i > 54 else [])
        self.assertEqual(r["people"]["P01"]["counts"], {"overhead": 1})
        self.assertEqual(r["people"]["P02"]["counts"], {})
        self.assertEqual(list(r["boxes"]), ["P02"])
        self.assertFalse(s.recheck.is_set())

    def test_ambiguous_overlap_pauses(self):
        s = Stream(LAN, None, "auto", False, multi=True)
        for i in range(5):
            s.process(i / 15, [person(0, -70), person(0, 70)])
        r = s.process(5 / 15, [person(0)])
        self.assertTrue(r["uncertain"])
        self.assertFalse(r["boxes"])
        self.assertTrue(all(x["quality"] == "paused" for x in r["updates"].values()))

    def test_crossing_pauses_tie_and_tracks_motion(self):
        s = Stream(LAN, None, "auto", False, multi=True)
        for i in range(41):
            x = i * 15
            rows = [person(0, x), person(0, 600 - x)]
            r = s.process(i / 15, rows[::-1] if i % 2 else rows)
            if i == 20:
                self.assertTrue(r["uncertain"])
                self.assertEqual(r["boxes"], {})
        self.assertEqual(set(r["people"]), {"P01", "P02"})
        self.assertGreater(r["boxes"]["P01"][0], r["boxes"]["P02"][0])

    def test_stationary_front_raise(self):
        a = MovingArms()
        events = []
        for i in range(31):
            row = person(0)
            if 7 <= i <= 19:
                for j in (7, 8, 9, 10):
                    row["keypoints"][j].update(
                        pixel_x=370 if j < 9 else 422, pixel_y=163
                    )
            ev = a.feed(i / 15, [row], dict(action="stand", event=None))
            if ev:
                events.append(ev[0])
        self.assertEqual(events, ["front_lift"])

    def test_pause_and_pan(self):
        s = Stream(LAN, 60, "auto", False, multi=True)
        for i in range(31):
            r = s.process(i / 15, [person(i / 15)], View())
        s.paused.set()
        for i in range(31, 61):
            r = s.process(i / 15, [person(i / 15)], View())
        self.assertEqual(r["people"]["P01"]["counts"], {"overhead": 1})
        s.paused.clear()
        for i in range(61, 75):
            r = s.process(i / 15, [person(i / 15)], View().focus(2))
        self.assertEqual(list(r["boxes"]), ["P02"])
        self.assertEqual(r["people"]["P02"]["counts"], {})

    def test_upper_while_walking(self):
        a = MovingArms()
        events = []
        for i in range(91):
            t = i / 15
            row = person(t, 110 * t)
            for k in (15, 16):
                row["keypoints"][k]["vis"] = 0
            ev = a.feed(t, [row], dict(action="walk", event=None))
            if ev:
                events.append(ev[0])
        self.assertEqual(events, ["overhead"] * 3)

    def test_no_raise_from_drift_or_incomplete_motion(self):
        a = MovingArms()
        for i in range(75):
            r = dict(action="walk", event=None)
            t = i / 15
            row = person(min(1, max(0, t - 3)), t * 100)
            self.assertIsNone(a.feed(t, [row], r))
        a.feed(5, [], dict(action="empty", event=None))
        for i in range(5):
            self.assertIsNone(
                a.feed(5.1 + i / 15, [person()], dict(action="walk", event=None))
            )

    def test_no_overlap_energy(self):
        w = Workout(72)
        for i in range(31):
            t = i / 15
            row = person(t, 100 * t)
            r = w.push(t, [row])
            self.assertLessEqual(r["energy"]["covered_s"], t + 1e-6)
        self.assertEqual(r["counts"], {"overhead": 1})

    def test_group_logs(self):
        class Panel:
            selected = "P01"

            def mass(self, pid):
                return (72, False) if pid == "P01" else (None, False)

        with TemporaryDirectory() as folder:
            logger = GroupRecorder(folder, "test", Panel())
            s = Stream(LAN, None, "auto", False, multi=True)
            for i in range(46):
                t = i / 15
                r = s.process(t, [person(t), person(t, 560, "lateral")])
                logger.add(r, (99, False))
            logger.add(r, (99, False), True)
            self.assertEqual(len(logger.logs), 2)
            for pid, log in logger.logs.items():
                with log.path.open(encoding="utf-8-sig") as f:
                    rows = list(csv.reader(f))
                self.assertEqual(rows[-1][1], "结束")
                self.assertEqual("公斤" in rows[0][5], pid == "P02")
                self.assertEqual(
                    rows[-1][-1], "已填体重" if pid == "P01" else "未填 · 每公斤"
                )
                self.assertEqual(
                    float(rows[-1][5]),
                    round(
                        r["people"][pid]["energy"]["active_kcal_per_kg"]
                        * (72 if pid == "P01" else 1),
                        5,
                    ),
                )

    def test_cumulative_not_provisional(self):
        with TemporaryDirectory() as folder:
            log = Recorder(folder, "test")
            w = Workout(70)
            for i in range(75):
                t = i / 15
                r = w.push(t, [person(t)] if i < 48 else [])
                log.add(r, (70, False))
            log.add(r, (70, False), True)
            with log.path.open(encoding="utf-8-sig") as f:
                rows = list(csv.reader(f))[1:]
            vals = [float(x[5]) for x in rows]
            self.assertEqual(vals, sorted(vals))
            self.assertTrue(any(float(x[6]) > 0 for x in rows))
