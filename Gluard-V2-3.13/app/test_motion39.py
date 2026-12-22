"""Regression tests for live recovery, confirmed ownership and provisional energy."""
import unittest
import numpy as np
from test_crossing38 import pipeline
from test_motion36 import pose
from core.pose_recovery import usable, Recovery
from core.gluard36.motion39 import Flow


class Motion39(unittest.TestCase):
    def test_suppress_fragment_and_duplicate(self):
        d=pose(0)
        q=pose(0)
        q["bbox"]=[220,90,130,140]
        for key in q["keypoints"][9:]:
            key["vis"]=0
        q["conf"]=.42
        self.assertEqual(usable([d,q],1280,720),[d])
        edge=dict(d,bbox=[0,30,12,310])
        self.assertFalse(usable([edge],1280,720))

    def test_roi_requires_new_pixels_and_stops(self):
        f=np.zeros((720,1280,3),np.uint8)
        rec=Recovery()
        self.assertTrue(rec.infer(f,lambda im:[pose(0)],0))
        self.assertFalse(rec.infer(f,lambda im:[],.1))
        self.assertEqual(rec.retries,1)
        self.assertEqual(rec.recovered,0)
        self.assertFalse(rec.infer(f,lambda im:[],1.1))
        self.assertEqual(rec.retries,1)

    def test_reentry_by_member(self):
        p=pipeline()
        def feed(i, rows, uid):
            tracks=p.tracker.update(rows,ts=i/15)
            for tr in tracks:
                if not tr["age"]:
                    p.binder._bind_user(tr["track_id"],uid)
            return p.analyze_tracked(tracks,i/15)
        for i in range(34):
            r=feed(i,[pose(i/15)],1)
        old=r["persons"][0]
        for i in range(34,56):
            feed(i,[],1)
        for i in range(56,59):
            r=feed(i,[pose(0)],1)
        current=r["persons"][0]
        self.assertNotEqual(old["track_id"],current["track_id"])
        self.assertEqual(current["calories"],old["calories"])
        self.assertEqual(current["motion"]["counts"],{"overhead":1})
        self.assertAlmostEqual(r["room"]["total_calories"],old["calories"],places=5)
        self.assertEqual(sum(e.reps for e in p._entries.values()),1)
        other=feed(59,[pose(0)],2)["persons"][0]
        self.assertEqual(other["motion"]["counts"],{})
        self.assertEqual(other["calories"],0.)

    def test_no_duplicate_member_ownership(self):
        p=pipeline()
        for i in range(12):
            tracks=p.tracker.update([pose(0)]+([pose(0,600)] if i>3 else []))
            for tr in tracks:
                p.binder._bind_user(tr["track_id"],1)
            result=p.analyze_tracked(tracks,i/15)
            self.assertLessEqual(sum(q["user_id"]==1 for q in result["persons"]),1)

    def test_no_double_billing(self):
        f=Flow()
        e=dict(delta_s=0.,pending_s=0.)
        r=dict(event=None,quality="full")
        for i in range(11):
            f.rate=2.3
            f.record(i/10,r,e)
        self.assertGreater(e["extra_per_kg"],0.)
        f.record(1.1,dict(r,event="overhead",cycle_start=0),dict_e:=dict(e,delta_s=1.1))
        self.assertEqual(dict_e["extra_per_kg"],0.)
        f.record(1.2,dict(r,quality="paused"),e)
        self.assertEqual(e["extra_s"],0.)

    def test_event_label_outranks_concurrent_arm_hint(self):
        from core.gluard36.workout import Workout
        w=Workout()
        w.push(0.,[])
        r=w.finish(1.,[],dict(action="rotate",event="rotate",quality="full",
                               cycle_start=0.,phase="",upper="抬臂"))
        self.assertEqual(r["label"],"站姿转体")
        self.assertEqual(r["counts"],{"rotate":1})

    def test_idle_no_extra(self):
        p=pipeline()
        for i in range(70):
            r=p.analyze_tracked(p.tracker.update([pose(0)]),i/15)
        motion=r["persons"][0]["motion"]
        self.assertEqual(motion["extra_kcal_per_kg"],0.)
        self.assertEqual(motion["total_reps"],0)
