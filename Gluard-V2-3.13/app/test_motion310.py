import unittest
from unittest.mock import patch
import numpy as np
from core.pose_estimator import PoseEstimator, _input_shape
from core.pose_recovery import Recovery
from core.gluard36.bilateral import Bilateral
from core.camera_level import Level
from test_motion36 import pose


class Upgrade(unittest.TestCase):
    def test_rectangular_model(self):
        m=PoseEstimator.__new__(PoseEstimator)
        m.img_size=960
        m.input_hw=_input_shape([1,3,544,960],960)
        blob,gain,pad=m._preprocess(np.zeros((720,1280,3),np.uint8))
        self.assertEqual((blob.shape,gain,pad),((1,3,544,960),.75,(0,2)))
        with self.assertRaises(ValueError):
            _input_shape([1,3,640,640],960)

    def test_consistent_roll(self):
        frame=np.zeros((540,960,3),np.uint8)
        level=Level()
        with patch("core.camera_level.vertical_angle",side_effect=[-14,12,12.5,11.8]):
            for i in range(13):
                level.observe(frame)
        self.assertAlmostEqual(np.degrees(level.angle),12)

    def test_recover_only_isolated_body(self):
        f=np.zeros((600,1680,3),np.uint8)
        rec=Recovery()
        one,two=pose(0),pose(0,800)
        rec.infer(f,lambda im:[one,two],0.)
        def separated(im):
            if im.shape==f.shape:
                return [one]
            # Prior centre 1120. Crop begins at 808.
            return [pose(0,-8)]
        out=rec.infer(f,separated,.1)
        self.assertEqual(len(out),2)
        self.assertTrue(out[1]["crop_recovered"])
        self.assertAlmostEqual(out[1]["bbox"][0],950,delta=1)
        self.assertEqual(len(rec.infer(f,lambda im:[one],.9)),1)

    def test_no_recovery_on_merge(self):
        f=np.zeros((600,1200,3),np.uint8)
        rec=Recovery()
        rec.infer(f,lambda im:[pose(0),pose(0,130)],0.)
        self.assertEqual(len(rec.infer(f,lambda im:[pose(0,65)],.1)),1)
        self.assertEqual(rec.retries,0)

    def test_open_vs_still(self):
        for width,expected in [(0,"overhead"),(32,"jumping_jack")]:
            detector=Bilateral()
            hits=[]
            for i in range(10):
                keys=pose(0)["keypoints"]
                if i in (2,3,4,5,6):
                    for j,d in ((9,-1),(10,1)):
                        keys[j]['pixel_y']=101
                        keys[j+6]['pixel_x']+=width*d
                event=detector.feed(i*.1,keys)
                if event:hits.append(event[0])
            self.assertEqual(hits,[expected])

