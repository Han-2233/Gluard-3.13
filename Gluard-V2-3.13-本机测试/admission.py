"""Keep short detector fragments separate from numbered participants."""
from dataclasses import dataclass


@dataclass
class Evidence:
    first: float
    last_good: float = None
    hits: int = 0
    missing: int = 0
    ambiguous: int = 0
    duration: float = 0.
    recovered: int = 0

    def observe(self, track, reading, t):
        if track.get("ambiguous"):
            self.ambiguous += 1
            self.last_good = None
        elif track["age"]:
            self.missing += 1
            self.last_good = None
        else:
            k = track["keypoints"]
            # Allow a close webcam crop. Both shoulders and at least two
            # other joints are sufficient even with no hips or feet in view.
            good = (track["conf"] >= .40 and len(k) == 17
                    and min(k[i]["vis"] for i in (5,6)) >= .45
                    and sum(q["vis"] >= .45 for q in k[5:]) >= 4)
            if good:
                if self.last_good is not None:
                    self.duration += min(.15, max(0., t - self.last_good))
                self.last_good = t
                self.hits += 1
            else:
                self.last_good = None
        self.recovered += int(bool(reading.get("event") and reading.get("brief_recovery")))
        return (any(reading["counts"].values()) or reading["energy"]["covered_s"] > 0
                or (self.hits >= 5 and self.duration >= .45 and self.last_good == t))

    def diagnostic(self, tid, key, t, reading):
        return (tid, key or "", round(self.first,3), round(t,3), self.hits,
                round(self.duration,3), self.missing, self.ambiguous, self.recovered,
                round(reading["energy"].get("extra_per_kg",0.),8) if not key else "")

