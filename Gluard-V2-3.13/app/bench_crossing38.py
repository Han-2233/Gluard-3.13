"""Deterministic, synthetic two-person stress replay; not an accuracy estimate."""
from collections import Counter
from random import Random
from core.person_tracker import PersonTracker
from core.crossing_tracker import CrossingTracker
from test_motion36 import pose


def trial(engine, seed, turn):
    rng = Random(seed)
    rate = rng.choice([8,10,12,15])
    step = rng.uniform(145,300)/rate
    n = round(300/step)
    hole = rng.choice([0,1,2])
    offset = rng.uniform(-5,5)
    t = 0.
    switches = paused = visible = 0
    for i in range(-n,n+1):
        t += rng.uniform(.85,1.15)/rate
        x = i*step + offset
        if turn:
            x = -abs(x)
        rows = []
        for j,sign in enumerate([1,-1]):
            row = pose(t, 315+round(sign*x+rng.uniform(-4,4)), "lateral" if j else "overhead")
            row["_shirt"] = tuple(c+rng.randint(-12,12) for c in
                                   ((30,40,205) if j==0 else (200,28,20)))
            rows.append(row)
        if abs(i)<=hole:
            rows = [pose(t,315)] if seed%2 else []
        elif i>-n:
            rng.shuffle(rows)
        if isinstance(engine,CrossingTracker):
            result = engine.update(rows,ts=t)
        else:
            result = engine.update(rows)
        if i==-n:
            ids = [q["track_id"] for q in result]
        if i<=hole:
            continue
        truth = [q for q in result if not q["age"] and not q.get("ambiguous")]
        current = {q["track_id"]:q["bbox"][0] for q in truth}
        if not all(k in current for k in ids):
            paused += 1
        else:
            visible += 1
            if (current[ids[0]]<current[ids[1]])!=turn:
                switches += 1
    final = ("lost" if not all(k in current for k in ids)
             else "swapped" if (current[ids[0]]<current[ids[1]])!=turn else "ok")
    return final, switches, paused, visible


if __name__=="__main__":
    for turn in (False,True):
        for kind in (PersonTracker,CrossingTracker):
            runs = [trial(kind(),k,turn) for k in range(100)]
            print("turn" if turn else "pass",kind.__name__,
                  Counter(r[0] for r in runs),
                  "frames wrong/held/both",*[sum(col) for col in list(zip(*runs))[1:]])
