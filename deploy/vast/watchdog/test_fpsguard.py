"""Frame-rate guard (app/fpsguard.py) on a simulated GPU: python deploy/vast/watchdog/test_fpsguard.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
from app.fpsguard import FpsGuard, NetRate, quality_at  # noqa: E402

# quality levels for the heaviest choice (Studio = full precision, boost 4, with enhancer)
STUDIO = ("inswapper_128", 4, True)
assert quality_at(*STUDIO, 0) == ("inswapper_128", 4, True)
assert quality_at(*STUDIO, 1) == ("inswapper_128", 4, False)            # enhancer off first
assert quality_at(*STUDIO, 2) == ("inswapper_128_fp16", 4, False)       # then half precision
assert quality_at(*STUDIO, 3) == ("inswapper_128_fp16", 2, False)       # then HD Live
assert quality_at(*STUDIO, 4) == ("inswapper_128_fp16", 1, False)       # then Standard
assert quality_at(*STUDIO, 2, have_fp16=False)[0] == "inswapper_128"


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def run(guard, capacity, seconds, clock, target=30, camera=30, choice=STUDIO):
    """capacity(level) = frames per second the GPU manages at that level. -> frames out per second"""
    same = lambda a, b: quality_at(*choice, a) == quality_at(*choice, b)  # noqa: E731
    out = []
    for _ in range(seconds):
        clock.t += 1
        done = min(camera, target, capacity(guard.level))
        guard.update(camera, done, target, same)
        out.append(done)
    return out


# Studio + enhancer manages 9 fps; without enhancer 14; half precision 24; HD Live 45
caps = {0: 9, 1: 14, 2: 24, 3: 45, 4: 80}
c = Clock()
g = FpsGuard(clock=c)
fps = run(g, lambda lv: caps[lv], 12, c)
assert g.level == 3 and fps[-1] == 30, (g.level, fps)           # steps down within ~6 s to a level that holds 30
assert fps.index(30) <= 7, fps
assert run(g, lambda lv: caps[lv], 120, c)[-1] == 30 and g.level == 3   # and stays there (no see-saw)

# the GPU frees up (another user leaves): it climbs back to the best level that still holds 30 fps
caps2 = {0: 18, 1: 33, 2: 60, 3: 90, 4: 120}
fps = run(g, lambda lv: caps2[lv], 600, c)
assert g.level == 1 and fps[-1] == 30, (g.level, fps[-20:])     # enhancer stays off: with it, only 18 fps

# a level that failed isn't retried at once: no oscillation between 0 and 1 above
changes = 0
prev = g.level
for _ in range(300):
    c.t += 1
    g.update(30, min(30, caps2[g.level]), 30, lambda a, b: quality_at(*STUDIO, a) == quality_at(*STUDIO, b))
    changes += g.level != prev
    prev = g.level
assert changes <= 2, changes

# a camera that only gives 15 fps (dim room) never triggers the guard
c2 = Clock()
g2 = FpsGuard(clock=c2)
run(g2, lambda lv: 100, 60, c2, camera=15)
assert g2.level == 0

# levels that change nothing are skipped (HD Live without enhancer: only "boost 1" is left)
c3 = Clock()
g3 = FpsGuard(clock=c3)
live = ("inswapper_128_fp16", 2, False)
run(g3, lambda lv: 10 if lv < 4 else 60, 4, c3, choice=live)
assert g3.level == 4, g3.level

# ---- NetRate: the returned video's bitrate follows the delay the page measures ----
t = [0.0]
nr = NetRate(12_000_000, clock=lambda: t[0])
assert nr.rate == 6_000_000                       # never starts above 6 Mbit/s
# a link that queues: cut at once, then at most every 1.5 s, never under 1 Mbit/s
rates = []
for i in range(30):
    t[0] += 1.0
    nr.report(2000)
    rates.append(nr.rate)
assert rates[0] == 4_200_000, rates[0]
assert rates[1] == 4_200_000 and rates[2] < 4_200_000      # 1 s later: no second cut yet; 2 s: cut
assert nr.rate == NetRate.FLOOR
# in-between delay: hold
r = nr.rate
for _ in range(5):
    t[0] += 1.0
    assert not nr.report(100)
assert nr.rate == r
# a clear link: 15 % more every 3 clear reports, up to the ceiling and no further
for _ in range(200):
    t[0] += 1.0
    nr.report(10)
assert nr.rate == 12_000_000
# the user lowers the setting: the rate follows at once
nr.set_ceiling(4_000_000)
assert nr.rate == 4_000_000 and nr.ceiling == 4_000_000
print("fps guard: all ok")
