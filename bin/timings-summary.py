#!/usr/bin/env python3
"""Experiment: summarise cargo --timings HTML reports (parallelism, serial tail, longest units)."""
import json, re, sys, glob, os

def arr(html, name):
    m = re.search(r"const %s\s*=\s*(\[.*?\]);\s*\n" % name, html, re.S)
    return json.loads(m.group(1)) if m else []

for path in sorted(glob.glob(sys.argv[1] + "/**/cargo-timing-*.html", recursive=True)):
    if os.path.basename(path) == "cargo-timing.html":
        continue
    html = open(path).read()
    units = arr(html, "UNIT_DATA")
    conc = arr(html, "CONCURRENCY_DATA")
    cpu = arr(html, "CPU_USAGE")
    m = re.search(r"<td>Max \(global\) concurrency:</td><td>([^<]*)", html)
    jobs = re.search(r"<td>Max concurrency:</td><td>([^<]*)", html)
    end = max((u["start"] + u["duration"] for u in units), default=0)
    print(f"== {path}")
    print(f"units={len(units)} wall={end:.0f}s jobs={jobs.group(1) if jobs else '?'} max={m.group(1) if m else '?'}")
    if conc:
        # time-weighted active units and time with <=1, <=2, <=4 active
        tot = 0; act = 0; low = {1: 0, 2: 0, 4: 0}
        for a, b in zip(conc, conc[1:]):
            dt = b["t"] - a["t"]; tot += dt; act += a["active"] * dt
            for k in low:
                if a["active"] <= k: low[k] += dt
        print(f"avg active units={act/tot:.1f}; time with <=1 active {low[1]:.0f}s, <=2 {low[2]:.0f}s, <=4 {low[4]:.0f}s of {tot:.0f}s")
    if cpu:
        tot = 0; s = 0
        for a, b in zip(cpu, cpu[1:]):
            dt = b[0] - a[0]; tot += dt; s += a[1] * dt
        print(f"avg CPU={s/tot:.0f}%")
        # CPU by tenth of the build
        tenths = []
        for i in range(10):
            lo, hi = end * i / 10, end * (i + 1) / 10
            pts = [c[1] for c in cpu if lo <= c[0] < hi]
            tenths.append(round(sum(pts) / len(pts)) if pts else None)
        print("CPU% by tenth:", tenths)
    top = sorted(units, key=lambda u: -u["duration"])[:12]
    print("longest units:", "; ".join(f"{u['name']} {u.get('target','').strip()} {u['duration']:.0f}s@{u['start']:.0f}" for u in top))
    tail = [u for u in units if u["start"] + u["duration"] > end * 0.8]
    tail.sort(key=lambda u: u["start"])
    print("last 20% (units still running):", "; ".join(f"{u['name']}{u.get('target','')} {u['start']:.0f}-{u['start']+u['duration']:.0f}" for u in tail[:25]))
