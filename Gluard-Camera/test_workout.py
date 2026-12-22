import unittest

from samples import arm_example, sample, scene
from workout import Workout


def point(x, y):
    return dict(pixel_x=x, pixel_y=y, vis=1.0)


def tuck():
    r = sample(0.5, "squat")
    for i in (9, 10):
        r[0]["keypoints"][i]["pixel_y"] = 312
    return r


def raised():
    r = sample(0)
    for p in r[0]["keypoints"]:
        p["pixel_y"] -= 25
    for i in (9, 10):
        r[0]["keypoints"][i]["pixel_y"] = 0
    return r


def plank():
    r = arm_example(0, "pushup")
    for i in (13, 14):
        r[0]["keypoints"][i]["pixel_y"] = 281
    return r


class LiveTests(unittest.TestCase):
    def test_burpee(self):
        w = Workout(70)
        for i, rows in enumerate([sample(0), tuck(), plank(), tuck(), raised(), sample(0)]):
            r = w.push(i * 0.3, rows)
        self.assertEqual(r["counts"], {"burpee": 1})
        self.assertAlmostEqual(r["energy"]["active_kcal"], 6.5 * 70 * 1.5 / 3600)

    def test_no_burpee_when_only_jumping(self):
        w = Workout(70)
        for i, rows in enumerate([sample(0), tuck(), tuck(), raised(), sample(0)]):
            r = w.push(i * 0.3, rows)
        self.assertNotIn("burpee", r["counts"])

    def test_plank(self):
        w = Workout(70)
        for i in range(41):
            r = w.push(i * 0.1, plank())
        self.assertEqual(r["action"], "plank")
        self.assertAlmostEqual(r["energy"]["covered_s"], 2.5)
        self.assertAlmostEqual(r["rate"], 2.1)

    def test_pause_stops_energy(self):
        w = Workout(70)
        for i in range(41):
            r = w.push(i * 0.1, plank())
        energy = r["energy"]["active_kcal"]
        for i in range(41, 81):
            r = w.push(i * 0.1, plank(), paused=True)
            self.assertEqual(r["rate"], 0)
            self.assertEqual(r["energy"]["active_kcal"], energy)
        self.assertEqual(w.push(8.1, plank())["energy"]["active_kcal"], energy)

    def test_still_zero(self):
        w = Workout(70)
        for i in range(310):
            r = w.push(i / 10, sample(0))
        self.assertEqual(r["rate"], 0)
        self.assertEqual(r["energy"]["covered_s"], 0)
        self.assertEqual(r["energy"]["active_kcal"], 0)

    def test_low_fps(self):
        for fps in (4, 5.71, 6.2, 15):
            w = Workout(70, "air")
            for i in range(int(10 * fps) + 1):
                t = i / fps
                r = w.push(t, scene(1 + t / 2, "rope"))
            self.assertEqual(r["counts"].get("air", 0), 10 if fps > 5 else 0)

    def test_no_equipment_assumption(self):
        w = Workout(70)
        for i in range(81):
            r = w.push(i / 20, scene(i / 20, "rope"))
        self.assertIn("air", r["counts"])
        self.assertNotIn("bounce", r["counts"])

    def test_no_merge(self):
        w = Workout(70)
        for i in range(20):
            r = w.push(i * 0.1, sample(0) * 2)
        self.assertEqual(r["action"], "multiple")
        self.assertEqual(r["energy"]["active_kcal"], 0)

    def test_demo(self):
        w = Workout()
        for i in range(560):
            r = w.push(i / 20, scene(i / 20))
        self.assertEqual(r["counts"], dict(reach=1, squat=2, pushup=2, jumping_jack=3))
        self.assertIsNone(r["energy"]["active_kcal"])

    def test_unfinished_rep(self):
        w = Workout(70)
        for i in range(21):
            r = w.push(i / 20, sample(min(0.5, i / 20), "squat"))
        self.assertEqual(r["energy"]["active_kcal"], 0)
