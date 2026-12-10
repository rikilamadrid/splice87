from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from spoken_citations import InlineReferences, compile_cues


class SpokenCitationTest(unittest.TestCase):
    def test_fractional_audio_boundaries_stay_inside_claim(self):
        claims = [dict(start_sample=48001, end_sample=52001, number=12)]
        cues = compile_cues(claims, sample_rate=48000, fps=24, frame_count=50)
        references = InlineReferences(cues)
        self.assertEqual(references.svg(24), "")
        self.assertIn("[12]", references.svg(25))
        self.assertIn("opacity=\"0.333\"", references.svg(26))
        self.assertEqual(references.svg(27), "")

    def test_adjacent_claims_on_fractional_video_rate(self):
        claims = [dict(start_sample=48000, end_sample=96000, number=1),
                  dict(start_sample=96000, end_sample=144000, number=2)]
        cues = compile_cues(claims, sample_rate=48000, fps="24000/1001", frame_count=100)
        references = InlineReferences(cues)
        self.assertIn("[1]", references.svg(47))
        self.assertIn("[2]", references.svg(48))
        self.assertEqual(references.svg(72), "")

    def test_reject_overlapping_badges_and_past_end(self):
        claims = [dict(start_sample=48000, end_sample=96000, number=1),
                  dict(start_sample=94000, end_sample=144000, number=2)]
        with self.assertRaisesRegex(ValueError, "overlap"):
            compile_cues(claims, sample_rate=48000, fps=24, frame_count=100)
        with self.assertRaisesRegex(ValueError, "outside"):
            compile_cues(claims[:1], sample_rate=48000, fps=24, frame_count=47)


if __name__ == "__main__":
    unittest.main()
