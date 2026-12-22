import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from activity_log import Recorder, parse_weight, snapshot
from daily import EXERCISES
from daily_samples import example, daily_scene
from samples import sample, scene
from validation import inputs
from workout import Workout


class DailyTests(unittest.TestCase):
    def test_two_sides_two_rates(self):
        for key in EXERCISES:
            for hz in (6, 15):
                for side in (0, 1):
                    with self.subTest(key=key, rate=hz, side=side):
                        w = Workout(60)
                        for i in range(6 * hz + 1):
                            t = i / hz
                            r = w.push(t, example(t / 2, key, side))
                        self.assertEqual(r["counts"], {key: 3})
                        e = r["energy"]
                        self.assertGreater(e["active_kcal"], 0)
                        self.assertLessEqual(e["covered_s"], e["elapsed_s"])
                        self.assertAlmostEqual(
                            e["active_kcal"], (EXERCISES[key][2] - 1) * 60 * e["covered_s"] / 3600
                        )

    def test_guide_sequence(self):
        w = Workout(70)
        for i in range(60 * len(EXERCISES)):
            r = w.push(i / 20, daily_scene(i / 20))
        self.assertEqual(r["counts"], dict.fromkeys(EXERCISES, 1))

    def test_webcam_arms_only(self):
        for key in ("reach", "overhead", "lateral", "press", "chest"):
            w = Workout(65)
            for i in range(51):
                rows = example(i / 25, key)
                for j in range(11, 17):
                    rows[0]["keypoints"][j]["vis"] = 0.1
                r = w.push(i / 12, rows)
            self.assertEqual(r["counts"], {key: 2}, key)
            self.assertGreater(r["energy"]["active_kcal"], 0)

    def test_incomplete_motion_not_booked(self):
        for key in EXERCISES:
            w = Workout(70)
            for i in range(30):
                r = w.push(i / 15, example(min(i / 29, 0.50), key))
            self.assertFalse(r["counts"], key)
            self.assertAlmostEqual(r["energy"]["active_kcal"], 0, key)
            self.assertGreater(r["energy"]["live_kcal"], 0, key)
            self.assertEqual(snapshot(r, 70, True)[:2], (0, 0))

    def test_gaps_cannot_finish_prior_cycle(self):
        for reason in ("paused", "empty", "two", "gap", "stale"):
            w = Workout(70)
            for i in range(25):
                t = i / 12
                p = example(i / 24, "overhead")
                if i == 12:
                    if reason == "empty":
                        p = []
                    if reason == "two":
                        p *= 2
                    if reason == "stale":
                        p[0]["fresh"] = False
                r = w.push(
                    t + (1 if reason == "gap" and i >= 12 else 0), p, reason == "paused" and i == 12
                )
            self.assertEqual(r["counts"], {}, reason)
            self.assertAlmostEqual(r["energy"]["live_kcal"], 0)

    def test_no_jack_on_one_side_step_or_hidden_hand(self):
        for key in ("side_step", "veiled", "feet_lift"):
            w = Workout(70)
            for i in range(151):
                r = w.push(i / 15, inputs(i / 15, key))
            self.assertEqual(r["counts"], {})
            self.assertEqual(r["energy"]["active_kcal"], 0)

    def test_stand_in_place_and_camera_pan(self):
        w = Workout(70)
        for i in range(120):
            p = scene(0)
            for v in p[0]["keypoints"]:
                v["pixel_x"] += i * 2.2
            r = w.push(i / 15, p)
        self.assertEqual(r["counts"], {})
        self.assertEqual(r["energy"]["covered_s"], 0)

    def test_preview_to_confirm_without_double_count(self):
        for key in ("jack", "squat"):
            w = Workout(70)
            seen = False
            for i in range(31):
                r = w.push(i / 15, sample(min(1, i / 30), key))
                done, prior, rate = snapshot(r, 70)
                if prior > 0:
                    self.assertEqual(done, 0)
                    self.assertGreater(rate, 0)
                    seen = True
            self.assertTrue(seen)
            self.assertEqual(sum(r["counts"].values()), 1)
            self.assertEqual(prior, 0)
            self.assertAlmostEqual(done, r["energy"]["active_kcal"])
            self.assertAlmostEqual(done, r["energy"]["live_kcal"])

    def test_kg_and_jin(self):
        for text in ("70", "70kg", "70公斤", "140斤", "70千克"):
            self.assertEqual(parse_weight(text), (70, False))
        self.assertEqual(parse_weight(""), (70, True))
        for text in ("-4", "0", "nan", "inf", "abc", "1e9"):
            with self.assertRaises(ValueError):
                parse_weight(text)

    def test_history_and_weight_change(self):
        with TemporaryDirectory() as folder:
            w = Workout()
            log = Recorder(Path(folder), "sample")
            for i in range(80):
                r = w.push(i / 12, example(i / 24, "overhead"))
                log.add(r, (70, True))
            log.add(r, (70, True), True)
            with log.path.open(encoding="utf-8-sig") as f:
                rows = list(csv.reader(f))[1:]
            self.assertEqual({int(float(x[0])) for x in rows}, set(range(7)))
            self.assertEqual(rows[-1][1], "结束")
            self.assertEqual(rows[-1][-1], "70 kg 示例")
            self.assertAlmostEqual(float(rows[-1][6]), 0)
            log.flush((63, False))
            with log.path.open(encoding="utf-8-sig") as f:
                new = list(csv.reader(f))[1:]
            self.assertEqual(len(new), len(rows))
            for before, after in zip(rows, new):
                self.assertEqual(after[-1], "已填体重")
                self.assertAlmostEqual(float(before[7]) * 0.9, float(after[7]), delta=0.000011)
            self.assertAlmostEqual(
                float(new[-1][7]), r["energy"]["active_kcal_per_kg"] * 63, delta=0.00001
            )


if __name__ == "__main__":
    unittest.main()
