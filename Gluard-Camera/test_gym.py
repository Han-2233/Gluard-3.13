"""Gym, recovery and cross-action regressions. All input is synthetic."""

import csv
import random
import unittest
from tempfile import TemporaryDirectory
from activity_log import Recorder
from gym import MACHINES
from gym_samples import motion
from phone_pose import PhonePose
from samples import scene
from test_squat_cycle import squat
from workout import MODES, Workout


class EquipmentTests(unittest.TestCase):
    def test_75_phone_sequences(self):
        for m in MACHINES:
            self.assertEqual(MODES[MACHINES[m][0]], m)
            for hz in (9, 15, 24):
                for period in (
                    [0.60, 1, 1.4, 1.85]
                    if m == "bike"
                    else [1.1, 1.5, 2.1]
                    if m == "elliptical"
                    else [1.9, 2.4, 3.6]
                ):
                    with self.subTest(mode=m, fps=hz, seconds=period):
                        w = Workout(70, m)
                        f = PhonePose()
                        rng = random.Random(7)
                        for i in range(int((3 * period + 0.80) * hz)):
                            t = i / hz
                            rows = motion(m, min(3, max(0, t - 0.32) / period))
                            for q in rows[0]["keypoints"]:
                                q["pixel_x"] += rng.uniform(-1.25, 1.25)
                                q["pixel_y"] += rng.uniform(-1.25, 1.25)
                            r = w.push(t, f.feed(t, rows))
                        self.assertEqual(r["counts"], {m: 3})
                        e = r["energy"]
                        self.assertTrue(0 < e["covered_s"] <= e["elapsed_s"] + 0.00001)
                        self.assertAlmostEqual(
                            e["active_kcal"], 70 * e["covered_s"] * (MACHINES[m][2] - 1) / 3600
                        )

    def test_bike_auto_mirror_and_scale(self):
        for scale in (-0.62, 1.45):
            w = Workout(70)
            for i in range(106):
                t = i / 20
                x = motion("bike", t)
                for p in x[0]["keypoints"]:
                    p["pixel_x"] = 480 + scale * p["pixel_x"]
                    p["pixel_y"] *= abs(scale)
                r = w.push(t, x)
            self.assertEqual(r["counts"], {"bike": 5})
            self.assertEqual(r["cadence"], 60)

    def test_auto_requires_loop_and_grip(self):
        for fault in ("vertical", "moving_hands", "hidden"):
            w = Workout()
            for i in range(100):
                rows = motion("bike", i / 20)
                p = rows[0]["keypoints"]
                if fault == "vertical":
                    p[15]["pixel_x"] = 320
                    p[16]["pixel_x"] = 354
                if fault == "moving_hands":
                    p[9]["pixel_x"] = p[15]["pixel_x"]
                if fault == "hidden":
                    p[10]["vis"] = 0
                r = w.push(i / 20, rows)
            self.assertNotIn("bike", r["counts"])

    def test_no_half_reps_or_noise(self):
        for m in MACHINES:
            for issue in ("static", "half", "spike", "no_joints"):
                w = Workout(70, m)
                for i in range(81):
                    u = (
                        min(0.50, i / 48)
                        if issue == "half"
                        else 0.5
                        if issue == "spike" and i == 18
                        else 0
                    )
                    x = motion(m, u)
                    if issue == "no_joints":
                        x = [{"keypoints": None}]
                    r = w.push(i / 20, x)
                self.assertFalse(r["counts"], (m, issue))
                self.assertEqual(r["energy"]["active_kcal"], 0)

    def test_leg_profile_requires_consistent_side(self):
        for switch in (False, True):
            w = Workout(70, "leg_ext")
            for i in range(45):
                x = motion("leg_ext", min(1, i / 40))
                x[0]["keypoints"][15 if switch and i > 20 else 16]["vis"] = 0
                r = w.push(i / 20, x)
            self.assertEqual(r["counts"].get("leg_ext", 0), int(not switch))

    def test_stop_interrupts(self):
        for issue in ("pause", "multiple", "missing", "stale", "jump", "gap", "track"):
            for m in ("bike", "leg_ext"):
                w = Workout(70, m)
                for i in range(45):
                    x = motion(m, min(1, i / 40))
                    if issue == "track":
                        x[0]["track_id"] = int(i >= 22)
                    if issue == "jump" and i >= 22:
                        for p in x[0]["keypoints"]:
                            p["pixel_x"] += 320
                    if 19 <= i <= 25:
                        if issue == "missing":
                            x[0]["keypoints"][15]["vis"] = 0
                            x[0]["keypoints"][16]["vis"] = 0
                        if issue == "multiple":
                            x *= 2
                        if issue == "stale":
                            x[0]["fresh"] = False
                    r = w.push(
                        i / 20 + (1 if issue == "gap" and i >= 22 else 0),
                        x,
                        issue == "pause" and i == 22,
                    )
                self.assertFalse(r["counts"], (m, issue))
                self.assertEqual(r["energy"]["active_kcal"], 0)
                if issue in ("jump", "track"):
                    self.assertTrue(r["energy"]["locked"])

    def test_wrong_movements(self):
        for m in ("bike", "elliptical", "erg"):
            for other in ("walk", "squat", "jack", "cable_row"):
                w = Workout(70, m)
                for i in range(80):
                    t = i / 20
                    x = (
                        motion("cable_row", t / 2)
                        if other == "cable_row"
                        else scene(dict(walk=15, squat=5, jack=10)[other] + t)
                    )
                    r = w.push(t, x)
                self.assertFalse(r["counts"], (m, other))

    def test_stationary_ankle_not_a_cycle(self):
        for j in (15, 16):
            w = Workout(70, "bike")
            for i in range(101):
                x = motion("bike", i / 20)
                x[0]["keypoints"][j]["pixel_y"] = 320
                r = w.push(i / 20, x)
            self.assertFalse(r["counts"])

    def test_log_and_cadence(self):
        with TemporaryDirectory() as folder:
            log = Recorder(folder, "gym")
            w = Workout(70, "bike")
            for i in range(81):
                r = w.push(i / 20, motion("bike", i / 20))
                log.add(r, (70, False))
            log.add(r, (70, False), True)
            with log.path.open(encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[-1]["完成次数"], "4")
            self.assertEqual(rows[-1]["每分钟完整周期数"], "60")
            self.assertEqual(rows[-1]["动作"], "动感单车")

    def test_squat_with_hidden_ankles(self):
        for first, last, expected in [(13, 24, 1), (10, 28, 0), (13, 47, 0)]:
            w = Workout(70)
            for i in range(48):
                x = squat(min(1, i / 40))
                if first <= i <= last:
                    for j in (15, 16):
                        x[0]["keypoints"][j]["vis"] = 0
                r = w.push(i / 20, x)
                if i <= last:
                    self.assertFalse(r["counts"])
            self.assertEqual(r["counts"].get("squat", 0), expected)

    def test_jack_landing_and_next_squat(self):
        for shift in (0, 41):
            w = Workout(70)
            for i in range(31):
                x = scene(10 + i / 20)
                if i >= 20:
                    for p in x[0]["keypoints"]:
                        p["pixel_x"] += shift
                r = w.push(i / 20, x)
            self.assertEqual(r["counts"].get("jumping_jack", 0), int(shift == 0))
            for i in range(51):
                r = w.push((31 + i) / 20, squat(max(0, min(1, (i - 6) / 40))))
            self.assertEqual(r["counts"].get("squat", 0), 1)
