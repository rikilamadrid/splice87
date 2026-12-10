"""Verify an approved plate and register it without stretching or reframing."""
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
from pathlib import Path


@dataclass(frozen=True)
class Placement:
    x: Fraction
    y: Fraction
    width: Fraction
    height: Fraction

    def transform(self, source_width: int) -> str:
        """Map source-coordinate overlays to the exact same canvas placement."""
        return (f'translate({float(self.x):.12g} {float(self.y):.12g}) '
                f'scale({float(self.width / source_width):.12g})')


def contain(source_width: int, source_height: int, width: int, height: int) -> Placement:
    if any(type(n) is not int or n <= 0 for n in (source_width, source_height, width, height)):
        raise ValueError("Source and canvas sizes must be positive integers")
    ratio = min(Fraction(width, source_width), Fraction(height, source_height))
    target_w, target_h = source_width * ratio, source_height * ratio
    return Placement((width - target_w) / 2, (height - target_h) / 2, target_w, target_h)


def verified_plate(asset_root: Path, relative_path: str, expected_digest: str) -> bytes:
    root = asset_root.resolve(strict=True)
    rel = Path(relative_path)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError("Plate must be relative to the locked asset root")
    file = (root / rel).resolve(strict=True)
    if not file.is_relative_to(root) or not file.is_file():
        raise ValueError("Plate must be a file inside the locked asset root")
    data = file.read_bytes()
    if sha256(data).hexdigest() != expected_digest:
        raise ValueError("Plate bytes differ from the approved version")
    return data
