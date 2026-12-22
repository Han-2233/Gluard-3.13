"""Cycle and energy checks at laptop camera and nominal frame rates."""

import unittest
from workout import Workout
from training import TRAINING
from training_samples import ORDER, exercise, training_scene
from activity_log import snapshot
from test_workout import tuck, plank, raised
from samples import sample


class TrainingTests(unittest.TestCase):
    def test_both_sides_two_fps(self):
        for kind in ORDER:
            for side in (0, 1):
                for fps in (6, 15):
                    with self.subTest(kind=kind, side=side, fps=fps):
                        w = Workout(63.0)
                        for i in range(9 * fps + 1):
                            t = i / fps
                            r = w.push(t, exercise(t / 3, kind, side))
                        self.assertEqual(r["counts"], {kind: 3})
                        e = r["energy"]
                        self.assertLessEqual(e["covered_s"], 9)
                        self.assertGreater(e["covered_s"], 0)
                        self.assertAlmostEqual(
                            e["active_kcal"],
                            (e["by_action"][kind]["met"] - 1) * 63 * e["covered_s"] / 3600,
                        )

    def test_whole_sequence(self):
        w = Workout(70)
        for i in range(len(ORDER) * 80):
            r = w.push(i / 20, training_scene(i / 20))
        self.assertEqual(r["counts"], dict.fromkeys(ORDER, 1))
        self.assertLessEqual(r["energy"]["covered_s"], r["energy"]["elapsed_s"])

    def test_static_pose_is_not_a_rep(self):
        for kind in TRAINING:
            w = Workout(70)
            for i in range(45):
                r = w.push(i / 10, exercise(0.5, kind))
            self.assertFalse(r["counts"], kind)

    def test_no_half_reps(self):
        for kind in ORDER:
            w = Workout(70)
            for i in range(22):
                r = w.push(i / 12, exercise(i / 42, kind))
            self.assertFalse(r["counts"], kind)
            self.assertEqual(snapshot(r, 70, True)[1], 0)
            self.assertEqual(r["energy"]["active_kcal"], 0, kind)

    def test_single_frame_peak_rejected(self):
        for kind in TRAINING:
            w = Workout(70)
            for i in range(21):
                r = w.push(i / 10, exercise(0.5 if i == 10 else 0, kind))
            self.assertFalse(r["counts"], kind)

    def test_midcycle_interruption(self):
        for key in ("situp", "bridge", "tap", "knee_push", "hinge", "burpee"):
            for what in ("empty", "two", "paused", "gap", "stale"):
                w = Workout(55)
                for i in range(37):
                    rows = exercise(i / 36, key)
                    if i == 18:
                        if what == "empty":
                            rows = []
                        if what == "two":
                            rows *= 2
                        if what == "stale":
                            rows[0]["fresh"] = False
                    r = w.push(
                        i / 12 + (1 if i >= 18 and what == "gap" else 0),
                        rows,
                        paused=i == 18 and what == "paused",
                    )
                self.assertFalse(r["counts"], (key, what))
                self.assertEqual(r["energy"]["active_kcal"], 0)

    def test_burpee_embedded_press_once(self):
        poses = (
            [sample(0), tuck(), plank()]
            + [exercise(x / 10, "pushup") for x in range(11)]
            + [tuck(), raised(), sample(0)]
        )
        w = Workout(70)
        for i, p in enumerate(poses):
            r = w.push(i * 0.19, p)
        self.assertEqual(r["counts"], {"burpee": 1})
        self.assertAlmostEqual(
            r["energy"]["active_kcal"], (7.5 - 1) * 70 * 0.19 * (len(poses) - 1) / 3600
        )

    def test_no_burpee_without_landing(self):
        w = Workout(70)
        for i, p in enumerate([sample(0), tuck(), plank(), tuck(), raised(), raised()]):
            r = w.push(i * 0.3, p)
        self.assertEqual(r["counts"], {})

    def test_single_arm_occlusion(self):
        for side in (0, 1):
            w = Workout(70)
            for i in range(41):
                p = exercise(i / 40, "pushup")
                for j in (7 + side, 9 + side):
                    p[0]["keypoints"][j]["vis"] = 0.1
                r = w.push(i / 12, p)
            self.assertEqual(r["counts"], {"pushup": 1})

    def test_preview_not_billed_twice(self):
        for key in (
            "crunch",
            "leg_raise",
            "knee_push",
            "cross",
            "bridge",
            "situp",
            "punch",
            "climber",
            "burpee",
        ):
            w = Workout(70)
            partial = False
            for i in range(61):
                r = w.push(i / 20, exercise(i / 60, key))
                done, pend, _ = snapshot(r, 70)
                if pend > 0:
                    partial = True
                    self.assertEqual(done, 0)
                self.assertAlmostEqual(done + pend, r["energy"]["live_kcal"])
            self.assertTrue(partial, key)
            self.assertEqual(r["counts"], {key: 1})
            self.assertEqual(pend, 0)
            self.assertGreater(done, 0)


if __name__ == "__main__":
    unittest.main()
