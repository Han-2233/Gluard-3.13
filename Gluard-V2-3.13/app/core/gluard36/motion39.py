"""Auxiliary standing cycles and a separate, provisional movement estimate."""
from collections import deque
from math import dist, hypot, atan2, pi
from statistics import median
from .bilateral import Bilateral


class Flow:
    def __init__(self):
        self.reset()
        self.extra = 0.
        self.extra_s = 0.
        self.open = deque()

    def reset(self):
        self.paired = Bilateral()
        self.front = self.jack = self.closed = None
        self.last = self.prev = self.home = self.turn = self.lift = None
        self.down = self.fold = self.last_ev = None
        self.motion = deque()
        self.angles = []
        self.rate = 0.
        self.previous_active = None
        self.swing = deque()

    def measure(self, t, rows, r):
        self.rate = 0.
        if r["action"] in ("paused","handoff","gap","multiple","stale","reacquire"):
            self.reset()
            return
        if not rows:
            self.paired.reset()
            self.prev = self.previous_active = None
            self.motion.clear()
            return
        keys = rows[0].get("camera_points", rows[0]["keypoints"])
        if len(keys) != 17:
            return
        if self.last is not None and t-self.last > .55:
            self.reset()
        self.last = t
        p = [(k['pixel_x'],k['pixel_y']) for k in keys]
        def seen(*ids, minimum=.5):
            return all(keys[i]['vis'] >= minimum for i in ids)
        def mid(i):
            return tuple((a+b)/2 for a,b in zip(p[i],p[i+1]))
        if not seen(5,6,11,12):
            self.prev = self.previous_active = None
            return
        sx,sy = mid(5)
        hx,hy = mid(11)
        wx,wy = mid(9)
        ax,ay = mid(15)
        L = max(24.,dist(mid(5),mid(11)))
        torso = hy-sy
        sw = abs(p[5][0]-p[6][0])
        hands = seen(9,10,minimum=.44)
        feet = seen(15,16,minimum=.43)
        stance = abs(p[15][0]-p[16][0])
        upright = torso > .78*L and feet and ay-hy > 1.02*L
        # Estimate motion relative to the hips. Camera translation alone
        # cannot contribute. At least two moving joints in repeated samples.
        joints = {i:(p[i][0]-hx,p[i][1]-hy) for i in (5,6,7,8,9,10,13,14,15,16) if seen(i)}
        if self.prev and .025 < t-self.prev[0] <= .30 and r["quality"] != "paused":
            old,scale = self.prev[1:]
            speeds = sorted((dist(joints[i],old[i]) / max(scale,L) / (t-self.prev[0])
                             for i in joints.keys() & old.keys()),reverse=True)
            if len(speeds)>=5 and .76 < L/scale < 1.30 and speeds[1] < 10:
                self.motion.append((t,speeds[1]))
        self.prev = (t,joints,L)
        while self.motion and t-self.motion[0][0] > .5:
            self.motion.popleft()
        if len(self.motion)>=3 and self.motion[-1][0]==t and self.motion[0][0]<=t-.15:
            speed = median(s for _,s in self.motion)
            if speed > .68:
                self.rate = 2.8 if speed>1.7 else 2.3
        # Raw box height and ankle support stay useful when the front view
        # foreshortens the torso at the bottom of a forward fold.
        x,y,u,v = rows[0]['bbox']
        H = v-y
        event = None
        if self.home:
            t0,base,ox,oy,oh,foot = self.home
            if t-t0>6.5 or abs(hx-ox)>.66*base or abs(v-foot)>.44*base:
                self.home = self.fold = None
            elif (hands and feet and H < .79*oh and torso < .66*base
                  and hy-oy < .38*base and ay-hy > .77*base
                  and max(abs(p[i][1]-ay) for i in (9,10)) < .73*base):
                self.fold = (self.fold or 0)+1
            elif self.fold and self.fold>=2 and upright and H>.89*oh and torso>.82*base:
                if .65 < t-t0 < 6.5 and abs(hy-oy)<.34*base:
                    event = ("hinge",t0)
                self.fold = self.home = None
        if (upright and hands and hy-.30*L<wy<hy+.28*L and sw>.45*L and not self.fold
                and (not self.home or H>.90*self.home[4] or t-self.home[0]>1.2)) :
            self.home = (t,L,hx,hy,H,v)
        if self.fold and self.fold>=2:
            self.lift = self.turn = self.down = None
        # A turn compresses the projected shoulder span and moves at least
        # one visible hand laterally. Require a return to front with stable hips.
        if self.turn:
            t0,ox,oy,base,hits = self.turn
            if t-t0>2.4 or dist((hx,hy),(ox,oy))>.41*base or not upright:
                self.turn = None
            elif sw>.48*base and hands and wy>sy-.28*base:
                if hits>=3 and t-t0>=.37 and wy<hy-.12*base and abs(hy-oy)<.22*base:
                    event = ("rotate", t0)
                self.turn = None
            elif sw<.4*base:
                self.turn=(t0,ox,oy,base,hits+1)
        if upright and sw>.50*L and hands and wy>=sy-.18*L:
            self.front=(t,hx,hy,L)
        front=getattr(self,"front",None)
        if (front and not self.turn and upright and t-front[0]<.65
                and dist((hx,hy),front[1:3])<.32*L and sw<.36*L
                and abs(wx-sx)>.28*L and sy-.3*L<wy<hy-.27*L
                and max(keys[i]["vis"] for i in (9,10))>.55):
            self.turn=(*front,1)
        # Continuous bilateral arm arcs. Use a low point, sustained apex and
        # return. A jump or translated body invalidates the stationary lift.
        if self.down and (t-self.down[0]>4. or dist((hx,hy),self.down[1:3])>.46*self.down[3]):
            self.down = self.lift = None
            self.angles.clear()
        if upright and hands:
            low = wy>hy-.42*L and min(p[9][1],p[10][1])>sy+.33*L
            if self.down:
                t0,ox,oy,base,width = self.down
                if stance > width+.38*base or abs(hy-oy)>.33*base:
                    self.down = self.lift = None
                    self.angles.clear()
                else:
                    if dist(p[5],p[9])>.53*L and dist(p[6],p[10])>.53*L:
                        self.angles.append(atan2(p[9][1]-sy,p[9][0]-sx))
                    if wy < sy-.27*base and max(p[9][1],p[10][1])<sy+.10*base:
                        self.lift=(self.lift or 0)+1
                    if low and self.lift and t-t0>.48 and self.lift>=2:
                        arc=sum((b-a+pi)%(2*pi)-pi for a,b in zip(self.angles,self.angles[1:]))
                        event=("arm_circle" if abs(arc)>5.25 else "overhead",t0)
            if low:
                self.down=(t,hx,hy,L,stance)
                self.lift=None
                self.angles.clear()
        # A rapid second jack may have a missed apex. Require a recently
        # completed jack, two wide-foot samples, high wrists and re-closure.
        if (self.last_ev and self.last_ev[0]=="jumping_jack" and t-self.last_ev[1]<1.45
                and feet and hands and upright):
            if self.closed:
                start, width, base, center = self.closed
                if self.jack is None and t-start<.28 and wy>sy+.46*base:
                    width=min(stance,width)
                    self.closed=(start,width,base,center)
                if stance>width+.28*base and abs(hx-center)<.31*base:
                    hits, high, widest = self.jack or (0, False, 0)
                    self.jack=(hits+1, high or wy<sy-.30*base, max(widest,stance))
                elif (self.jack and self.jack[0]>=2 and self.jack[1] and wy>sy+.51*base
                      and stance<self.jack[2]-.22*base and .38<t-start<1.35):
                    event=("jumping_jack",start)
        paired = self.paired.feed(t, keys) if r["quality"] != "paused" else None
        if r["quality"] == "paused":
            self.paired.reset()
        if (paired and (not self.last_ev or paired[1] >= self.last_ev[1])
                and r.get("event") in (None,"arm_lift","lateral","overhead","front_lift")
                and r["action"] not in ("burpee","air","squat","sumo","pushup","situp","bike","plank")):
            kind,begin=paired
            if kind=="jumping_jack" or not event:
                event=paired
                r.update(action=kind,event=kind,cycle_start=begin,cycle_end=t,
                         quality="full",phase="双脚合拢" if kind=="jumping_jack" else "双臂回落",
                         camera_cycle=True)
        # The core and raw-camera branches can close the same arc on
        # adjacent frames. A return cannot finish two repetitions.
        paired_names = ("jumping_jack","overhead","arm_lift","lateral","front_lift")
        if (self.last_ev and self.last_ev[0] in paired_names and t-self.last_ev[1] < .30
                and ("jumping_jack" in (self.last_ev[0],r.get("event")) or
                     event and event[0]=="jumping_jack")):
            if r.get("event") in paired_names:
                r.update(event=None, action="move", phase="已确认回落")
            if event and event[0] in paired_names:
                event=None
        if (self.last_ev and self.last_ev[0]=="rotate" and t-self.last_ev[1]<.45
                and r["event"] in ("arm_lift","front_lift","reach","rotate")):
            r.update(event=None, action="move", phase="转体还原")
        if r["event"]:
            if self.lift and self.lift>=2 and r["event"]=="lateral" and wy>sy+.32*L:
                event=("overhead", self.down[0])
            if event and event[0]=='overhead'  and r['event'] in ('lateral','arm_lift','front_lift'):
                r.update(action='overhead',event='overhead',cycle_start=event[1])
            self.last_ev=(r['event'],t)
            self.lift = self.turn = self.fold = self.down = None
            self.angles.clear()
        elif (event and (not self.last_ev or event[1]>=self.last_ev[1]-.08)
                and r['quality']!='paused' and r['action'] not in ('jumping_jack','burpee','pushup','situp')):
            name,start=event
            r.update(action=name,event=name,cycle_start=start,cycle_end=t,
                     phase='回到起始姿势',camera_cycle=True)
            self.last_ev=(name,t)
            self.lift=self.down=self.turn=None
        if r['event']:
            self.closed=(t,stance,L,hx) if r['event']=='jumping_jack' else None
            self.jack=None
            self.swing.clear()
        elif upright and hands and self.rate and r['action'] in ('unknown','move','arm_raise','both_arms'):
            self.swing.append((t,(wy-sy)/L,(wx-sx)/L))
            while self.swing and t-self.swing[0][0]>1.2:
                self.swing.popleft()
            if len(self.swing)>=4 and any(max(z)-min(z)>.60 for z in list(zip(*self.swing))[1:]):
                r['phase']='连续摆臂 · 活动估算'
                r['swinging']=True

    def record(self, t, r, e):
        # Keep a reversible window. A standard action takes precedence over
        # every generic sample it covers. Estimates never enter the MET ledger.
        if r["quality"]=="paused":
            self.rate=0.
        if self.previous_active is not None and self.rate and 0<t-self.previous_active<=.30:
            self.open.append((self.previous_active,t,self.rate))
        self.previous_active=t if self.rate else None
        if e["delta_s"]>0 or r["event"]:
            start = r.get("cycle_start") if r["event"] else None
            if start is None:
                start=t-e["delta_s"]
            self.open=deque(row for row in self.open if row[1]<=start)
        while self.open and self.open[0][1]<t-12:
            a,b,met=self.open.popleft()
            self.extra+=(b-a)*(met-1)/3600
            self.extra_s+=b-a
        cutoff=t-e["pending_s"]
        windows=[row for row in self.open if row[1]<=cutoff]
        e["extra_per_kg"]=self.extra+sum((b-a)*(met-1)/3600 for a,b,met in windows)
        e["extra_s"]=self.extra_s+sum(b-a for a,b,_ in windows)
        e["extra_rate"]=self.rate if not e["delta_s"] and not e["pending_s"] else 0.
