"""Gauge geometry for the pulse results page (a half circle, -100..+100: three arcs and a needle). The invented demo
data that lived here is gone: the builder, form and results now run on real rows. Pure, no data."""
import math


def gauge(score):
    cx, cy, r = 130, 130, 100

    def pt(v, rad=r):
        a = math.pi * (1 - (v + 100) / 200)
        return round(cx + rad * math.cos(a), 1), round(cy - rad * math.sin(a), 1)

    arcs = []
    for lo, hi, colour in ((-100, -33, "#e5484d"), (-33, 33, "#e9c13b"), (33, 100, "#2fa86a")):
        (x1, y1), (x2, y2) = pt(lo), pt(hi)
        arcs.append({"d": f"M{x1},{y1} A{r},{r} 0 0 1 {x2},{y2}", "colour": colour})
    nx, ny = pt(score, 72)
    return {"arcs": arcs, "nx": nx, "ny": ny, "cx": cx, "cy": cy}
