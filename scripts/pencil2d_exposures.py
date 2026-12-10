"""Pack approved bitmap replacement drawings as a self-contained Pencil2D project."""
import argparse
import json
from pathlib import Path
from shutil import copyfileobj
import struct
from tempfile import TemporaryDirectory
import wave
import xml.etree.ElementTree as ET
from zipfile import ZIP_STORED, ZipFile


PNG = b"\x89PNG\r\n\x1a\n"


def _asset(root, relative, suffix):
    item = Path(relative)
    if item.is_absolute() or ".." in item.parts or item.suffix.lower() != suffix:
        raise ValueError(f"Expected a relative {suffix} asset inside the exposure directory")
    path = (root / item).resolve(strict=True)
    if not path.is_file() or not path.is_relative_to(root):
        raise ValueError("An exposure asset escapes the source directory")
    return path


def _png_size(path):
    with path.open("rb") as stream:
        header = stream.read(24)
    if len(header) != 24 or not header.startswith(PNG) or header[12:16] != b"IHDR":
        raise ValueError(f"{path.name} is not a PNG image")
    return struct.unpack(">II", header[16:24])


def package(spec_path: Path, output: Path):
    root_path = spec_path.resolve(strict=True).parent
    spec = json.loads(spec_path.read_text())
    width, height, fps, frames = (spec[name] for name in ("width", "height", "fps", "frames"))
    if any(type(n) is not int or n <= 0 for n in (width, height, fps, frames)):
        raise ValueError("The camera, rate and frame count must be positive integers")
    items = spec["layers"]
    if not items or len({layer["name"] for layer in items}) != len(items):
        raise ValueError("The project needs uniquely named exposure layers")
    document = ET.Element("document")
    data = ET.SubElement(document, "projectdata")
    for tag, value in (("currentFrame", 1), ("currentLayer", len(items)), ("fps", fps),
                       ("isLoop", "false"), ("isRangedPlayback", "true"),
                       ("markInFrame", 1), ("markOutFrame", frames)):
        ET.SubElement(data, tag, value=str(value))
    ET.SubElement(data,"currentView",m11="1",m22="1",m21="0",m12="0",dx="0",dy="0")
    ET.SubElement(data,"currentColor",b="0",g="0",r="0",a="255")
    stage = ET.SubElement(document, "object")
    camera = ET.SubElement(stage, "layer", name="Camera", type="5", id="1",
                           visibility="1", width=str(width), height=str(height))
    for frame in sorted({1, frames}):
        ET.SubElement(camera, "camera", frame=str(frame), dx="0", dy="0", r="0", s="1")
    files = []
    for index, row in enumerate(items,2):
        layer = ET.SubElement(stage,"layer",name=row["name"],type="1",id=str(index),visibility="1")
        keys = [exposure["frame"] for exposure in row["exposures"]]
        if (not keys or keys[0] != 0 or any(type(n) is not int or not 0 <= n < frames for n in keys)
                or keys != sorted(set(keys))):
            raise ValueError(f"{row['name']} needs ordered zero-based frame holds beginning at zero")
        for exposure in row["exposures"]:
            image = _asset(root_path,exposure["asset"],".png")
            image_width,image_height = _png_size(image)
            x,y = exposure.get("x",0),exposure.get("y",0)
            if (type(x) is not int or type(y) is not int or x < 0 or y < 0
                    or image_width <= 0 or image_height <= 0 or x+image_width > width or y+image_height > height):
                raise ValueError(f"{image.name} exceeds the camera artboard")
            f = exposure["frame"]+1
            arc = f"{index:03d}.{f:03d}.png"
            ET.SubElement(layer,"image",src=arc,frame=str(f),topLeftX=str(x-width//2),
                          topLeftY=str(y-height//2),opacity="1")
            files.append((image,f"data/{arc}"))
    if "audio" in spec:
        path = _asset(root_path,spec["audio"],".wav")
        with wave.open(str(path),"rb") as audio:
            if audio.getframerate() <= 0 or audio.getnframes()*fps > frames*audio.getframerate():
                raise ValueError("Sound exceeds the marked exposure range")
        sound = ET.SubElement(stage,"layer",name="Sound",type="4",id=str(len(items)+2),visibility="1")
        ET.SubElement(sound,"sound",frame="1",name="Reference mix",src="reference.wav")
        files.append((path,"data/reference.wav"))
    ET.SubElement(document,"version").text = "0.7.2"
    ET.indent(document)
    xml = b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE PencilDocument>\n'+ET.tostring(document,encoding="utf-8")
    palette = b'<!DOCTYPE PencilPalette>\n<palette><Color red="0" green="0" blue="0" alpha="255" name="Black"/></palette>'
    with TemporaryDirectory(prefix=".pencil2d-", dir=output.parent) as scratch:
        prepared = Path(scratch) / "prepared.pclx"
        with ZipFile(prepared, "x", compression=ZIP_STORED) as target:
            target.writestr("main.xml", xml)
            target.writestr("data/palette.xml", palette)
            for file, name in files:
                target.write(file, name)
        with prepared.open("rb") as source:
            target = output.open("xb")
            try:
                with target:
                    copyfileobj(source, target)
            except BaseException:
                output.unlink()
                raise
    return len(files)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec",type=Path)
    parser.add_argument("output",type=Path)
    opts=parser.parse_args()
    print(f"{package(opts.spec,opts.output)} packed media files")
