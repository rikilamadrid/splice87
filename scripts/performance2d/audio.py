"""Voice performance features: loudness envelope, pitch, brightness and syllable peaks.

Audio is decoded once through ffmpeg to 16 kHz mono so any WAV, AIFF or compressed take works. NumPy is
used when present for speed; otherwise a pure-Python path analyses at a coarser rate.
"""
import array
import importlib
import math
import subprocess

RATE = 16000


def decode(path, rate=RATE, start=None, duration=None):
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if start is not None:
        cmd += ["-ss", "%.3f" % start]
    if duration is not None:
        cmd += ["-t", "%.3f" % duration]
    cmd += ["-i", path, "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True, timeout=600).stdout
    a = array.array("h")
    a.frombytes(raw[: len(raw) // 2 * 2])
    return [v / 32768.0 for v in a]


class Features:
    """Per-hop (default 100 Hz) loudness 0..1, pitch in Hz (0 when unvoiced), and brightness 0..1."""

    def __init__(self, samples, rate=RATE, hop=0.01):
        self.rate = rate
        self.hop = hop
        self.samples = samples
        self.rms = []
        self.bright = []
        n = int(len(samples) / (rate * hop))
        h = int(rate * hop)
        win = h * 3
        try:
            np = importlib.import_module("numpy")
        except ImportError:
            np = None
        if np is not None:
            x = np.asarray(samples, dtype=np.float64)
            pad = np.concatenate([np.zeros(win), x, np.zeros(win)])
            idx = np.arange(n) * h + win
            frames = np.stack([pad[i - win // 2:i + win // 2] for i in idx]) if n else np.zeros((0, win))
            rms = np.sqrt((frames ** 2).mean(axis=1) + 1e-12)
            d = np.abs(np.diff(frames, axis=1)).mean(axis=1)
            a = np.abs(frames).mean(axis=1) + 1e-9
            self.rms = list(rms)
            self.bright = list(np.clip(d / a / 1.2, 0, 1))
            self.pitch = self._pitch_np(np, x, n, h)
        else:
            for i in range(n):
                s = max(0, i * h - win // 2)
                fr = samples[s:s + win]
                if not fr:
                    self.rms.append(0.0)
                    self.bright.append(0.0)
                    continue
                self.rms.append(math.sqrt(sum(v * v for v in fr) / len(fr)))
                d = sum(abs(fr[k + 1] - fr[k]) for k in range(len(fr) - 1)) / max(1, len(fr) - 1)
                a = sum(abs(v) for v in fr) / len(fr) + 1e-9
                self.bright.append(min(1.0, d / a / 1.2))
            self.pitch = self._pitch_py(samples, n, h)
        peak = sorted(self.rms)[int(len(self.rms) * 0.98)] if self.rms else 1.0
        peak = peak or 1.0
        floor = 0.02 * peak
        self.level = [max(0.0, min(1.0, (v - floor) / (peak - floor))) ** 0.6 for v in self.rms]

    def _pitch_np(self, np, x, n, h):
        w = int(self.rate * 0.04)
        lo, hi = int(self.rate / 500), int(self.rate / 75)
        out = []
        for i in range(n):
            s = i * h
            fr = x[s:s + w]
            if len(fr) < w or np.sqrt((fr ** 2).mean()) < 0.01:
                out.append(0.0)
                continue
            fr = fr - fr.mean()
            ac = np.correlate(fr, fr, "full")[w - 1:]
            if ac[0] <= 0:
                out.append(0.0)
                continue
            seg = ac[lo:hi]
            k = int(np.argmax(seg))
            out.append(self.rate / (lo + k) if seg[k] / ac[0] > 0.35 else 0.0)
        return out

    def _pitch_py(self, x, n, h):
        step = 2           # analyse every other hop at half rate
        sr = self.rate // 2
        w = int(sr * 0.04)
        lo, hi = int(sr / 500), int(sr / 75)
        out = []
        for i in range(n):
            if i % step:
                out.append(out[-1] if out else 0.0)
                continue
            s = i * h
            fr = x[s:s + 2 * w:2]
            if len(fr) < w:
                out.append(0.0)
                continue
            m = sum(fr) / len(fr)
            fr = [v - m for v in fr]
            e0 = sum(v * v for v in fr)
            if e0 / len(fr) < 1e-4:
                out.append(0.0)
                continue
            best, bl = 0.0, 0
            for lag in range(lo, hi):
                r = sum(fr[k] * fr[k + lag] for k in range(w - lag))
                if r > best:
                    best, bl = r, lag
            out.append(sr / bl if bl and best / e0 > 0.35 else 0.0)
        return out

    def index(self, t):
        return max(0, min(len(self.level) - 1, int(round(t / self.hop))))

    def level_at(self, t):
        return self.level[self.index(t)] if self.level else 0.0

    def window(self, t0, t1):
        return range(self.index(t0), self.index(t1) + 1)

    def peaks(self, t0, t1, min_gap=0.09, min_level=0.12):
        """Local maxima of the smoothed loudness inside [t0, t1] (syllable nuclei candidates)."""
        idx = list(self.window(t0, t1))
        sm = []
        for i in idx:
            a = self.level[max(0, i - 2):i + 3]
            sm.append(sum(a) / len(a))
        cands = []
        for k in range(1, len(sm) - 1):
            if sm[k] >= sm[k - 1] and sm[k] > sm[k + 1] and sm[k] >= min_level:
                cands.append((sm[k], idx[k] * self.hop))
        cands.sort(reverse=True)
        chosen = []
        for lv, t in cands:
            if all(abs(t - c[1]) >= min_gap for c in chosen):
                chosen.append((lv, t))
        return sorted(chosen, key=lambda c: c[1])

    def pitch_stats(self, t0, t1):
        v = [self.pitch[i] for i in self.window(t0, t1) if i < len(self.pitch) and self.pitch[i] > 0]
        if not v:
            return 0.0, 0.0
        v.sort()
        return v[len(v) // 2], v[int(len(v) * 0.9)]

    def onsets(self, t0, t1, thresh=0.15, min_silence=0.12):
        """Voiced spans in [t0, t1] separated by at least min_silence of quiet: (start, end)."""
        spans = []
        cur = None
        quiet = 0
        for i in self.window(t0, t1):
            on = self.level[i] > thresh
            t = i * self.hop
            if on:
                if cur is None:
                    cur = [t, t]
                cur[1] = t
                quiet = 0
            elif cur is not None:
                quiet += 1
                if quiet * self.hop >= min_silence:
                    spans.append(tuple(cur))
                    cur = None
        if cur is not None:
            spans.append(tuple(cur))
        return spans


def analyse(path, start=None, duration=None):
    return Features(decode(path, start=start, duration=duration))
