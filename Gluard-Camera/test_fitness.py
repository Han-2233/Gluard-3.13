from unittest import TestCase
from math import sin, cos, pi
import random
from fitness import EXTRA
from fitness_samples import pose_at, replay
from workout import Workout
from samples import scene
from phone_pose import PhonePose
from capture import Stream, open_capture


def skew(rows, angle, rng, noise=0):
    for k in rows[0]["keypoints"]:
        x, y = k["pixel_x"] - 320, k["pixel_y"] - 262
        k["pixel_x"] = 500 + cos(angle) * x + sin(angle) * y + rng.gauss(0, noise)
        k["pixel_y"] = 380 - sin(angle) * x + cos(angle) * y + rng.gauss(0, noise)
    return rows


class FitnessTests(TestCase):
    def test_both_sides_three_speeds(self):
        for k in EXTRA:
            for hz in [6, 15, 30]:
                for side in [0, 1]:
                    with self.subTest(k=k, hz=hz, side=side):
                        w = Workout(70)
                        for n in range(4 * hz + 1):
                            t = n / hz
                            r = w.push(t, pose_at(t / 2, k, side))
                        self.assertEqual(r["counts"], {k: 2})
                        e = r["energy"]
                        self.assertTrue(0 < e["covered_s"] <= 4)
                        self.assertAlmostEqual(
                            e["active_kcal"], (EXTRA[k][2] - 1) * 70 * e["covered_s"] / 3600
                        )

    def test_combined(self):
        w = Workout(70)
        for i in range(480):
            r = w.push(i / 20, replay(i / 20))
        self.assertEqual(r["counts"], dict.fromkeys(EXTRA, 1))

    def test_partial(self):
        for k in EXTRA:
            w = Workout(70)
            for i in range(34):
                r = w.push(i / 20, pose_at(min(i / 40, 0.5), k))
            self.assertFalse(r["counts"], k)
            self.assertEqual(r["energy"]["active_kcal"], 0, k)

    def test_missing_pose(self):
        for k in EXTRA:
            w = Workout(70)
            for i in range(41):
                r = w.push(i / 20, pose_at(i / 40, k) if i != 20 else [])
            self.assertFalse(r["counts"], k)

    def test_confirm_same_person(self):
        st = Stream("手机超广角", 70, "auto", False)
        for i in range(41):
            r = st.process(i / 20, pose_at(i / 40, "single_side"))
        old = r["energy"]["active_kcal"]
        self.assertGreater(old, 0)
        shifted = scene(0)
        for k in shifted[0]["keypoints"]:
            k["pixel_x"] += 240
        st.process(2.05, shifted)
        self.assertTrue(st.recheck.is_set())
        for i in range(42, 70):
            r = st.process(i / 20, scene(0))
        self.assertTrue(r["energy"]["locked"])
        self.assertEqual(r["energy"]["active_kcal"], old)
        st.confirm.set()
        st.process(3.5, scene(0))
        for i in range(41):
            r = st.process(3.55 + i / 20, pose_at(i / 40, "single_side"))
        self.assertFalse(st.recheck.is_set())
        self.assertEqual(r["counts"], {"single_side": 2})
        self.assertAlmostEqual(r["energy"]["active_kcal"], 2 * old)

    def test_no_pc_camera(self):
        with self.assertRaises(RuntimeError):
            open_capture(0)

    def test_rolling_camera(self):
        for k in EXTRA:
            for a in (-0.24, 0.24):
                with self.subTest(k=k, a=a):
                    rng = random.Random(34)
                    f = PhonePose()
                    w = Workout(70)
                    for i in range(125):
                        t = i / 20
                        rows = skew(
                            scene(0) if t < 1.5 else pose_at(min(2, (t - 1.5) / 2), k), a, rng, 1.05
                        )
                        r = w.push(t, f.feed(t, rows))
                    self.assertAlmostEqual(f.roll, -a, delta=0.03)
                    self.assertEqual(r["counts"], {k: 2})

    def test_still_with_noise(self):
        rng = random.Random(77)
        f = PhonePose()
        w = Workout(70)
        for i in range(260):
            t = i / 20
            r = w.push(t, f.feed(t, skew(scene(0), 0.23, rng, 2.6)))
        self.assertFalse(r["counts"])
        self.assertEqual(r["energy"]["active_kcal"], 0)

    def test_no_extra_step_after_jack(self):
        from fitness import More

        m = More()
        m.feed(0, scene(0), dict(action="jumping_jack", event="jumping_jack"))
        r = m.feed(0.15, scene(0), dict(action="march", event="march"))
        self.assertIsNone(r["event"])

    def test_short_gap_and_hidden_wrists(self):
        for k in ["free_curl", "high_pull", "single_side", "rotate", "rotator"]:
            w = Workout(70)
            for i in range(41):
                rows = pose_at(i / 40, k)
                if 10 <= i <= 30:
                    rows[0]["keypoints"][9]["vis"] = 0.1
                    rows[0]["keypoints"][10]["vis"] = 0.1
                r = w.push(i / 20, rows)
            self.assertFalse(r["counts"], k)

    def test_lean_over_desk(self):
        for angle in [-0.18, 0.18]:
            rng = random.Random(12)
            w = Workout(70)
            f = PhonePose()
            for i in range(120):
                rows = scene(0)
                if i > 22:
                    z = (1 - cos((i - 22) * pi / 40)) / 2
                    for j, q in enumerate(rows[0]["keypoints"]):
                        if j < 11:
                            q["pixel_x"] += 60 * z
                            q["pixel_y"] += 62 * z
                        if j >= 13:
                            q["vis"] = 0.01
                r = w.push(i / 20, f.feed(i / 20, skew(rows, angle, rng, 1)))
            self.assertFalse(r["counts"])
            self.assertEqual(r["energy"]["active_kcal"], 0)

    def test_tilted_fast_jacks(self):
        rng = random.Random(44)
        w = Workout(70)
        f = PhonePose()
        for i in range(110):
            u = min(14.5, max(10, 10 + (i / 20 - 1.2) * 1.75))
            r = w.push(i / 20, f.feed(i / 20, skew(scene(u), 0.18, rng, 1.2)))
        self.assertEqual(r["counts"], {"jumping_jack": 3})
