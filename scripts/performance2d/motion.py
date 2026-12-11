"""Timing: key poses driven through damped springs, anticipation, follow-through and exposure on twos.

Keys are targets, not interpolation endpoints. Each channel follows its targets as a damped spring whose
frequency and damping come from the key's *tempo*, so a snap overshoots and settles, a glide eases in and
out, and nothing moves linearly. A secondary part (a counterweight, feathers, a pad) follows the same
targets later and looser through ``Track.follow``. Standard library only.
"""
import math

# frequency (Hz) and damping ratio. Lower damping overshoots; higher frequency arrives sooner.
TEMPOS = {
    "snap": (4.2, 0.42),      # quick accent with a clear overshoot
    "pop": (5.5, 0.32),       # cartoon pop, bigger overshoot
    "settle": (2.6, 0.55),    # default acting move, small overshoot
    "glide": (1.5, 0.85),     # slow in / slow out
    "lazy": (0.9, 0.8),       # drifting secondary action
    "firm": (3.2, 0.8),       # decisive, almost no overshoot
    "drag": (1.8, 0.35),      # loose follow-through (feathers, counterweight)
    "cut": None,              # jump to the key on its frame (a camera cut, a held-cel substitution)
}


def tempo_params(tempo):
    """(frequency Hz, damping ratio); ``None`` for a cut. Springs stiffer than the integrator can hold are refused."""
    if isinstance(tempo, (tuple, list)):
        w, z = float(tempo[0]), float(tempo[1])
        if w > 12.0:
            raise ValueError("spring frequency %.1f Hz is too stiff to simulate; use the 'cut' tempo for a jump" % w)
        return w, z
    return TEMPOS[tempo]


class Track:
    """One animated channel. ``key`` sets a new target at a time (seconds) with a tempo."""

    def __init__(self, rest=0.0, tempo="settle"):
        self.rest = float(rest)
        self.tempo = tempo
        self.keys = []          # (t, value, tempo)

    def key(self, t, value, tempo=None, anticipate=0.0, lead=None):
        """Add a key. ``anticipate`` (0..1) inserts a counter-move of that fraction of the change ``lead``
        seconds earlier (default scales with the size of the change)."""
        tempo = tempo or self.tempo
        if anticipate:
            prev = self.target_at(t - 1e-6)
            delta = value - prev
            if lead is None:
                lead = 0.10 + min(0.18, abs(delta) * 0.004)
            self.keys.append((max(0.0, t - lead), prev - anticipate * delta, "firm"))
        self.keys.append((float(t), float(value), tempo))
        self.keys.sort(key=lambda k: k[0])
        return self

    def target_at(self, t):
        v = self.rest
        for kt, kv, _ in self.keys:
            if kt <= t:
                v = kv
            else:
                break
        return v

    def sample(self, fps, n, delay=0.0, tempo_scale=1.0, damping_scale=1.0, substeps=8):
        """Simulate the spring follower and return n values (one per output frame)."""
        dt = 1.0 / (fps * substeps)
        x = self.target_at(-delay)
        v = 0.0
        out = []
        ki = 0
        keys = self.keys
        target = self.rest
        w, z = tempo_params(self.tempo) or TEMPOS["settle"]
        # keys at or before start
        while ki < len(keys) and keys[ki][0] - (-delay) <= 0:
            target = keys[ki][1]
            w, z = tempo_params(keys[ki][2]) or (w, z)
            ki += 1
        x = target
        for f in range(n):
            for s in range(substeps):
                t = (f + s / float(substeps)) / fps - delay
                while ki < len(keys) and keys[ki][0] <= t:
                    target = keys[ki][1]
                    tp = tempo_params(keys[ki][2])
                    if tp is None:
                        x, v = target, 0.0
                    else:
                        w, z = tp
                    ki += 1
                om = 2 * math.pi * w * tempo_scale
                zz = z * damping_scale
                a = om * om * (target - x) - 2 * zz * om * v
                v += a * dt
                x += v * dt
            out.append(x)
        return out

    def follow(self, fps, n, delay=0.12, looseness=0.6):
        """A secondary part on the same keys: later, softer and more overshooting (follow-through)."""
        return self.sample(fps, n, delay=delay, tempo_scale=1.0 - 0.45 * looseness,
                           damping_scale=1.0 - 0.5 * looseness)


class StepTrack:
    """A discrete channel (drawing substitutions: viseme, hand shape, eyelid shape)."""

    def __init__(self, rest=None):
        self.rest = rest
        self.keys = []

    def key(self, t, value):
        self.keys.append((float(t), value))
        self.keys.sort(key=lambda k: k[0])
        return self

    def at(self, t):
        v = self.rest
        for kt, kv in self.keys:
            if kt <= t + 1e-9:
                v = kv
            else:
                break
        return v

    def sample(self, fps, n):
        return [self.at(f / float(fps)) for f in range(n)]


def spring_filter(values, fps, freq=2.0, zeta=0.5, delay=0.0, substeps=4):
    """Run a damped spring after an already-baked signal (secondary motion on top of everything the
    primary does, including procedural layers)."""
    n = len(values)
    if not n:
        return []
    d = int(round(delay * fps))
    src = [values[0]] * d + list(values[: n - d]) if d > 0 else list(values)
    x = src[0]
    v = 0.0
    om = 2 * math.pi * freq
    dt = 1.0 / (fps * substeps)
    out = []
    for f in range(n):
        for _ in range(substeps):
            a = om * om * (src[f] - x) - 2 * zeta * om * v
            v += a * dt
            x += v * dt
        out.append(x)
    return out


# ----------------------------------------------------------------------------- envelopes and pulses

def pulse(n, fps, t, amp, attack=0.06, decay=0.25):
    """Additive one-shot accent: fast rise, exponential-ish fall (a nod, a beat, a pupil flare)."""
    out = [0.0] * n
    f0 = int(round((t - attack) * fps))
    for f in range(max(0, f0), min(n, int(round((t + decay * 4) * fps)) + 1)):
        tt = f / float(fps) - t
        if tt < 0:
            u = 1.0 + tt / attack
            val = u * u * (3 - 2 * u) if u > 0 else 0.0
        else:
            val = math.exp(-tt / decay)
        out[f] = amp * val
    return out


def add(*arrs):
    n = max(len(a) for a in arrs)
    out = [0.0] * n
    for a in arrs:
        for i, v in enumerate(a):
            out[i] += v
    return out


def ease(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def overshoot(x, amount=1.70158):
    """Back-out ease for one-shot props (a drawing popping onto the board)."""
    x = max(0.0, min(1.0, x)) - 1.0
    return x * x * ((amount + 1) * x + amount) + 1.0


def spring_step(x, k=10.0, zeta=0.35):
    """Closed-form underdamped spring response 0 -> 1 for x in seconds (pops with settle)."""
    if x <= 0:
        return 0.0
    wd = k * math.sqrt(max(1e-6, 1 - zeta * zeta))
    return 1.0 - math.exp(-zeta * k * x) * (math.cos(wd * x) + zeta * k / wd * math.sin(wd * x))


# ----------------------------------------------------------------------------- exposure

def exposure(n, ones_mask=None, step=2):
    """Map each output frame to the frame whose drawing it shows: on twos by default (12 drawings/s at
    24 fps), on ones where ones_mask is true (fast action, blinks, contacts)."""
    out = []
    held = 0
    for f in range(n):
        if ones_mask and ones_mask[f]:
            held = f
        elif f % step == 0 or f - held >= step:
            held = f
        out.append(held)
    return out


def ones_from_speed(speeds, threshold, pad=1):
    """Frames whose motion is fast enough to deserve drawings on ones (padded a frame each side)."""
    n = len(speeds)
    mask = [False] * n
    for i, s in enumerate(speeds):
        if s >= threshold:
            for j in range(max(0, i - pad), min(n, i + pad + 1)):
                mask[j] = True
    return mask
