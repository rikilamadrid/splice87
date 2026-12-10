"""Frame-bound numbered references for claims in narrated or character dialogue."""
from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class Citation:
    start_frame: int
    end_frame: int
    number: int


def _ceiling(value):
    return -(-value.numerator // value.denominator)


def compile_cues(claims, *, sample_rate, fps, frame_count):
    """Map start_sample and exclusive end_sample to frame timestamp intervals."""
    if type(sample_rate) is not int or sample_rate <= 0 or type(frame_count) is not int or frame_count <= 0:
        raise ValueError("A positive integer sample rate and frame count are required")
    rate = Fraction(str(fps))
    if rate <= 0:
        raise ValueError("A positive frame rate is required")
    cues = []
    for row in claims:
        start, end, number = (row[key] for key in ("start_sample", "end_sample", "number"))
        if any(type(value) is not int for value in (start, end, number)) or not (0 <= start < end and 1 <= number <= 999):
            raise ValueError("A claim needs a positive reference number and a non-empty sample interval")
        first = _ceiling(start * rate / sample_rate)
        last = _ceiling(end * rate / sample_rate)
        if not (first < last <= frame_count):
            raise ValueError("Citation cue falls outside the edit or contains no display frame")
        cues.append(Citation(first, last, number))
    cues.sort(key=lambda cue: cue.start_frame)
    if any(left.end_frame > right.start_frame for left, right in zip(cues, cues[1:])):
        raise ValueError("Reference cues overlap; resolve the lower-left collision in the edit")
    return tuple(cues)


class InlineReferences:
    """Render a title-safe lower-left badge in a 1600 by 900 design coordinate space."""

    def __init__(self, cues, *, fade_frames=3):
        if type(fade_frames) is not int or fade_frames < 1:
            raise ValueError("fade_frames must be a positive integer")
        self.cues = tuple(cues)
        self.starts = tuple(cue.start_frame for cue in self.cues)
        self.fade_frames = fade_frames

    def svg(self, frame):
        i = bisect_right(self.starts, frame) - 1
        if i < 0:
            return ""
        cue = self.cues[i]
        if frame >= cue.end_frame:
            return ""
        opacity = min(1.0, (frame - cue.start_frame + 1) / self.fade_frames,
                      (cue.end_frame - frame) / self.fade_frames)
        width = 70 + 18 * (len(str(cue.number)) - 1)
        return (
            f'<g id="cita-{cue.number}" opacity="{opacity:.3f}">'
            f'<rect x="76" y="790" width="{width}" height="54" rx="8" fill="#252036" fill-opacity=".92"/>'
            f'<text x="{76 + width / 2:g}" y="827" text-anchor="middle" fill="#fff3d4" '
            f'font-family="Helvetica, sans-serif" font-size="32" font-weight="700">[{cue.number}]</text></g>'
        )
