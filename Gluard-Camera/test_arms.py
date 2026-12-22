import unittest

from energy import MotionSession
from samples import arm_example
from validation import trial


class ExtraTests(unittest.TestCase):
    def test_completed_cycles(self):
        for kind, mode in (("pushup", "auto"), ("curl", "curl")):
            for fps in (4, 10, 30):
                with self.subTest(kind=kind, fps=fps):
                    s = MotionSession(mode, kg=63)
                    events = []
                    for i in range(6 * fps + 1):
                        t = i / fps
                        r = s.push(t, arm_example(t / 2, kind))
                        if r["event"]:
                            self.assertTrue(0 <= r["cycle_start"] < r["cycle_end"] < t)
                            events.append(r["event"])
                    self.assertEqual(events, [kind] * 3)
                    e = r["energy"]
                    self.assertGreater(e["by_action"][kind]["active_kcal"], 0)
                    self.assertLessEqual(e["covered_s"], 6)

    def test_pause(self):
        for kind, mode in (("pushup", "auto"), ("curl", "curl")):
            s = MotionSession(mode, kg=63)
            for i in range(41):
                r = s.push(i / 20, [] if i == 20 else arm_example(i / 40, kind))
            self.assertEqual(r["counts"][kind], 0)

    def test_support_only(self):
        s = MotionSession()
        for i in range(31):
            r = s.push(i / 10, arm_example(0, "pushup"))
        self.assertEqual(r["action"], "support")
        self.assertEqual(r["energy"]["covered_s"], 0)

    def test_single_spike(self):
        for kind, mode in (("pushup", "auto"), ("curl", "curl")):
            s = MotionSession(mode)
            for i in range(21):
                r = s.push(i / 10, arm_example(0.5 if i == 10 else 0, kind))
            self.assertEqual(r["counts"][kind], 0)

    def test_reject_lookalikes(self):
        for kind in ("side_step", "feet_lift", "walk", "veiled"):
            for fps in (4, 15):
                self.assertEqual(trial(fps, 27, kind), (0, 0))

    def test_no_automatic_curl_calories(self):
        s = MotionSession(kg=65)
        for i in range(41):
            r = s.push(i / 20, arm_example(i / 40, "curl"))
        self.assertEqual(r["counts"]["curl"], 0)
        self.assertNotIn("curl", r["energy"]["by_action"])
