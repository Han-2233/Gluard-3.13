"""Estimate apparent vertical at the centre of a stationary wide-angle view.
Only keypoint geometry is corrected. RGB, detection and overlays stay aligned.
"""
import math
from statistics import median
import cv2
import numpy as np


def vertical_angle(frame, *, rgb=False):
    h,w = frame.shape[:2]
    if w < 480 or not 1.70 < w/h < 1.84:
        return None
    view = cv2.resize(frame,(960,540),interpolation=cv2.INTER_AREA)
    lines = cv2.createLineSegmentDetector().detect(cv2.cvtColor(view,cv2.COLOR_RGB2GRAY if rgb else cv2.COLOR_BGR2GRAY))[0]
    if lines is None:
        return None
    segments = []
    for x,y,u,v in lines.reshape(-1,4):
        if abs(v-y) < 55:
            continue
        angle = math.degrees(math.atan(float((x-u)/(v-y))))
        if abs(angle) < 30:
            segments.append(((x+u)/1920.,angle))
    # A tilted wall in perspective yields a family of verticals. Estimate
    # centre roll from long lines on BOTH sides, reject foreground clutter.
    left = [(x,a) for x,a in segments if x < .34]
    right = [(x,a) for x,a in segments if x > .66]
    if min(len(left),len(right)) < 4:
        return None
    slope = median((b-a)/(u-x) for x,a in left for u,b in right)
    if abs(slope) > 37:
        return None
    centre = median(a-(x-.5)*slope for x,a in segments)
    good = [(x,a) for x,a in segments if abs(a-centre-(x-.5)*slope) < 3.]
    if (len(good) < max(9,.52*len(segments)) or sum(x<.34 for x,_ in good)<3
            or sum(x>.66 for x,_ in good)<3 or abs(centre)>21):
        return None
    return float(centre)


class Level:
    def __init__(self):
        self.angle = None
        self.trials = 0
        self.samples = []

    def observe(self, frame, *, rgb=False):
        # Recheck the original view even after initial calibration. A corrupt
        # RTSP startup can produce several sharp but perfectly vertical edges.
        self.trials += 1
        cadence = 3 if self.trials <= 40 else (12 if self.angle is None else 43)
        if self.trials <= 3 or self.trials % cadence != 1:
            return self.angle
        sample = vertical_angle(frame, rgb=rgb)
        if sample is None:
            self.samples.clear()
            return self.angle
        self.samples = (self.samples + [sample])[-5:]
        n = 3 if self.angle is None else 4
        recent = self.samples[-n:]
        if len(recent)==n and max(recent)-min(recent)<=2.5:
            centre=median(recent)
            value=0. if abs(centre)<2 else math.radians(centre)
            # Hysteresis prevents an active cycle changing reference
            # for sub-degree compression noise.
            if self.angle is None or abs(self.angle-value)>math.radians(2.5):
                self.angle=value
        return self.angle
