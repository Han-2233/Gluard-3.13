"""Filter duplicate crops; retry a recent, isolated missing body on the same frame."""
from math import hypot
from .person_tracker import _iou


def usable(rows, width, height):
    result = []
    for row in rows:
        x,y,w,h = row["bbox"]
        pts = row["keypoints"]
        if min(w,h) < 6 or len(pts) != 17:
            continue
        seen = sum(p["vis"] >= .45 for p in pts[5:])
        edge = min(x, width-x-w) <= .007*width or min(y,height-y-h) <= .007*height
        if seen < 4 or (edge and (seen < 7 or w < .115*h)):
            continue
        # A small, low-evidence duplicate of the upper body can look like
        # another person. Keep real children/occluded adults with leg evidence.
        if seen <= 6 and sum(p["vis"] >= .5 for p in pts[11:]) < 2:
            if any(H > 1.65*h and X <= x+w*.5 <= X+W and Y-.1*H <= y+h*.5 <= Y+H
                   and other["conf"] > row["conf"]
                   for other in rows for X,Y,W,H in [other["bbox"]]):
                continue
        result.append(row)
    return result


class Recovery:
    def __init__(self):
        self.reset()

    def reset(self):
        self.anchor = None
        self.group = None
        self.misses = 0
        self.retries = self.recovered = 0

    def infer(self, frame, detect, now):
        height,width = frame.shape[:2]
        rows = usable(detect(frame), width, height)
        if self.group:
            last, boxes, shape = self.group
            if shape != (width,height) or not 0 <= now-last <= .48:
                self.group = None
            elif len(rows) == len(boxes)-1 and rows:
                found = self._missing(frame, detect, boxes, rows)
                if found:
                    rows.append(found)
                else:
                    # While one member is missing, never retry a crop for the
                    # remaining person on top of the multi-person check.
                    self.anchor = None
                    return rows
            elif not rows:
                self.group = None
        if len(rows) > 1:
            self.group = (now, [tuple(r['bbox']) for r in rows], (width,height))
        if len(rows) == 1:
            self.anchor = (now, rows[0]["bbox"], width, height)
            self.misses = 0
        elif rows:
            self.anchor = None
        elif self.anchor:
            last, (x,y,w,h), W,H = self.anchor
            self.misses += 1
            if ((W,H)!=(width,height) or not 0 <= now-last <= .65 or
                    self.misses > 5 or x <= .02*width or x+w >= .98*width):
                self.anchor = None
                return []
            # Expand from the last measured box. Always remap back to sensor pixels.
            side = min(max(w,h)*1.62, max(width,height))
            left = max(0, min(int(width-side), round(x+(w-side)/2)))
            top = max(0, min(int(height-side), round(y+(h-side)/2)))
            crop = frame[top:top+round(side), left:left+round(side)]
            self.retries += 1
            candidates = usable(detect(crop), crop.shape[1], crop.shape[0])
            if len(candidates) != 1:
                return []
            row = candidates[0]
            a,b,c,d = row["bbox"]
            box = [a+left,b+top,c,d]
            if (_iou(box, (x,y,w,h)) < .28 or not .48 < d/h < 1.9
                    or hypot(box[0]+c/2-x-w/2, box[1]+d-y-h) > .4*max(w,h)
                    or sum(q["vis"] >= .5 for q in row["keypoints"][5:]) < 7):
                return []
            keys = [dict(k, pixel_x=k["pixel_x"]+left, pixel_y=k["pixel_y"]+top)
                    for k in row["keypoints"]]
            rows = [dict(row, bbox=box, keypoints=keys, crop_recovered=True)]
            self.anchor = (now, box, width, height)
            self.misses = 0
            self.recovered += 1
        return rows

    def _missing(self, frame, detect, boxes, rows):
        # Only retry a single unambiguous disappearance, never a merge.
        # This method emits a measurement. Tracking still decides ownership.
        height, width = frame.shape[:2]
        used = set()
        for row in rows:
            candidates = [i for i,b in enumerate(boxes) if _iou(row['bbox'],b) > .12]
            if len(candidates) != 1 or candidates[0] in used:
                return
            used.add(candidates[0])
        i, = set(range(len(boxes))) - used
        x,y,w,h = boxes[i]
        if (h < 48 or x <= .015*width or x+w >= .985*width
                or any(_iou(boxes[i],boxes[j]) > .02 for j in used)):
            return
        # Preserve floor and standing height even at the bottom of a squat.
        radius = max(.76*h, .84*w)
        left = max(0, round(x+w/2-radius))
        right = min(width, round(x+w/2+radius))
        top = max(0, round(y-.47*h))
        bottom = min(height, round(y+1.18*h))
        if right <= left or bottom <= top:
            return
        crop = frame[top:bottom,left:right]
        self.retries += 1
        matches = []
        for row in usable(detect(crop),right-left,bottom-top):
            a,b,c,d = row['bbox']
            box = [a+left,b+top,c,d]
            if not (.36*h <= d <= 1.90*h and _iou(box,boxes[i]) >= .23
                    and abs(box[0]+c/2-x-w/2) < .30*h
                    and abs(box[1]+d-y-h) < .23*h
                    and row['conf'] >= .45):
                continue
            if any(_iou(box,q['bbox']) > .025 for q in rows):
                continue
            keys = row['keypoints']
            if (sum(k['vis'] >= .5 for k in keys[5:]) < 8 or
                    min(keys[j]['vis'] for j in (5,6,11,12)) < .45):
                continue
            shifted = [dict(k,pixel_x=k['pixel_x']+left,pixel_y=k['pixel_y']+top) for k in keys]
            matches.append(dict(row,bbox=box,keypoints=shifted,crop_recovered=True))
        if len(matches) == 1:
            self.recovered += 1
            return matches[0]
