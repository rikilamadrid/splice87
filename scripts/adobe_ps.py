#!/usr/bin/env python3
"""Build bounded, editable Photoshop cover assets; app execution is explicit."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

VERSION = "0.1"
DEFAULT = {"width": 1280, "height": 720, "title": "CUT FROM A\nDIFFERENT FRAME.",
           "subtitle": "SPLICE87 / EDITORIAL STUDY", "background": "162C35", "ink": "F1E8D8",
           "accent": "ED6B42", "font": "Helvetica-Bold"}


def validate(spec):
    if not isinstance(spec, dict) or set(spec) - set(DEFAULT):
        raise ValueError("content must contain only supported cover fields")
    result = dict(DEFAULT, **spec)
    for key in ("width", "height"):
        value = result[key]
        if type(value) is not int or not 320 <= value <= 4096:
            raise ValueError(key + " must be an integer from 320 to 4096")
    for key in ("background", "ink", "accent"):
        if not isinstance(result[key], str) or not re.fullmatch(r"[0-9A-Fa-f]{6}", result[key]):
            raise ValueError(key + " must be a six-digit RGB hex colour")
    for key, maximum in (("title", 160), ("subtitle", 160), ("font", 80)):
        value = result[key]
        if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
            raise ValueError(key + " must be bounded, nonempty text")
    return result


def relative(path, project):
    return str(Path(path).resolve().relative_to(Path(project).resolve()))


def script(spec, out):
    # JSON values remain data in ExtendScript; paths and text never become code.
    data = dict(spec, out=str(Path(out).resolve()))
    return r'''#target photoshop
(function () {
var c = __DATA__;
var folder = new Folder(c.out), psd = new File(c.out + "/cover.psd"), png = new File(c.out + "/cover.png");
var report = new File(c.out + "/photoshop-report.json");
if (psd.exists || png.exists || report.exists) throw new Error("Output already exists; choose a fresh version");
var previousUnits = app.preferences.rulerUnits, previousDialogs = app.displayDialogs;
var doc = null, stage = "initialise";
function colour(hex) { var v = new SolidColor(); v.rgb.hexValue = hex; return v; }
function rectangle(name, x, y, w, h, hex) {
  var layer = doc.artLayers.add(); layer.name = name;
  doc.selection.select([[x,y],[x+w,y],[x+w,y+h],[x,y+h]]);
  doc.selection.fill(colour(hex)); doc.selection.deselect(); return layer;
}
function text(name, value, x, y, size, hex) {
  var layer = doc.artLayers.add(); layer.kind = LayerKind.TEXT; layer.name = name;
  var t = layer.textItem; t.contents = value.replace(/\n/g, "\r"); t.font = c.font;
  t.size = UnitValue(size, "px"); t.position = [UnitValue(x,"px"), UnitValue(y,"px")];
  t.color = colour(hex); return layer;
}
try {
  stage = "set temporary preferences";
  app.preferences.rulerUnits = Units.PIXELS; app.displayDialogs = DialogModes.NO;
  stage = "create RGB document";
  doc = app.documents.add(c.width, c.height, 72, "SPLICE87 — Editorial Cover", NewDocumentMode.RGB, DocumentFill.TRANSPARENT);
  var w=c.width, h=c.height, margin=w*0.07;
  stage = "draw layers";
  rectangle("01 / Paper field", 0, 0, w, h, c.background);
  rectangle("02 / Accent rail", margin, h*0.16, w*0.055, h*0.015, c.accent);
  rectangle("03 / Collage panel", w*0.71, h*0.12, w*0.22, h*0.76, c.accent);
  rectangle("04 / Cutout window", w*0.76, h*0.21, w*0.17, h*0.57, c.background);
  stage = "create editable headline";
  text("05 / Headline (editable type)", c.title, margin, h*0.39, Math.min(w*0.055,h*0.12), c.ink);
  stage = "create editable caption";
  text("06 / Caption (editable type)", c.subtitle, margin, h*0.83, Math.min(w*0.014,h*0.03), c.ink);
  var count = doc.layers.length;
  var options = new PhotoshopSaveOptions(); options.layers = true; options.embedColorProfile = true;
  stage = "save layered PSD";
  doc.saveAs(psd, options, true, Extension.LOWERCASE);
  stage = "save PNG";
  doc.saveAs(png, new PNGSaveOptions(), true, Extension.LOWERCASE);
  if (!psd.exists || !png.exists) throw new Error("Photoshop did not write both outputs");
  doc.close(SaveOptions.DONOTSAVECHANGES); doc = null;
  stage = "reopen PSD";
  doc = app.open(psd);
  if (doc.layers.length != count || doc.width.as("px") != w || doc.height.as("px") != h)
    throw new Error("Saved PSD failed reopen validation");
  stage = "write app report";
  report.encoding = "UTF8";
  if (!report.open("w")) throw new Error("Cannot write verification report");
  report.write('{"schema":1,"app":"photoshop","layers":' + count + ',"width":' + w + ',"height":' + h + ',"status":"saved"}');
  report.close();
  doc.close(SaveOptions.DONOTSAVECHANGES); doc = null;
} catch (error) {
  // Preserve the original failure while recording a local diagnostic. Never retry here.
  try {
    var failure = new File(c.out + "/photoshop-error.txt");
    if (!failure.exists && failure.open("w")) {
      failure.write("stage=" + stage + "\nline=" + error.line + "\nnumber=" + error.number + "\nmessage=" + error.message);
      failure.close();
    }
  } catch (diagnosticError) {}
  // Close the document this failed build created, without saving: a failure leaves no state in Photoshop.
  if (doc !== null) { try { doc.close(SaveOptions.DONOTSAVECHANGES); } catch (closeError) {} doc = null; }
  throw error;
} finally {
  app.preferences.rulerUnits = previousUnits; app.displayDialogs = previousDialogs;
  // Only this build's own document is ever closed (in the catch); never another user's document.
}
})();
'''.replace("__DATA__", json.dumps(data, ensure_ascii=True))


def build(spec, out, project, version="v01"):
    spec = validate(spec)
    if not isinstance(version, str) or not re.fullmatch(r"v[0-9]{2,}", version):
        raise ValueError("version must be explicit, e.g. v01")
    out, project = Path(out).resolve(), Path(project).resolve()
    relative(out, project)  # Reject packages outside the production root.
    if not project.is_dir():
        raise ValueError("project root must exist")
    out.mkdir(parents=True, exist_ok=False)
    package = {"schema": 1, "app": "photoshop", "version": version,
               "generator": "adobe_ps.py " + VERSION, "content": spec,
               "state": "prepared", "editable_source": "cover.psd", "output": "cover.png"}
    generated = script(spec, out)
    package["script_sha256"] = hashlib.sha256(generated.encode("utf-8")).hexdigest()
    (out / "build.jsx").write_text(generated, encoding="utf-8")
    (out / "package.json").write_text(json.dumps(package, indent=2) + "\n")
    return package


def load_package(out):
    package = json.loads((Path(out) / "package.json").read_text())
    expected_keys = {"schema", "app", "version", "generator", "content", "state",
                     "editable_source", "output", "script_sha256"}
    if not isinstance(package, dict) or set(package) != expected_keys:
        raise ValueError("unsupported Photoshop package fields")
    if (type(package["schema"]) is not int or package["schema"] != 1
            or package["app"] != "photoshop"
            or not isinstance(package["version"], str)
            or not re.fullmatch(r"v[0-9]{2,}", package["version"])
            or package["generator"] != "adobe_ps.py " + VERSION
            or package["state"] != "prepared"
            or package["editable_source"] != "cover.psd" or package["output"] != "cover.png"
            or not isinstance(package["script_sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", package["script_sha256"])):
        raise ValueError("unsupported Photoshop package or missing explicit version")
    validate(package["content"])
    return package


def run(out, project):
    from adobe_common import run_script
    out = Path(out).resolve()
    relative(out, project)
    package = load_package(out)
    expected = script(validate(package["content"]), out)
    if ((out / "build.jsx").read_text() != expected
            or hashlib.sha256(expected.encode("utf-8")).hexdigest() != package["script_sha256"]):
        raise ValueError("generated script changed; rebuild in a fresh directory")
    verified = []
    run_script("photoshop", out / "build.jsx", out,
               verify=lambda: verified.append(verify(out, project)))
    return verified[0]


def verify(out, project):
    out, project = Path(out).resolve(), Path(project).resolve()
    relative(out, project)
    package = load_package(out)
    spec = validate(package["content"])
    report = json.loads((out / "photoshop-report.json").read_text())
    if (report.get("status") != "saved" or report.get("app") != "photoshop"
            or report.get("layers", 0) < 6
            or (report.get("width"), report.get("height")) != (spec["width"], spec["height"])):
        raise ValueError("Photoshop report does not match the requested document")
    psd, png = out / "cover.psd", out / "cover.png"
    with psd.open("rb") as f:
        header = f.read(26)
    if len(header) != 26 or header[:6] != b"8BPS\x00\x01":
        raise ValueError("invalid PSD header")
    height, width = struct.unpack(">II", header[14:22])
    if (width, height) != (spec["width"], spec["height"]):
        raise ValueError("PSD dimensions mismatch")
    with png.open("rb") as f:
        header = f.read(24)
    if len(header) != 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise ValueError("invalid PNG header")
    if struct.unpack(">II", header[16:24]) != (width, height):
        raise ValueError("PNG dimensions mismatch")
    sidecar = {"kind": "splice87/derived-asset", "version": package["version"], "app": "photoshop",
               "editable_sources": [relative(psd, project), relative(out / "build.jsx", project),
                                    relative(out / "package.json", project)],
               "inputs": [], "outputs": [relative(png, project)], "generator": "adobe_ps.py " + VERSION,
               "verification": "application save/reopen report and PSD/PNG headers; not visual approval"}
    target = out / "cover.png.splice87.json"
    # Verification is repeatable and sidecar replacement does not alter media.
    target.write_text(json.dumps(sidecar, indent=2) + "\n")
    return sidecar


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("build", "run", "verify"):
        p = sub.add_parser(command)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--project", type=Path, required=True)
        if command == "build":
            p.add_argument("--content", type=Path)
            p.add_argument("--version", default="v01")
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            result = build(json.loads(args.content.read_text()) if args.content else {}, args.out, args.project, args.version)
        elif args.command == "verify":
            result = verify(args.out, args.project)
        else:
            result = run(args.out, args.project)
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, KeyError, RuntimeError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
