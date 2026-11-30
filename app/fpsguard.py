"""Frame-rate guard: each stream keeps its frame rate by lowering its own processing cost.

Once a second the stream reports how many frames arrived from the camera and how many were
processed. If processing falls below 90 % of what arrived (capped at the target fps) for 2 seconds,
the guard steps one quality level down; after 15 steady seconds at full speed it tries one level
up again, but not a level that just failed (that one waits 1, 2, 4 ... minutes, at most 10).

Levels, cheapest change first (a level that changes nothing for the user's settings is skipped):
  0  as chosen
  1  enhancer off              (the sharpening pass keeps the face crisp)
  2  full precision -> half    (same look; about twice as fast)
  3  pixel boost at most 2     (HD Live)
  4  pixel boost 1             (Standard)
"""
import time

MAX_LEVEL = 4
FP16 = {"inswapper_128": "inswapper_128_fp16"}


def quality_at(model_id, boost, enhancer_on, level, have_fp16=True):
    """-> (model id, boost, enhancer on) after `level` steps down."""
    if level >= 1:
        enhancer_on = False
    if level >= 2 and have_fp16:
        model_id = FP16.get(model_id, model_id)
    if level >= 3:
        boost = min(boost, 2)
    if level >= 4:
        boost = 1
    return model_id, boost, enhancer_on


class FpsGuard:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.level = 0
        self.bad = self.good = 0
        self.blocked_until = {}      # level -> time before which we don't climb back to it
        self.fails = {}              # level -> how often it failed (for the back-off)

    def update(self, rate_in, rate_out, target, same=lambda a, b: False):
        """Called about once a second. `same(a, b)` says levels a and b give the same work, so the
        guard skips levels that would change nothing. -> True when the level changed."""
        now = self.clock()
        want = min(rate_in, target)
        if want < 5:                                  # camera paused or the tab is waking up
            self.bad = self.good = 0
            return False
        ratio = rate_out / want
        if ratio < 0.9:
            self.bad, self.good = self.bad + 1, 0
        elif ratio >= 0.97:
            self.good, self.bad = self.good + 1, 0
        else:
            self.bad = self.good = 0

        if self.bad >= 2 and self.level < MAX_LEVEL:
            failed = self.level
            n = self.fails[failed] = self.fails.get(failed, 0) + 1
            self.blocked_until[failed] = now + min(600, 60 * 2 ** (n - 1))
            new = self.level + 1
            while new < MAX_LEVEL and same(new, self.level):
                new += 1
            if same(new, self.level):                 # nothing left to lower
                self.bad = 0
                return False
            self.level, self.bad, self.good = new, 0, 0
            return True

        if self.good >= 15 and self.level > 0:
            new = self.level - 1
            while new > 0 and same(new, self.level):
                new -= 1
            if now >= self.blocked_until.get(new, 0):
                self.level, self.good = new, 0
                return True
            self.good = 0
        return False


class NetRate:
    """Bitrate of the video the server sends back, steered by the delay the viewer's page measures.

    A Cloudflare tunnel (or any proxy) accepts every frame at once and queues it, so the server
    can't see a slow link from its own socket: the page reports how much its round trip has grown
    above the quietest recent one ("queue", ms). Grows past QUEUE_HIGH: 30 % less at once (at most
    every 1.5 s); below QUEUE_LOW for 3 reports: 15 % more, up to the user's setting. The frame rate
    stays; the picture gets a little softer while the link is busy."""
    QUEUE_HIGH, QUEUE_LOW = 150, 60          # ms
    START_MAX, FLOOR = 6_000_000, 1_000_000  # bit/s: never start above 6 Mbit/s, never go under 1

    def __init__(self, ceiling, clock=time.monotonic):
        self.clock = clock
        self.ceiling = max(self.FLOOR, int(ceiling))
        self.rate = min(self.ceiling, self.START_MAX)
        self.good = 0
        self.changed_at = -1e9

    def set_ceiling(self, ceiling):
        self.ceiling = max(self.FLOOR, int(ceiling))
        self.rate = min(self.rate, self.ceiling)

    def report(self, queue_ms):
        """One report from the page (about once a second). -> True when the rate changed."""
        now = self.clock()
        if queue_ms > self.QUEUE_HIGH:
            self.good = 0
            if now - self.changed_at >= 1.5 and self.rate > self.FLOOR:
                self.rate, self.changed_at = max(self.FLOOR, int(self.rate * 0.7)), now
                return True
            return False
        if queue_ms < self.QUEUE_LOW:
            self.good += 1
            if self.good >= 3 and self.rate < self.ceiling:
                self.rate, self.changed_at, self.good = min(self.ceiling, int(self.rate * 1.15)), now, 0
                return True
            return False
        self.good = 0
        return False
