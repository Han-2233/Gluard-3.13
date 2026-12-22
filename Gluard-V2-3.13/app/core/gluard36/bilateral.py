"""Confirm paired overhead returns and distinguish simultaneous two-foot opening."""
from math import dist


class Bilateral:
    def __init__(self):
        self.reset()

    def reset(self):
        self.base = self.top = None

    def feed(self, t, keys):
        if len(keys) != 17:
            self.reset()
            return
        if self.base and (t-self.base[0] > 3.5 or t-self.last > .31):
            self.reset()
        if min(keys[i]["vis"] for i in (5,6,9,10,11,12,15,16)) < .42:
            return
        self.last = t
        p = [(k["pixel_x"], k["pixel_y"]) for k in keys]
        def mid(i):
            return tuple((a+b)/2 for a,b in zip(p[i],p[i+1]))
        shoulder,hip = mid(5),mid(11)
        span = dist(shoulder,hip)
        feet = sorted([p[15][0],p[16][0]])
        width = feet[1]-feet[0]
        if (span<24 or hip[1]-shoulder[1]<.78*span or mid(15)[1]-hip[1]<.92*span
                or abs(p[15][1]-p[16][1])>.49*span):
            self.reset()
            return
        height = [(shoulder[1]-p[j][1])/span for j in (9,10)]
        low = max(height)<-.40 and sum(height)<-1.03
        high = min(height)>.17 and sum(height)>.75
        if self.base:
            start,origin,L,stand = self.base
            if dist(hip,origin)>.48*L or not .73 < span/L < 1.33:
                self.reset()
            elif high:
                first,hits,widest = self.top or (t,0,feet)
                if width>widest[1]-widest[0]:
                    widest=feet
                self.top=(first,hits+1,widest)
            elif low and self.top:
                first,hits,widest=self.top
                self.reset()
                open_width=widest[1]-widest[0]
                closed=stand[1]-stand[0]
                self.base=(t,hip,span,feet)
                if hits<2 or t-first < .09 or t-start < .34:
                    return
                # Both shoes must move outwards and back, not a side step.
                if (open_width>=.71*L and open_width-max(closed,width)>.26*L
                        and min(stand[0]-widest[0],widest[1]-stand[1])>.055*L
                        and abs(sum(stand)-sum(feet))<.46*L and t-start<2.3):
                    return "jumping_jack",start
                if (abs(open_width-closed)<.18*L and abs(width-closed)<.18*L
                        and max(abs(a-b) for a,b in zip(stand,feet))<.19*L
                        and dist(hip,origin)<.20*L and t-start>=.52):
                    return "overhead",start
        if low and not self.top:
            self.base=(t,hip,span,feet)

