"""Generate the publishable Cold Splice SVGs from the approved editable sources."""
import argparse
import json
from pathlib import Path
import xml.etree.ElementTree as ET

SVG = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG)
SOURCES = ("wordmark-dark.svg", "banner-dark.svg", "social-preview.svg", "symbol.svg")
TAGLINE = "Cut from a different frame."


def load(source):
    return ET.parse(source).getroot()


def save(path, root):
    path.write_text(ET.tostring(root, encoding="unicode") + "\n", encoding="utf-8")


def sizes(root, width, height):
    root.set("width", str(width))
    root.set("height", str(height))
    root.set("preserveAspectRatio", "xMidYMid slice")
    return root


def replace_colors(root, mapping):
    for element in root.iter():
        for key in ("fill", "stroke"):
            paint = element.get(key)
            if paint in mapping:
                element.set(key, mapping[paint])
    return root


def symbol_tile(source, color, size):
    mark = load(source)
    tile = ET.Element(f"{{{SVG}}}rect", {"width": "120", "height": "120", "fill": color})
    mark.insert(1, tile)
    return sizes(mark, size, size)


def build(directory):
    source_dir = directory / "source"
    tokens = json.loads((directory / "tokens.json").read_text(encoding="utf-8"))
    color = {key: token["value"] for key, token in tokens["color"].items()}
    assert tokens["name"] == "SPLICE87" and tokens["tagline"] == TAGLINE

    darkroom, paper = color["darkroom"], color["archive-paper"]
    light = {darkroom: paper, paper: darkroom, color["film-base"]: color["paper-shade"],
             color["safelight-lit"]: color["safelight"]}

    for name in SOURCES:
        image = load(source_dir / name)
        title = image.find(f"{{{SVG}}}title")
        if title is None or not title.text or "SPLICE87" not in title.text:
            raise ValueError(f"{name} requires an accessible SPLICE87 title")
        if name in {"banner-dark.svg", "social-preview.svg"}:
            sizes(image, 1280, 320 if name == "banner-dark.svg" else 640)
            if TAGLINE not in tuple(image.itertext()):
                raise ValueError(f"{name} requires the approved tagline")
        if name != "symbol.svg":
            save(directory / name, image)
        if name in {"wordmark-dark.svg", "banner-dark.svg"}:
            light_name = "wordmark.svg" if name == "wordmark-dark.svg" else "banner-light.svg"
            sample = replace_colors(image, light)
            save(directory / light_name, sample)
            save(source_dir / light_name, sample)

    mark = source_dir / "symbol.svg"
    save(directory / "symbol.svg", symbol_tile(mark, darkroom, 120))
    save(directory / "avatar.svg", symbol_tile(mark, darkroom, 1024))
    save(directory / "symbol-small.svg", symbol_tile(mark, darkroom, 24))
    on_paper = replace_colors(symbol_tile(mark, paper, 120), {paper: darkroom, color["safelight-lit"]: color["safelight"]})
    on_paper.find(f"{{{SVG}}}rect").set("fill", paper)
    save(directory / "symbol-light.svg", on_paper)
    for name in ("avatar.svg", "symbol-small.svg", "symbol-light.svg"):
        save(source_dir / name, load(directory / name))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="brand folder containing tokens.json and source/")
    build(parser.parse_args().directory)
