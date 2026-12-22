"""Synthetic regression tests only. No webcam, server or model required."""

import math
import unittest
from collections import Counter

from demo import V2Input
from engine import Session
from samples import sample, scene


def sequence(get, fps=15, duration=4, mode="auto"):
    s = Session(mode)
    return [s.push(i / fps, get(i / fps)) for i in range(round(duration * fps) + 1)]


def changed(t, kind="rest", hide=(), dx=0, dy=0):
    rows = sample(t, kind)
    for i, p in enumerate(rows[0]["keypoints"]):
        p["pixel_x"] += dx
        p["pixel_y"] += dy
        if i in hide:
            p["vis"] = 0.08
    return rows


def approach(t):
    # Deliberate scale change, one step, arm swing and loss of feet at the left edge.
    row = sample(t, scale=0.78 + 0.16 * t)[0]
    k = row["keypoints"]
    for p in k:
        p["pixel_x"] += 200 - 63 * t
    k[9]["pixel_y"] -= 58 * math.sin(3 * t)
    k[10]["pixel_y"] += 37 * math.sin(3 * t)
    k[15]["pixel_x"] += 22 * math.sin(4 * t)
    k[16]["pixel_x"] -= 22 * math.sin(4 * t)
    if t > 2:
        k[15]["vis"] = k[16]["vis"] = 0.14
    return [row]


class RuleTests(unittest.TestCase):
    def test_no_personal_fields(self):
        r = Session().push(0, sample(0))
        self.assertEqual(
            set(r), {"action", "label", "phase", "detail", "event", "counts", "quality", "features"}
        )

    def test_original_cycles(self):
        for fps in (4, 10, 15, 30, 60):
            for kind, expected in (("jack", "jumping_jack"), ("squat", "squat")):
                for scale in (0.5, 1, 2):
                    with self.subTest(fps=fps, kind=kind, scale=scale):
                        out = sequence(lambda t: sample(t, kind, scale), fps)
                        self.assertEqual([r["event"] for r in out if r["event"]], [expected] * 4)
                        self.assertEqual(out[-1]["counts"][expected], 4)

    def test_idle(self):
        out = sequence(lambda t: changed(t, dx=1.5 * math.sin(2 * t), dy=2 * math.sin(7 * t)))
        self.assertEqual(out[-1]["action"], "stand")
        self.assertFalse(any(r["event"] for r in out))

    def test_side_walk(self):
        for fps in (4, 15, 30):
            out = sequence(lambda t: scene(15 + t), fps)
            self.assertIn("walk", {r["action"] for r in out})
            self.assertFalse(any(r["event"] for r in out))

    def test_approach_and_exit_not_jack(self):
        for fps in (4, 12, 30):
            out = sequence(approach, fps, 2.8)
            self.assertIn("move", {r["action"] for r in out})
            self.assertTrue(all(r["action"] != "jumping_jack" and not r["event"] for r in out))

    def test_stand_and_move(self):
        out = sequence(lambda t: changed(t, dx=60 * t))
        self.assertEqual(out[-1]["action"], "move")

    def test_arms_without_feet(self):
        for one in (False, True):

            def get(t):
                rows = sample(t, "jack")
                for i in [15, 16] + ([10] if one else []):
                    rows[0]["keypoints"][i] = sample(t)[0]["keypoints"][i]
                return rows

            out = sequence(get)
            self.assertIn("arm_raise" if one else "both_arms", {r["action"] for r in out})
            self.assertFalse(any(r["event"] for r in out))

    def test_feet_without_arms(self):
        def get(t):
            rows = sample(t, "jack")
            rows[0]["keypoints"][9:11] = sample(t)[0]["keypoints"][9:11]
            return rows

        out = sequence(get)
        self.assertFalse(any(r["action"] == "jumping_jack" for r in out))

    def test_incomplete_returns(self):
        for k in ("jack", "squat"):
            out = sequence(lambda t: sample(min(0.5, t), k))
            self.assertFalse(any(r["event"] for r in out))

    def test_already_down(self):
        out = sequence(lambda t: sample(0.5 + 0.5 * min(t, 1.0), "squat"))
        self.assertFalse(any(r["event"] for r in out))

    def test_hidden_wrists_only_gate_jack(self):
        squat = sequence(lambda t: changed(t, "squat", hide=(9, 10)))
        jacks = sequence(lambda t: changed(t, "jack", hide=(9, 10)))
        self.assertEqual(squat[-1]["counts"]["squat"], 4)
        self.assertFalse(any(r["event"] for r in jacks))

    def test_lower_body_occluded(self):
        out = sequence(lambda t: changed(t, "jack", hide=(15, 16)))
        self.assertIn("both_arms", {r["action"] for r in out})
        self.assertTrue(all(r["quality"] == "upper" and not r["event"] for r in out))

    def test_reset_at_interruption(self):
        for issue, reason in [
            ([], "empty"),
            (sample(0) * 2, "multiple"),
            (changed(0, hide=(5, 6)), "occluded"),
            ([dict(sample(0)[0], fresh=False)], "stale"),
        ]:
            s = Session()
            for i in range(7):
                s.push(i * 0.1, sample(i * 0.1, "jack"))
            self.assertEqual(s.push(0.65, issue)["action"], reason)
            self.assertIsNone(s.push(0.9, sample(0))["event"])

    def test_lost_timing(self):
        s = Session()
        s.push(0, sample(0))
        s.push(0.5, sample(0.5, "squat"))
        self.assertEqual(s.push(1.2, sample(0))["action"], "gap")
        self.assertEqual(sum(s.counts.values()), 0)
        for bad in (1.2, 1.0, math.nan, math.inf):
            with self.assertRaises(ValueError):
                s.push(bad, sample(0))

    def test_bad_view_and_malformed(self):
        self.assertEqual(Session().push(0, sample(0, scale=0.12))["action"], "bad_view")
        for k in ([], [None] * 17, [{}] * 17):
            self.assertEqual(Session().push(0, [dict(keypoints=k)])["action"], "occluded")
        bad = sample(0)
        bad[0]["keypoints"][11]["pixel_y"] = math.nan
        self.assertEqual(Session().push(0, bad)["action"], "occluded")

    def test_handoff(self):
        s = Session()
        for t in [0, 0.25, 0.5]:
            s.push(t, [dict(sample(t, "jack")[0], track_id=1)])
        r = s.push(0.75, [dict(sample(0)[0], track_id=2)])
        self.assertEqual(r["action"], "handoff")
        self.assertIsNone(r["event"])

    def test_rope_rate_and_cycles(self):
        self.assertEqual(
            sequence(lambda t: sample(t, "rope"), 4, mode="rope")[-1]["action"], "low_rate"
        )
        out = sequence(lambda t: scene(t, "rope"), 20, 4, "rope")
        self.assertEqual(out[-1]["counts"]["bounce"], 6)

    def test_mixed_example(self):
        out = sequence(scene, 20, 21)
        self.assertEqual(
            Counter(x["event"] for x in out if x["event"]), {"squat": 2, "jumping_jack": 3}
        )
        self.assertTrue(
            {"stand", "walk", "arm_raise", "squat", "jumping_jack"} <= {r["action"] for r in out}
        )

    def test_ignore_server_labels(self):
        d = V2Input()
        row = dict(
            sample(0)[0], track_id=7, name="unused", motion={"exercise_type": "jumping_jack"}
        )

        def send(t):
            return d.decode(dict(timestamp=t, persons=[row]))

        t, p = send(2.0)
        self.assertEqual(set(p[0]), {"fresh", "keypoints", "track_id"})
        self.assertTrue(p[0]["fresh"])
        self.assertIsNone(send(2.0))
        self.assertIsNone(send(1.0))
        self.assertFalse(send(2.1)[1][0]["fresh"])
        row.update(fresh=True)
        self.assertTrue(send(2.2)[1][0]["fresh"])

    def test_late_return(self):
        for kind in ("squat", "jack"):
            out = sequence(lambda t: sample(min(0.5, t), kind) if t < 7 else sample(0), 10, 8)
            self.assertFalse(any(r["event"] for r in out))

    def test_low_rate_phase_offsets(self):
        for fps in (4, 8, 15, 30):
            for kind, key in [("jack", "jumping_jack"), ("squat", "squat")]:
                for phase in range(8):
                    with self.subTest(fps=fps, kind=kind, phase=phase):
                        s = Session()
                        for j in range(6 * fps):
                            t = (j + phase / 8) / fps
                            s.push(t, sample(max(0, min(4, t - 1)), kind))
                        self.assertEqual(s.counts[key], 4)

    def test_single_bad_frame(self):
        for fps in (4, 15, 30):
            for kind in ("squat", "jack"):
                out = sequence(lambda t: sample(0.5 if t == 1 else 0, kind), fps)
                self.assertFalse(any(r["event"] for r in out))

    def test_irregular_frame_times(self):
        for kind, key in [("jack", "jumping_jack"), ("squat", "squat")]:
            s = Session()
            for n in range(91):
                t = n / 15 + 0.009 * math.sin(n)
                r = s.push(t, sample(t, kind))
            self.assertEqual(r["counts"][key], 6)

    def test_unknown(self):
        out = sequence(lambda t: changed(t, dy=20 * math.sin(5 * t)))
        self.assertIn("unknown", {r["action"] for r in out})
        self.assertFalse(any(r["event"] for r in out))


if __name__ == "__main__":
    unittest.main(verbosity=2)
