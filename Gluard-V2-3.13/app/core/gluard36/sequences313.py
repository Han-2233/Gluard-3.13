"""Additional single-track evidence for automatic mode. No image or identity storage."""
from collections import deque
from math import dist
from statistics import median
from .daily import joint
from .engine import point, midpoint

ARM = {"arm_lift","lateral","front_lift","reach","overhead"}
STEP = {"march","knee","cross","side_knee"}


def cancel(r, phase):
    r.update(action="move",event=None,phase=phase)
    for key in ("cycle_start","cycle_end","upper","camera_cycle","swinging"):
        r.pop(key,None)


def complete(r,t,kind,start,phase):
    cancel(r,phase)
    r.update(action=kind,event=kind,cycle_start=start,cycle_end=t,
             quality="full",camera_cycle=True)


def span(points):
    return max(points)-min(points)


class PedalEvidence:
    """Side view: handlebars and seated torso remain fixed while legs cycle.
    Missing far ankle is common. Report duration only without full pedal loops."""
    def __init__(self):
        self.history=deque()
        self.grip_until=self.until=-10
        self.last=-10

    def feed(self,t,p,s,h,L):
        if t-self.last>.34:
            self.history.clear()
            self.until=-10
        wrists=[q for q in p[9:11] if q]
        knees=[q for q in p[13:15] if q]
        feet=[q for q in p[15:17] if q]
        if not wrists or not knees:
            return False
        w=min(wrists,key=lambda q:abs(q[1]-h[1]))
        dx=(w[0]-h[0])/L
        bent=any(a and a<137 for a in (
            joint(p[i],p[i+2],p[i+4]) for i in (11,12)))
        grip=(all((q[0]-h[0])*dx>0 and abs(q[0]-h[0])>.36*L for q in wrists)
              and .57<abs(dx)<1.85 and s[1]-.15*L<w[1]<h[1]+.38*L
              and (w[0]-s[0])*dx>.06*L and (h[1]-s[1])>.5*L)
        if grip and bent and len(wrists)==2:
            self.grip_until=t+.45
        if not (grip and .13<(s[0]-h[0])/L*(1 if dx>0 else -1)<.93):
            return False
        if self.history:
            old=self.history[-1]
            if dist(w,old[1])>.32*L or dist(h,old[2])>.45*L:
                self.history.clear()
                self.until=-10
        self.last=t
        self.history.append((t,w,h,min(q[1] for q in knees),max((q[1] for q in feet),default=None),
                             bent, s, len(wrists)==2))
        while self.history and t-self.history[0][0]>2.6:
            self.history.popleft()
        a=self.history
        if len(a)>=8 and t-a[0][0]>=1.0:
            steady=(max(dist(q[1],a[0][1]) for q in a)<.30*L
                    and max(dist(q[2],a[0][2]) for q in a)<.42*L
                    and max(dist(q[6],a[0][6]) for q in a)<.34*L)
            # Require repeated changes of direction, not just mounting.
            def turns(j,amplitude):
                samples=[(q[0],q[j]) for q in a if q[j] is not None]
                if len(samples)<6:return 0
                base,peak=samples[0]
                direction=count=0
                for ts,y in samples[1:]:
                    if direction*(y-peak)>0:
                        base,peak=ts,y
                    elif abs(y-peak)>amplitude*L and ts-base>=.09:
                        direction=1 if y>peak else -1
                        base,peak=ts,y
                        count+=1
                return count
            if (steady and sum(q[5] for q in a)>=3 and sum(q[7] for q in a)>=4
                and turns(3,.16)>=2 and turns(4,.23)>=2):
                self.until=t+.47
        return self.until>=t


class Pulse:
    """Require consecutive down-up-down pulses, corroborated by ankles and hands."""
    def __init__(self):
        self.bottom=self.apex=self.prev=None
        self.last=-10

    def feed(self,t,p,s,h,L):
        if t-self.last>.23:
            self.__init__()
        if not all(p[9:11]+p[15:17]):
            return
        f=midpoint(p[15],p[16])
        if not (h[1]-s[1]>.86*L and f[1]-h[1]>.93*L
                and abs(p[15][0]-p[16][0])<.62*L and abs(p[15][1]-p[16][1])<.23*L
                and all(s[1]+.28*L<q[1]<h[1]+.46*L for q in p[9:11])
                and abs(p[9][0]-p[10][0])>.56*L):
            return
        self.last=t
        y=.56*h[1]+.44*s[1]
        wrist=(p[9][1]+p[10][1])/2-s[1]
        row=(t,y,h[0],f[1],wrist,s[1],h[1],L)
        b=self.bottom
        if (not b or t-b[0]>.88 or abs(h[0]-b[2])>.39*L or not .85<L/b[7]<1.18):
            self.bottom=row
            self.apex=None
            return
        if not self.apex:
            if y>=b[1]:
                self.bottom=row
            elif b[1]-y>.081*L and b[5]-s[1]>.046*L and b[6]-h[1]>.046*L:
                self.apex=row
            return
        if y<self.apex[1]:
            self.apex=row
        a=self.apex
        if y-a[1]<.077*L or t-a[0]<.05:
            return
        self.bottom=row
        self.apex=None
        feet=(b[3]+f[1])/2-a[3]
        hand=span([b[4],a[4],wrist])
        if not (.18<=t-b[0]<=.85 and .08*L<b[1]-a[1]<.45*L
                and feet>.012*L and (hand>.078*L or feet>.09*L)):
            return
        prior=self.prev
        self.prev=(t,t-b[0])
        if prior and .19<t-prior[0]<.84 and t-prior[0]<2.5*prior[1]+.10:
            return b[0]


class WideStance:
    """One return per loaded side. Small pulses in a held stretch do not count."""
    def __init__(self):
        self.side=self.start=self.anchor=None
        self.hits=self.home=0
        self.last=-10

    def feed(self,t,p,s,h,L):
        if t-self.last>.3:
            self.__init__()
        if not all(p[11:17]) or h[1]-s[1]<.76*L:
            return
        a=[joint(p[i],p[i+2],p[i+4]) for i in (11,12)]
        if not all(a):return
        self.last=t
        feet=sorted(p[15:17])
        centre=midpoint(*feet)
        width=(feet[1][0]-feet[0][0])/L
        offset=(h[0]-centre[0])/L
        side=1 if offset>0 else -1
        if self.anchor and (t-self.start>7 or max(dist(u,v) for u,v in zip(self.anchor,feet))>.42*L):
            self.__init__()
            return
        if self.side:
            if (min(a)>153 and abs(offset)<.38) or (side!=self.side and abs(offset)>.18):
                self.home+=1
                if self.home>=2:
                    result=self.start if self.hits>=3 and .40<=t-self.start<=7 else None
                    self.__init__()
                    return result
            else:
                self.home=0
        loaded=p[15+a.index(min(a))]
        if (1.17<width<2.55 and abs(offset)>.18 and max(a)>149
                and min(a)<140 and max(a)-min(a)>20
                and (loaded[0]-centre[0])*side>0 and abs(feet[0][1]-feet[1][1])<.36*L):
            if not self.side:
                self.side,self.start,self.anchor=side,t,feet
            if self.side==side:
                self.hits+=1


class SupportReturn:
    """Use one visible arm and a fixed wrist/foot baseline in a side view."""
    def __init__(self):
        self.top=None
        self.last=-10
        self.bent=0
        self.depth=0.

    def feed(self,t,p,s,h,L):
        if t-self.last>.38:self.__init__()
        feet=[q for q in p[15:17] if q]
        arms=[(joint(p[j],p[j+2],p[j+4]),p[j+4]) for j in (5,6)
              if p[j+4] and p[j+2] and abs(p[j+4][0]-s[0])<.75*L]
        arms=[(a,w) for a,w in arms if a and w[1]>s[1]+.13*L]
        if not (arms and feet):return
        f=tuple(median(v) for v in zip(*feet))
        if not (abs(s[0]-f[0])>1.82*L and abs(s[1]-h[1])<.74*L
                and (s[0]-h[0])*(f[0]-h[0])<0):
            return
        knees=[a for a in [joint(p[j],p[j+2],p[j+4]) for j in (11,12)] if a]
        if not knees or max(knees)<143:return
        self.last=t
        high=any(a>146 and w[1]>s[1]+.79*L for a,w in arms)
        if self.top:
            at,b,g,scale=self.top
            if (t-at>4 or dist(f,g)>.43*scale or abs(s[0]-b[0])>.51*scale
                    or not .63<L/scale<1.52):
                self.__init__()
            else:
                drop=(s[1]-b[1])/scale
                if drop>.21 and min(a for a,w in arms)<143:
                    self.bent+=1
                    self.depth=max(self.depth,drop)
                if high and drop<.16 and t-at>.43 and self.bent>=2 and self.depth-drop>.21:
                    self.__init__()
                    self.top=(t,s,f,L)
                    self.last=t
                    return at
        if high and (not self.top or self.bent==0 and s[1]<=self.top[1][1]+.025*L):
            self.top=(t,s,f,L)


class FrontReturn:
    """When the torso is foreshortened, normalize by shoulder width instead.
    The hands must stay planted. A bottom needs visible legs behind the hands."""
    def __init__(self):
        self.top=None
        self.bottom=0
        self.last=-10

    def feed(self,t,p,s,h):
        if t-self.last>.55:self.__init__()
        if not all(p[5:11]):
            # With one planted hand temporarily hidden, only renew an already
            # established top. An incomplete arm cannot finish a repetition.
            if self.top and not self.bottom:
                at,origin,base,scale=self.top
                for j in (5,6):
                    if (p[j+2] and p[j+4] and dist(origin,s)<.25*scale
                            and abs(p[j+4][1]-base[1])<.20*scale
                            and (joint(p[j],p[j+2],p[j+4]) or 0)>135):
                        self.last=t
            return
        sw=dist(p[5],p[6])
        w=midpoint(p[9],p[10])
        if (sw<28 or abs(h[0]-s[0])>.64*sw or h[1]-s[1]>.38*sw
                or not .88*sw<dist(p[9],p[10])<3.5*sw or abs(w[0]-s[0])>.55*sw
                or abs(p[9][1]-p[10][1])>.60*sw):
            return
        angles=[joint(p[j],p[j+2],p[j+4]) or 0 for j in (5,6)]
        reach=(w[1]-s[1])/sw
        high=reach>.79 and max(angles)>130 and min(angles)>94
        if self.top:
            at,b,base,scale=self.top
            if (t-at<=4 and dist(base,w)>.43*scale and abs(s[0]-b[0])<.25*scale
                    and .76<sw/scale<1.36 and dist(p[9],p[10])<1.08*sw
                    and any(abs(q[1]-base[1])<.22*scale for q in p[9:11])):
                # A single projected wrist may slide inwards. Only preserve
                # the anchor; never accept this observation as a bottom.
                self.last=t
                return
            if (t-at>4 or dist(base,w)>.43*scale or not .58<sw/scale<1.84
                    or abs(s[0]-b[0])>.55*scale):
                self.__init__()
            elif (reach<.69 and min(angles)<125 and s[1]-b[1]>.31*scale
                    and all(p[15:17]) and max(p[15][1],p[16][1])<s[1]-.48*sw):
                self.bottom+=1
            elif high and self.bottom>=2 and s[1]-b[1]<.27*scale and t-at>.42:
                self.top=(t,s,w,sw)
                self.bottom=0
                self.last=t
                return at
        self.last=t
        if high and not self.bottom:
            self.top=(t,s,w,sw)


class JackReturn:
    """In a confirmed series, feet can close briefly before the hands reach rest."""
    def __init__(self):
        self.wide=None
        self.last=-10

    def feed(self,t,p,s,h,L,previous):
        if t-self.last>.26 or t-previous>1.32:self.wide=None
        if (not all(p[9:11]+p[15:17]) or h[1]-s[1]<.82*L
                or t-previous>1.32 or midpoint(p[15],p[16])[1]-h[1]<.90*L):
            return
        self.last=t
        feet=sorted([p[15][0],p[16][0]])
        width=feet[1]-feet[0]
        y=(midpoint(p[9],p[10])[1]-s[1])/L
        if width>.85*L and y<-.22:
            if not self.wide:
                self.wide=(t,feet,y,1)
            else:
                a,b,c,n=self.wide
                self.wide=(a,feet if width>b[1]-b[0] else b,min(c,y),n+1)
        elif self.wide:
            a,b,c,n=self.wide
            if width<.62*L and n>=2 and t-a>.14 and t-previous>.34 and y-c>.49:
                self.wide=None
                if min(feet[0]-b[0],b[1]-feet[1])>.065*L:
                    return previous


class Sequences:
    def __init__(self):
        self.ride=PedalEvidence()
        self.pulse=Pulse()
        self.wide=WideStance()
        self.support=SupportReturn()
        self.front=FrontReturn()
        self.jack=JackReturn()
        self.sweep=deque()
        self.recent={}
        self.last=-10

    def feed(self,t,rows,r):
        if r["action"] in ("paused","stale","multiple","handoff","gap","reacquire") or t-self.last>.55:
            self.__init__()
        if (len(rows)!=1 or not rows[0].get("fresh",True)
                or r["action"] in ("paused","stale","multiple","handoff","gap","reacquire")):
            return
        self.last=t
        p=[point(k) for k in rows[0]["keypoints"]]
        if len(p)!=17 or not all(p[i] for i in (5,6,11,12)):return
        s,h=midpoint(p[5],p[6]),midpoint(p[11],p[12])
        L=dist(s,h)
        front=self.front.feed(t,p,s,h)
        if front is not None and not r["event"] and r["action"] in (
                "bad_view","support","pushup","move","unknown","warmup"):
            complete(r,t,"pushup",front,"正面屈肘后撑起")
        if (self.front.top and self.front.last==t and all(p[5:11])
                and r["action"]=="bad_view" and not r["event"]):
            r.update(action="support",quality="upper",phase="正面支撑 · 等待完整屈伸")
        if L<21:
            if r["event"]=="pushup":
                self.recent["pushup"]=t
            return
        riding=self.ride.feed(t,p,s,h,L)
        self.sweep.append((t,h,dist(p[5],p[6])/L,L))
        while t-self.sweep[0][0]>1.12:self.sweep.popleft()
        if r["event"] in ARM and t-self.recent.get("jumping_jack",-10)<.31:
            cancel(r,"开合跳已计入")
        if r["event"] in ARM:
            travel=max(dist(h,u)/max(L,l) for _,u,_,l in self.sweep)
            widths=[w for _,_,w,_ in self.sweep]
            if travel>.46 and span(widths)>.26 and (min(widths)<.36 or
                    (not all(p[7:11]) and min(widths)<.42)):
                cancel(r,"移动转身，暂不计举臂")
        if r["event"]=="bike":
            self.recent["bike"]=t
            return
        if riding and (not r["event"] or r["event"] in STEP|ARM):
            cancel(r,"持续踩踏 · 仅确认时长")
            r.update(action="bike",quality="full",timed_bike=True)
            return
        if r["event"] in STEP and t<=self.ride.grip_until:
            cancel(r,"扶握器械，等待确认踩踏")
        if r["event"]=="burpee":return
        jack=self.jack.feed(t,p,s,h,L,self.recent.get("jumping_jack",-10))
        if jack is not None and (not r["event"] or r["event"] in ARM):
            complete(r,t,"jumping_jack",jack,"连续开合 · 双脚回收")
        if r["event"]=="jumping_jack":
            self.jack=JackReturn()
        push=self.support.feed(t,p,s,h,L)
        side=self.wide.feed(t,p,s,h,L)
        hop=self.pulse.feed(t,p,s,h,L)
        if r["event"]=="pushup":
            self.support=SupportReturn()
            if front is None:self.front=FrontReturn()
        if r["event"]=="side_lunge":
            self.wide=WideStance()
        if r["quality"]!="paused":
            for start,key,label in ((push,"pushup","侧撑屈肘后还原"),
                                    (side,"side_lunge","侧弓步回中"),
                                    (hop,"air","连续小跳落地")):
                if start is not None and start>=self.recent.get(key,-10)-.04 and (
                        not r["event"] or r["event"] in STEP):
                    complete(r,t,key,start,label)
                    break
        event=r["event"]
        if event:
            start=r.get("cycle_start")
            if (event in ("pushup","side_lunge","air","jumping_jack") and start is not None
                    and (start<self.recent.get(event,-10)-.09 or t-self.recent.get(event,-10)<.17)):
                cancel(r,"本周期已计入")
            else:
                self.recent[event]=t

