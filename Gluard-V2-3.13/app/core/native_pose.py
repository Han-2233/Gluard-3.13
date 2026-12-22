"""Native image coordinates until rendering. Keep tracker and identity inputs independent of preview sizes."""
from math import hypot
from .person_tracker import _iou


def for_preview(result, source_shape, display_shape):
    if source_shape[:2] == display_shape[:2]:
        return result
    h,w = display_shape[:2]
    sy,sx = h / source_shape[0], w / source_shape[1]
    persons = []
    for person in result["persons"]:
        x,y,width,height = person["bbox"]
        box = [round(x*sx), round(y*sy), max(1,round(width*sx)), max(1,round(height*sy))]
        keys = [dict(k, pixel_x=max(0,min(w-1,round(k["pixel_x"]*sx))),
                        pixel_y=max(0,min(h-1,round(k["pixel_y"]*sy))))
                for k in person.get("keypoints",())]
        persons.append(dict(person, bbox=box, keypoints=keys))
    return dict(result,persons=persons)


class Detail:
    """Allow one bounded, same-frame crop. Never create a track or transfer a label."""
    def __init__(self, edge, model_height=None):
        self.model_height = model_height or edge
        self.edge = edge
        self.last = float("-inf")
        self.tries = self.accepted = self.busy = self.unsafe = 0
        self.cursor = 0

    def refine(self, frame, rows, detect, now, elapsed):
        if not rows or now-self.last < .20:
            return rows
        # Reserve time for the second pass and downstream work at 15 fps.
        if elapsed > .029:
            self.busy += 1
            return rows
        height,width = frame.shape[:2]
        targets = []
        for i, row in enumerate(rows):
            x,y,w,h = row['bbox']
            kp = row['keypoints']
            if (row.get('crop_recovered') or min(w,h)<14 or len(kp)!=17
                    or min(kp[k]['vis'] for k in (5,6,11,12)) < .48):
                continue
            overlap = max((_iou(row['bbox'], other['bbox']) for other in rows if other is not row),default=0.)
            if overlap>.23:
                self.unsafe += 1
                continue
            weak = sum(kp[k]['vis'] < .55 for k in (9,10,15,16))
            if weak or (h*self.edge/width < 155 and h < .4*height) or overlap > .015:
                targets.append(i)
        if not targets:
            return rows
        index = targets[self.cursor%len(targets)]
        self.cursor += 1
        target = rows[index]
        x,y,w,h = target["bbox"]
        # Pad enough for extended hands and feet. Do not retry crops with negligible zoom.
        cw,ch = max(w*1.55,h*1.10),h*1.42
        if max(cw/width,ch/height) > .93:
            return rows
        x0,y0 = max(0,round(x+(w-cw)/2)),max(0,round(y+(h-ch)/2))
        x1,y1 = min(width,round(x+(w+cw)/2)),min(height,round(y+(h+ch)/2))
        self.tries += 1
        self.last = now
        candidates = []
        for other in detect(frame[y0:y1,x0:x1]):
            a,b,c,d = other["bbox"]
            box = [a+x0,b+y0,c,d]
            if _iou(target["bbox"],box) < .51 or other["conf"] < .50:
                continue
            if any(_iou(box,r["bbox"])>.24 for r in rows if r is not target):
                continue
            pts = other["keypoints"]
            if len(pts)!=17 or min(pts[k]["vis"] for k in (5,6,11,12))<.55:
                continue
            raw = target["keypoints"]
            def drift(j):
                return hypot(pts[j]["pixel_x"]+x0-raw[j]["pixel_x"],
                             pts[j]["pixel_y"]+y0-raw[j]["pixel_y"])
            if max(drift(k) for k in (5,6,11,12)) > .105*h:
                continue
            candidates.append(pts)
        if len(candidates)!=1:
            return rows
        pts = candidates[0]
        result = list(target["keypoints"])
        improved = 0
        for j in (7,8,9,10,13,14,15,16):
            src,old = pts[j], result[j]
            if src["vis"] < max(.62,old["vis"]+.085):
                continue
            px,py = src["pixel_x"]+x0,src["pixel_y"]+y0
            parent = result[j-2]
            if (old["vis"]>.35 and hypot(px-old["pixel_x"],py-old["pixel_y"]) > .17*h
                or parent["vis"]<.42 or hypot(px-parent["pixel_x"],py-parent["pixel_y"])>.46*h):
                continue
            # Keep both sensor and model-space coordinates consistent.
            gain = min(self.edge/width,self.model_height/height)
            pw = (self.edge-round(width*gain))//2
            ph = (self.model_height-round(height*gain))//2
            result[j] = dict(old, pixel_x=px, pixel_y=py, x=px*gain+pw,
                             y=py*gain+ph, vis=src["vis"])
            improved += 1
        if improved:
            self.accepted += 1
            rows=list(rows)
            rows[index]=dict(target,keypoints=result,refined_joints=improved)
        return rows

