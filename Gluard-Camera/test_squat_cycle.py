import math, random, unittest
from samples import scene
from phone_pose import PhonePose
from workout import Workout
from daily_samples import example
from training_samples import exercise
from test_fitness import skew


def squat(u, profile=False, hidden=False, scale=1.0, half=False):
    r = scene(0)
    p = r[0]["keypoints"]
    d = (1 - math.cos(2 * math.pi * u)) * 0.5 * (0.30 if half else 1.0)
    for i, q in enumerate(p):
        if i < 11:
            q["pixel_y"] += 65 * d
            q["pixel_x"] -= 14 * d
        elif i < 13:
            q["pixel_y"] += 44 * d
            q["pixel_x"] += 23 * d if profile else 0
        elif i < 15:
            q["pixel_y"] += 11 * d
            q["pixel_x"] += (-33 if profile else (-8 if i == 13 else 8)) * d
        if hidden and i in (14, 16):
            q["vis"] = 0.1
        q["pixel_y"] *= scale
        q["pixel_x"] *= scale
    return r


class SquatRegression(unittest.TestCase):
    def test_frontal_knees_project_straight(self):
        for mode in ("auto", "squat"):
            for rate, period in [(8, 1.6), (15, 2.0), (30, 4.5)]:
                with self.subTest(mode=mode, hz=rate, period=period):
                    w = Workout(70, mode)
                    for i in range(int((period * 3 + 0.6) * rate) + 1):
                        t = i / rate
                        r = w.push(t, squat(min(3, t / period)))
                    self.assertEqual(r["counts"], {"squat": 3})
                    e = r["energy"]
                    self.assertGreater(e["covered_s"], 0)
                    self.assertLess(e["covered_s"], 3 * period + 0.1)
                    self.assertAlmostEqual(e["active_kcal"], e["covered_s"] * 70 * 2 / 3600)

    def test_profile_one_side(self):
        for scale in (0.6, 1.0, 1.7):
            w = Workout(60, "squat")
            for i in range(86):
                r = w.push(i / 20, squat(min(2, i / 40), True, True, scale))
            self.assertEqual(r["counts"], {"squat": 2})

    def test_missing_ankle_after_bottom(self):
        for mode in ("auto", "squat"):
            w = Workout(70, mode)
            for i in range(45):
                x = squat(min(1, i / 40))
                if 23 <= i <= 25:
                    for j in (15, 16):
                        x[0]["keypoints"][j]["vis"] = 0.05
                r = w.push(i / 20, x)
            self.assertEqual(r["counts"], {"squat": 1})

    def test_interruptions_clear(self):
        for kind in ("pause", "out", "multiple", "gap", "stale", "long_hide"):
            w = Workout(70, "squat")
            for i in range(45):
                t = i / 20
                x = squat(min(1, i / 40))
                if i == 21:
                    if kind == "out":
                        x = []
                    if kind == "multiple":
                        x = x * 2
                    if kind == "stale":
                        x[0]["fresh"] = False
                if kind == "long_hide" and 21 <= i <= 31:
                    for j in (15, 16):
                        x[0]["keypoints"][j]["vis"] = 0
                r = w.push(
                    t + (1 if i >= 21 and kind == "gap" else 0), x, i == 21 and kind == "pause"
                )
            self.assertFalse(r["counts"], kind)
            self.assertEqual(r["energy"]["active_kcal"], 0)

    def test_exclude_unfinished_or_other(self):
        for kind in (
            "low",
            "small",
            "bent",
            "jack",
            "march",
            "knee",
            "lunge",
            "side_lunge",
            "walk",
            "start_low",
        ):
            w = Workout(70, "squat")
            for i in range(70):
                t = i / 20
                if kind == "low":
                    x = squat(min(t / 2, 0.5))
                if kind == "small":
                    x = squat(t / 2, half=True)
                if kind == "bent":
                    x = exercise(t / 2, "hinge")
                if kind == "side_lunge":
                    x = exercise(t / 2, kind)
                if kind in ("march", "knee", "lunge"):
                    x = example(t / 2, kind)
                if kind == "jack":
                    x = scene(10 + t)
                if kind == "walk":
                    x = scene(15 + t)
                if kind == "start_low":
                    x = squat(min(0.5 + t / 2, 1))
                r = w.push(t, x)
            self.assertFalse(r["counts"], kind)
            self.assertEqual(r["energy"]["active_kcal"], 0)

    def test_phone_roll_and_jitter(self):
        for a in (-0.24, 0.24):
            for profile in (False, True):
                f = PhonePose()
                rng = random.Random(238)
                w = Workout(70, "auto")
                for i in range(154):
                    t = i / 20
                    u = max(0, min(3, (t - 1.2) / 2))
                    r = w.push(t, f.feed(t, skew(squat(u, profile), a, rng, 1.7)))
                self.assertEqual(r["counts"], {"squat": 3}, (a, profile))

    def test_recover_after_low_foot_jitter(self):
        # Same sequence of states as the USB logs: confirmed low, feet jump,
        # ankles disappear briefly, then return to the initial pose.
        w = Workout(70, "auto")
        for i in range(130):
            u = min(3, i / 40)
            rows = squat(u)
            if 18 <= i % 40 <= 22:
                rows[0]["keypoints"][15]["pixel_x"] += 75
            elif 23 <= i % 40 <= 29:
                for j in (15, 16):
                    rows[0]["keypoints"][j]["vis"] = 0.1
            r = w.push(i / 20, rows)
        self.assertEqual(r["counts"], {"squat": 3})
        self.assertTrue(0 < r["energy"]["covered_s"] <= 6)

    def test_sustained_new_foot_position_cancels(self):
        w = Workout(70, "auto")
        for i in range(65):
            rows = squat(min(1, i / 40))
            if 18 <= i <= 48:
                rows[0]["keypoints"][15]["pixel_x"] += 75
            r = w.push(i / 20, rows)
        self.assertFalse(r["counts"])

    def test_auto_only_squat_ui(self):
        from workout import MODES

        self.assertNotIn("squat", MODES.values())
        w = Workout(70)
        for i in range(41):
            r = w.push(i / 20, squat(i / 40))
            self.assertNotIn("%", r["phase"])
        self.assertEqual(r["counts"], {"squat": 1})
