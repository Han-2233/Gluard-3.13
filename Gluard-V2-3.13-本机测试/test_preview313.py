"""Local offline regression checks. No actual cameras or member database."""
import csv
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import numpy as np

import preview313
from test_crossing38 import pipeline, pose
from group313 import GroupRecorder
from admission import Evidence
from session_faces import LocalFaces, ReturnCheck


def group():
    p = pipeline()
    p.pose_estimator = SimpleNamespace()
    return preview313.TestTracks(p)


def cycle(missing=(), paused=(), fps=30, crop=False, kind="lateral", lost=()):
    g = group()
    for i in range(2 * fps + 1):
        t = i/fps
        row = pose(t,kind=kind)
        if i in (fps,fps+1):
            for j in lost:
                row["keypoints"][j]["vis"] = .01
        if crop:
            for q in row["keypoints"][11:]:
                q["vis"] = .02
        packet = g.process(t, [] if i in missing else [row], i in paused, True)
    return packet["people"]["P01"], next(iter(packet["diagnostics"].values()))


class LocalTests(unittest.TestCase):
    def test_missing_during_raise_apex_and_return(self):
        for fps in (15,30):
            base,_ = cycle(fps=fps)
            self.assertEqual(base["counts"],dict(lateral=1))
            for i in (round(.70*fps),fps,round(1.22*fps)):
                with self.subTest(fps=fps,i=i):
                    r,d = cycle([i],fps=fps)
                    self.assertEqual(r["counts"],dict(lateral=1))
                    self.assertEqual(d[8],1)
                    self.assertAlmostEqual(r["energy"]["covered_s"],
                        base["energy"]["covered_s"]-2/fps, places=5)

    def test_upper_only_and_two_lost_frames(self):
        for kind in ("overhead","lateral"):
            r,d = cycle([29,30],crop=True,kind=kind)
            self.assertEqual(r["counts"],{kind:1})
            self.assertEqual(d[6],2)

    def test_partial_arm_occlusion_deducts_both_edges(self):
        for crop in (False,True):
            for kind in ("lateral","overhead"):
                base,_ = cycle(kind=kind,crop=crop)
                for lost in ((7,), (9,), (5,6), (7,8,9,10)):
                    with self.subTest(crop=crop,kind=kind,lost=lost):
                        r,d = cycle(kind=kind,crop=crop,lost=lost)
                        self.assertEqual(r["counts"],{kind:1})
                        self.assertEqual(d[8],1)
                        self.assertAlmostEqual(r["energy"]["covered_s"],
                            base["energy"]["covered_s"]-.1,places=5)

    def test_pause_or_long_gap_discards_unfinished_lift(self):
        for r,_ in (cycle(paused=[30]),cycle(range(28,34))):
            self.assertFalse(r["counts"])
            self.assertFalse(r["energy"]["covered_s"])

    def test_no_new_owner_on_flash(self):
        g = group()
        for i in range(32):
            r = g.process(i/30,[pose(0)] + ([pose(0,720)] if i<6 else []),False,True)
            if i<12:
                self.assertFalse(r["people"])
        self.assertEqual(list(r["people"]),["P01"])
        self.assertEqual(list(r["boxes"]),["P01"])

    def test_keep_short_credit_even_with_weak_visibility(self):
        obs = Evidence(0.)
        tr = dict(age=0,conf=.2,keypoints=[])
        for count,secs in ((1,0.),(0,.1)):
            self.assertTrue(obs.observe(tr,dict(counts={"x":count},energy={"covered_s":secs}),.1))

    def test_no_billing_during_overlap(self):
        g = group()
        for i in range(61):
            t = i/30
            rows = [pose(t,kind="lateral")]
            if 27 <= i <= 32:
                rows.append(pose(t,20))
            r = g.process(t, rows, False, True)
            if 27 <= i <= 32:
                self.assertTrue(r["uncertain"])
                self.assertFalse(r["boxes"])
        self.assertFalse(r["people"]["P01"]["counts"])

    def test_handoff_does_not_replace_old_ledger(self):
        g = group()
        for i in range(61):
            r = g.process(i/30,[pose(i/30)],False,True)
        old = r["people"]["P01"]["counts"]
        self.assertTrue(old)
        next(iter(g.p._analyzers.values())).workout.meter.locked=True
        for i in range(61,91):
            r = g.process(i/30,[pose(0)],False,True)
        self.assertEqual(list(r["boxes"]),["P02"])
        self.assertEqual(r["people"]["P01"]["counts"],old)
        self.assertFalse(r["people"]["P02"]["counts"])

    def test_repeated_face_evidence_rejoins_without_double_count(self):
        g = group()
        for i in range(99):
            t = i/15
            rows = []
            if i < 32 or i >= 53:
                row = pose(t if i<32 else t-53/15,kind="lateral")
                if i in (5,16,58,69):
                    row["_local_vector"] = np.array([0.,1.])
                rows = [row]
            r = g.process(t,rows,False,True)
        self.assertEqual(g.reunions,1)
        self.assertEqual(list(r["people"]),["P01"])
        self.assertEqual(r["people"]["P01"]["counts"],dict(lateral=2))

    def test_csv_weight_and_trace(self):
        with TemporaryDirectory() as folder:
            g = group()
            log = GroupRecorder(folder,"多人",SimpleNamespace(mass=lambda pid:(65.,False)))
            for i in range(61):
                rows = [] if i==30 else [pose(i/30,kind="lateral")]
                if i<7:
                    rows.append(pose(0,760))
                r = g.process(i/30,rows,False,True)
                log.add(r,None)
            log.add(r,None,True)
            self.assertFalse(log.error)
            with log.summary.open(encoding="utf-8-sig") as f:
                head,one = list(csv.reader(f))
            self.assertEqual(one[:3],["P01","","1"])
            self.assertAlmostEqual(float(one[7]),65*float(one[5]),delta=.00001)
            with next(Path(folder).glob("*跟踪诊断.csv")).open(encoding="utf-8-sig") as f:
                head,person,short = list(csv.reader(f))
            self.assertEqual(person[8],"1")
            self.assertEqual(short[1],"")
            self.assertEqual(len(person),len(head))


class ReturnTests(unittest.TestCase):
    def make(self):
        g = group()
        f = LocalFaces.__new__(LocalFaces)
        f.clock, f.failures = {}, 0
        f.extract = lambda frame,tr: frame
        g.p.pose_estimator.faces = f
        return g

    def test_short_first_appearance_no_second_public_id(self):
        for fps in (15,30):
            g = self.make()
            for i in range(fps*5):
                t = i/fps
                rows = [pose(0)] if t < .9 or t >= 2.4 else []
                r = g.process(t,rows,False,True,frame=np.array([1.,0.]))
                self.assertLessEqual(len(r["people"]),1)
            self.assertEqual(g.reunions,1)
            self.assertEqual(list(r["boxes"]),["P01"])

    def test_three_appearances_one_ledger(self):
        g = self.make()
        for i in range(151):
            t = i/15
            rows = [pose((i%60)/15,kind="lateral")] if i%60<=30 else []
            r = g.process(t,rows,False,True,frame=np.array([1.,0.]))
        self.assertEqual(g.reunions,2)
        self.assertEqual(list(r["people"]),["P01"])
        person = r["people"]["P01"]
        self.assertEqual(person["counts"],{"lateral":3})
        base,_ = cycle(fps=15)
        self.assertAlmostEqual(person["energy"]["active_kcal_per_kg"],
                               base["energy"]["active_kcal_per_kg"]*3)

    def test_different_entrant_same_position(self):
        g = self.make()
        for i in range(90):
            rows = [pose(0)] if i<24 or i>=50 else []
            vec = [1.,0.] if i<24 else [0.,1.]
            r = g.process(i/15,rows,False,True,frame=np.array(vec))
        self.assertEqual(list(r["boxes"]),["P02"])
        self.assertEqual(g.reunions,0)

    def test_same_instant_disallows_cross_link_after_exit(self):
        g = self.make()
        for i in range(70):
            rows = ([pose(0)] if i<26 else []) + [pose(0,720)]
            if i%2: rows.reverse()
            r = g.process(i/15,rows,False,True,frame=np.array([1.,0.]))
        self.assertEqual(len(r["people"]),2)
        self.assertEqual(g.reunions,0)
        self.assertFalse(r["options"])

    def test_ambiguous_match_cannot_be_applied(self):
        c=ReturnCheck()
        c.first[3]=5.
        c.last.update({1:1.,2:2.})
        c.samples={1:[np.array([1.,0.])]*2,2:[np.array([.98,.199])]*2}
        for t in (5.,5.4,5.8):
            self.assertIsNone(c.offer(3,np.array([1.,0.]),{3},t,{1,2}))
        self.assertFalse(c.votes)

    def test_one_vote_or_stale_command_insufficient(self):
        g = group()
        for i in range(90):
            rows = [pose(0)] if i<24 or i>=50 else []
            if i in (3,11,55):
                rows[0]["_local_vector"] = np.array([1.,0.])
            r = g.process(i/15,rows,False,True)
        self.assertEqual(list(r["boxes"]),["P02"])
        a,b,t = r["options"]["P02"]["P01"]
        g.requests.put((a,b,t-3.))
        r = g.process(6.,[pose(0)],False,True)
        self.assertEqual(g.reunions,0)
        g.requests.put((a,b,6.))
        r = g.process(6.1,[pose(0)],False,True)
        self.assertEqual(r["joined"],{"P02":"P01"})
        self.assertEqual(list(r["people"]),["P01"])

    def test_failure_on_one_crop_recovers(self):
        g = self.make()
        f = g.p.pose_estimator.faces
        def fail(frame,tr):
            raise ValueError()
        f.extract = fail
        for i in range(10):
            g.process(i/15,[pose(0)],False,True,frame=1)
        self.assertGreater(f.failures,0)
        f.extract = lambda frame,tr: np.array([1.,0.])
        for i in range(10,40):
            r=g.process(i/15,[pose(0)],False,True,frame=1)
        self.assertEqual(r["face_ready"],{"P01"})


class DelayedFaces(unittest.TestCase):
    def make(self):
        from session_faces import AsyncFaces
        from concurrent.futures import Future
        f=AsyncFaces.__new__(AsyncFaces)
        f.failures=0
        f.clock={}
        f.captured={}
        f.stale=False
        job=Future()
        f.job=(8,.2,job)
        f.prepare=lambda frame,row:None
        return f,job

    def test_delayed_result_cannot_follow_a_new_person(self):
        f,job=self.make()
        q=dict(track_id=8,confirmed=True,identity_safe=True,ambiguous=False,age=0)
        c=ReturnCheck()
        self.assertEqual(f.sample(None,[q],c,.3),{})
        f.sample(None,[dict(q,identity_safe=False,ambiguous=True)],c,.4)
        job.set_result(np.array([0.,1.]))
        self.assertEqual(f.sample(None,[q],c,.5),{})
        self.assertFalse(f.captured)

    def test_delayed_match_uses_capture_time(self):
        f,job=self.make()
        q=dict(track_id=8,confirmed=True,identity_safe=True,ambiguous=False,age=0)
        job.set_result(np.array([0.,1.]))
        self.assertIn(8,f.sample(None,[q],ReturnCheck(),1.2))
        self.assertEqual(f.captured,{8:.2})

    def test_late_calibration_changes_angle_without_identity_reset(self):
        g=group()
        level=SimpleNamespace(angle=0.,trials=15)
        g.p.pose_estimator.level=level
        for i in range(32):
            r=g.process(i/15,[pose(i/15)],False,True)
        old=r["people"]["P01"]["counts"]
        self.assertEqual(old,{"overhead":1})
        level.angle=.20
        for i in range(32,35):
            r=g.process(i/15,[pose(0)],False,True)
        self.assertEqual(r["people"]["P01"]["counts"],old)
        self.assertAlmostEqual(next(iter(g.p._analyzers.values())).pose.roll,.20)
        self.assertEqual(list(r["boxes"]),["P01"])


if __name__ == "__main__":
    unittest.main()

