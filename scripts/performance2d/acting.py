"""Acting layers that keep a character alive between and under its key poses.

Blinks with irregular, thought-driven timing; gaze that leads the head (saccade first, head after);
micro-saccades in long holds; breathing whose rate and depth drift; seeded weight shifts; listening
behaviour (look at the speaker, nod on their accents, an inhale before one's own line). Every generator is
seeded, so a take is reproducible, and none of them loops. Standard library only.
"""
import math
import random

from . import deform as D
from . import motion as M


class Rand:
    def __init__(self, seed):
        self.r = random.Random(seed)

    def gamma_gap(self, mean, lo, hi, shape=3.0):
        return max(lo, min(hi, self.r.gammavariate(shape, mean / shape)))

    def uniform(self, a, b):
        return self.r.uniform(a, b)

    def chance(self, p):
        return self.r.random() < p

    def choice(self, seq):
        return self.r.choice(seq)


def blink_times(duration, seed, mean_gap=3.4, extra=(), suppress=(), min_gap=0.7):
    """Irregular blink onsets: gamma-distributed gaps, occasional doubles, forced blinks at thought changes
    (``extra``) and none inside ``suppress`` spans (a wide-eyed surprise, a closed-eye remate)."""
    R = Rand(seed)
    t = R.uniform(0.4, mean_gap)
    out = []
    while t < duration:
        out.append(t)
        if R.chance(0.14):
            out.append(t + R.uniform(0.22, 0.32))      # double blink
        t += R.gamma_gap(mean_gap, 1.2, 7.5)
    out.extend(extra)
    out.sort()
    keep = []
    for b in out:
        if any(a <= b <= c for a, c in suppress):
            continue
        if keep and b - keep[-1] < 0.18:
            continue
        # a forced blink replaces a nearby random one
        if keep and b - keep[-1] < min_gap and b in extra:
            keep[-1] = b
            continue
        keep.append(b)
    return keep


def blink_curve(n, fps, times, close_frames=2, hold_frames=1, open_frames=3, depth=1.0):
    """Additive lid closure (0..1) for blinks drawn on ones: fast close, a held closed frame, slower open."""
    out = [0.0] * n
    for t in times:
        f0 = int(round(t * fps))
        seq = []
        for k in range(1, close_frames + 1):
            seq.append(k / float(close_frames))
        seq += [1.0] * hold_frames
        for k in range(1, open_frames + 1):
            seq.append(1.0 - M.ease(k / float(open_frames + 0.5)))
        for i, v in enumerate(seq):
            f = f0 + i
            if 0 <= f < n:
                out[f] = max(out[f], v * depth)
    return out


def breath(n, fps, seed, rate=0.24, depth=1.0):
    """Breathing phase in [-1, 1] whose rate and depth drift (no two breaths alike)."""
    out = []
    ph = Rand(seed).uniform(0, 6.28)
    for f in range(n):
        t = f / float(fps)
        r = rate * (1.0 + 0.28 * D.noise1(t * 0.13, seed))
        ph += 2 * math.pi * r / fps
        amp = depth * (0.75 + 0.35 * D.noise1(t * 0.21 + 9.0, seed + 3))
        out.append(math.sin(ph) * amp)
    return out


def drift(n, fps, seed, speed=0.18):
    """Slow smooth wander in [-1, 1] for moving holds."""
    return [D.noise1(f / float(fps) * speed, seed) for f in range(n)]


def weight_shift_keys(duration, seed, mean_gap=6.0, busy=()):
    """Seeded times and sides for weight shifts while idle (none inside busy spans)."""
    R = Rand(seed)
    t = R.uniform(1.5, mean_gap)
    side = R.choice((-1, 1))
    out = []
    while t < duration - 0.5:
        if not any(a - 0.4 <= t <= b + 0.4 for a, b in busy):
            out.append((t, side * R.uniform(0.6, 1.0)))
            side = -side if R.chance(0.75) else side
        t += R.gamma_gap(mean_gap, 3.0, 11.0)
    return out


def saccade_targets(duration, seed, holds, amp=0.18, mean_gap=1.1):
    """Micro eye darts inside long holds: [(t, dx, dy)] around the current gaze."""
    R = Rand(seed)
    out = []
    for a, b in holds:
        if b - a < 1.0:
            continue
        t = a + R.uniform(0.5, 0.9)
        while t < b - 0.3:
            out.append((t, R.uniform(-amp, amp), R.uniform(-amp * 0.6, amp * 0.6)))
            t += R.gamma_gap(mean_gap, 0.45, 2.4)
            if R.chance(0.45):
                out.append((t, 0.0, 0.0))       # back to the main target
                t += R.gamma_gap(mean_gap, 0.4, 2.0)
    return out


class Gaze:
    """Eyes lead, head follows. Feed look events; it keys eye channels on a snap and head channels later.

    ``head`` maps head channels to gains per unit of look (e.g. {"head.rot": 6.0}). Look values are
    normalised: x in [-1, 1] screen left/right, y in [-1, 1] up/down."""

    def __init__(self, char, eye_x, eye_y, head=None, head_delay=0.14, head_tempo="settle", eye_flip=False):
        self.c = char
        self.ex, self.ey = eye_x, eye_y
        self.head = head or {}
        self.delay = head_delay
        self.tempo = head_tempo
        self.flip = eye_flip
        self.events = []

    def look(self, t, x, y=0.0, head=True, blink=None, head_gain=1.0):
        self.events.append((t, x, y, head, head_gain))
        sx = -1.0 if self.flip else 1.0
        self.c.track(self.ex, 0.0, (9.0, 0.8)).key(t, x * sx, (9.0, 0.8))
        self.c.track(self.ey, 0.0, (9.0, 0.8)).key(t, y, (9.0, 0.8))
        if head:
            for ch, g in self.head.items():
                self.c.track(ch, 0.0, self.tempo).key(t + self.delay, x * g * head_gain if not isinstance(g, tuple) else (x * g[0] + y * g[1]) * head_gain,
                                                       self.tempo, anticipate=0.12)
        return self

    def dart(self, t, dx, dy):
        """A micro-saccade: eyes only, relative to the last look."""
        base = [e for e in self.events if e[0] <= t]
        bx, by = (base[-1][1], base[-1][2]) if base else (0.0, 0.0)
        sx = -1.0 if self.flip else 1.0
        self.c.track(self.ex).key(t, (bx + dx) * sx, (12.0, 0.9))
        self.c.track(self.ey).key(t, by + dy, (12.0, 0.9))


def listening_nods(syl_accents, seed, prob=0.45, amp=1.0, delay=(0.05, 0.16)):
    """Pick some of the speaker's accents for the listener to nod on, slightly late (listening, not miming)."""
    R = Rand(seed)
    out = []
    for s in syl_accents:
        if R.chance(prob):
            out.append((s.t + R.uniform(*delay), amp * R.uniform(0.6, 1.0)))
    return out


def speaking_spans(lines, who):
    return [(ln["start"], ln["end"]) for ln in lines if ln["who"] == who]


def holds_between(events, duration, min_len=1.0):
    ts = sorted([0.0] + list(events) + [duration])
    return [(a, b) for a, b in zip(ts, ts[1:]) if b - a >= min_len]
