"""Reproducible accounting tests using synthetic data and known durations."""

import math
import unittest

from energy import MemberSession, Meter, MotionSession, estimate
from samples import sample, scene


def push(m, t, action, *, start=None, paused=False):
    return m.push(
        t,
        dict(
            action=action,
            quality="paused" if paused else "full",
            event=action if start is not None else None,
            cycle_start=start,
        ),
    )


def replay(kg=None, **kw):
    s = MotionSession(kg=kg, **kw)
    for i in range(421):
        t = i / 20
        r = s.push(t, scene(t))
    return r["energy"]


class EnergyTests(unittest.TestCase):
    def test_walking_10_minutes(self):
        m = Meter(60)
        for i in range(2401):
            e = push(m, i / 4, "walk")
        self.assertEqual(e["covered_s"], 600)
        self.assertAlmostEqual(e["gross_kcal"], 23)
        self.assertAlmostEqual(e["active_kcal"], 13)

    def test_missing_body_mass(self):
        e = replay()
        self.assertIsNone(e["gross_kcal"])
        self.assertIsNone(e["active_kcal"])
        self.assertGreater(e["active_kcal_per_kg"], 0)
        self.assertAlmostEqual(replay(62)["active_kcal"], 62 * e["active_kcal_per_kg"])

    def test_invalid_weight(self):
        for x in (math.inf, math.nan, 0, -1, True, 501, "65"):
            with self.assertRaises(ValueError):
                Meter(x)

    def test_met_limits(self):
        for m, t in [(0, 1), (1, -1), (math.nan, 1), (2, math.inf)]:
            with self.assertRaises(ValueError):
                estimate(m, t)

    def test_standing_and_walking(self):
        m = Meter(65)
        for t, a in [(0, "stand"), (0.25, "stand"), (0.50, "walk"), (0.75, "walk")]:
            e = push(m, t, a)
        self.assertAlmostEqual(e["covered_s"], 0.5)
        self.assertAlmostEqual(e["gross_kcal"], 0.25 * (1.3 + 2.3) * 65 / 3600)

    def test_complete_only_and_no_dwell(self):
        m = Meter(60)
        for t in (0, 0.25, 0.5, 0.75):
            e = push(m, t, "squat")
            self.assertEqual(e["gross_kcal"], 0)
        e = push(m, 1.0, "squat", start=0)
        self.assertEqual(e["covered_s"], 1)
        self.assertAlmostEqual(e["gross_kcal"], 0.05)
        self.assertEqual(push(m, 1.25, "squat")["delta_s"], 0)

    def test_unknown_and_dropped_samples(self):
        m = Meter(72)
        for i, a in enumerate(
            ("move", "arm_raise", "unknown", "both_arms", "still", "bounce", "stand")
        ):
            e = push(m, i / 5, a)
            self.assertEqual(e["covered_s"], 0)
        self.assertEqual(push(m, 3.0, "stand")["covered_s"], 0)
        self.assertEqual(push(m, 3.25, "stale", paused=True)["covered_s"], 0)
        self.assertEqual(push(m, 3.5, "stand")["covered_s"], 0)

    def test_handoff_lock(self):
        s = MotionSession(kg=60)
        for i in range(18):
            r = s.push(i / 5, [dict(sample(0)[0], track_id=int(i >= 6))])
            if i == 5:
                prev = r["energy"]["gross_kcal"]
        self.assertTrue(r["energy"]["locked"])
        self.assertEqual(r["energy"]["gross_kcal"], prev)

    def test_member_binding(self):
        profile = dict(user_id=27, weight_kg=70)
        person = [dict(sample(0)[0], track_id=5, fresh=True)]
        a = MemberSession(5, profile)
        self.assertIsNone(a.push(0, person, profile)["energy"]["gross_kcal"])
        b = MemberSession(5, profile, weight_confirmed=True)
        for i in range(7):
            r = b.push(i / 4, person, profile)
        self.assertGreater(r["energy"]["gross_kcal"], 0)
        with self.assertRaises(RuntimeError):
            b.push(2, person, dict(profile, user_id=12))
        with self.assertRaises(RuntimeError):
            b.push(3, person, profile)

    def test_no_guest_or_default(self):
        with self.assertRaises(ValueError):
            MemberSession(8, dict(weight_kg=70))
        p = dict(user_id=2, weight_kg=69)
        s = MemberSession(8, p, weight_confirmed=True)
        r = s.push(0, [dict(sample(0)[0], track_id=8)], p)
        self.assertEqual(r["action"], "stale")

    def test_jack_assumption(self):
        a = replay(65)
        b = replay(65, vigorous_jacks=True)
        self.assertAlmostEqual(
            b["gross_kcal"] - a["gross_kcal"],
            a["by_action"]["jumping_jack"]["seconds"] * (7.5 - 3.8) * 65 / 3600,
        )

    def test_no_overlap(self):
        m = Meter(70)
        push(m, 0, "stand")
        push(m, 0.25, "stand")
        push(m, 0.50, "unknown")
        e = push(m, 0.75, "jumping_jack", start=0)
        self.assertEqual(e["delta_s"], 0.50)
        self.assertEqual(e["covered_s"], 0.75)
        self.assertEqual(e["uncredited_s"], 0)

    def test_pause_cancels_squat(self):
        s = MotionSession(kg=65)
        for i in range(21):
            r = s.push(i / 20, [] if i == 12 else sample(i / 20, "squat"))
        self.assertEqual(r["energy"]["by_action"]["squat"]["seconds"], 0)

    def test_rope_confirmation(self):
        for confirmed in (True, False):
            s = MotionSession("rope", 66, confirmed_rope=confirmed)
            for i in range(81):
                e = s.push(i / 20, scene(i / 20, "rope"))["energy"]
            if confirmed:
                self.assertGreater(e["by_action"]["bounce"]["seconds"], 0)
            else:
                self.assertNotIn("bounce", e["by_action"])

    def test_summary_matches_components(self):
        a = replay(65)
        self.assertAlmostEqual(a["elapsed_s"], a["covered_s"] + a["uncredited_s"])
        self.assertAlmostEqual(a["gross_kcal"] - a["active_kcal"], a["covered_s"] * 65 / 3600)
        self.assertAlmostEqual(
            a["gross_kcal"], sum(b["gross_kcal"] for b in a["by_action"].values())
        )

    def test_timestamps(self):
        m = Meter()
        push(m, 1, "stand")
        for t in (1, -1, math.nan):
            with self.assertRaises(ValueError):
                push(m, t, "stand")
