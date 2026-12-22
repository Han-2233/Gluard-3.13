import os, time

PID = 2930412
base = f"/proc/{PID}/task"

def snap():
    d = {}
    for t in os.listdir(base):
        try:
            with open(f"{base}/{t}/stat") as f:
                parts = f.read().split()
            ut = int(parts[13]); st = int(parts[14])
            with open(f"{base}/{t}/comm") as f:
                comm = f.read().strip()
            d[t] = (ut + st, comm)
        except Exception:
            pass
    return d

a = snap()
time.sleep(3)
b = snap()
res = []
for t in os.listdir(base):
    if t in a and t in b:
        delta = b[t][0] - a[t][0]
        if delta > 0:
            res.append((delta, t, b[t][1]))
res.sort(reverse=True)
print(f"PID {PID} 线程 CPU 采样(3s, 时钟滴答@100Hz), 取前15:")
for d, t, c in res[:15]:
    print(f"  tid={t} ticks={d}  ~{d/300*100:.1f}%cpu  comm={c}")
