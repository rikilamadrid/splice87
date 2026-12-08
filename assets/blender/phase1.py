# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Ricardo Lamadrid

"""Blender 5.2 embedded adapter for the SPLICE87 Grease Pencil fixture."""

import argparse
import json
from pathlib import Path
import sys

import bpy


CAMERA = "SPLICE87 Fixture Camera"
DRAWING_OBJECT = "SPLICE87 Fixture Ink"
FIRST_FRAME = 1
LAST_FRAME = 48
MAX_CHUNK = 12

# Orthographic width of 8 units at 960 x 540. The two fill positions and
# the middle of the stroke land at the controller's image-space QA anchors.
STROKE = ((-2.8, 1.10, 0), (-1.6, 1.34, 0), (0, 1.21, 0),
          (1.7, 1.06, 0), (2.8, 1.30, 0))
FILL = ((-0.8, 0.0), (-0.15, -0.64), (0.72, -0.24), (0.84, 0.3),
        (0.15, 0.67), (-0.58, 0.45))


def require_finished(result, operation):
    if result != {"FINISHED"}:
        raise RuntimeError(f"Blender failed to {operation}: {result!r}")


def path_argument(raw, suffix=None):
    path = Path(raw)
    if not path.is_absolute():
        raise ValueError(f"an absolute fixture path is required: {path}")
    if path.is_symlink():
        raise ValueError(f"a fixture path cannot be a symbolic link: {path}")
    if suffix is not None and path.suffix != suffix:
        raise ValueError(f"a {suffix} fixture path is required: {path}")
    return path


def add_stroke(layer, frame_number, coordinates, material_index, fill_opacity=None):
    drawing = layer.frames.new(frame_number).drawing
    drawing.add_strokes([len(coordinates)])
    stroke = drawing.strokes[0]
    stroke.material_index = material_index
    if fill_opacity is not None:
        # Blender 5.2 uses curve attributes for fill and stroke visibility.
        stroke.cyclic = True
        stroke.fill_id = 1
        stroke.hide_stroke = True
        stroke.fill_opacity = fill_opacity
    for point, position in zip(stroke.points, coordinates, strict=True):
        point.position = position
        point.radius = 0.055
        point.opacity = 1.0
    drawing.tag_positions_changed()


def configure_render(scene):
    render = scene.render
    render.engine = "BLENDER_EEVEE"
    render.resolution_x = 960
    render.resolution_y = 540
    render.resolution_percentage = 100
    render.pixel_aspect_x = render.pixel_aspect_y = 1
    render.fps = 24
    render.fps_base = 1.0
    render.film_transparent = True
    render.dither_intensity = 0.0
    render.use_motion_blur = False
    render.use_compositing = False
    render.use_sequencer = False
    render.use_persistent_data = False
    render.threads_mode = "FIXED"
    render.threads = 4
    render.image_settings.file_format = "PNG"
    render.image_settings.color_mode = "RGBA"
    render.image_settings.color_depth = "8"
    render.use_file_extension = False
    scene.view_settings.view_transform = "Standard"


def author(path):
    if not path.parent.is_dir():
        raise ValueError(f"the fixture's parent folder must exist: {path.parent}")
    if path.exists():
        raise FileExistsError(path)

    scene = bpy.context.scene
    for obj in tuple(scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)

    camera_data = bpy.data.cameras.new(CAMERA)
    camera_data.type = "ORTHO"
    camera_data.ortho_scale = 8.0
    camera = bpy.data.objects.new(CAMERA, camera_data)
    camera.location = (0, 0, 10)
    scene.collection.objects.link(camera)
    scene.camera = camera

    grease = bpy.data.grease_pencils.new(DRAWING_OBJECT)
    ink = bpy.data.objects.new(DRAWING_OBJECT, grease)
    scene.collection.objects.link(ink)
    line = bpy.data.materials.new("Charcoal Stroke")
    bpy.data.materials.create_gpencil_data(line)
    line.grease_pencil.color = (0.018, 0.016, 0.014, 1.0)
    copper = bpy.data.materials.new("Copper Fill")
    bpy.data.materials.create_gpencil_data(copper)
    copper.grease_pencil.fill_color = (0.48, 0.15, 0.069, 1.0)
    grease.materials.append(line)
    grease.materials.append(copper)

    stroke_layer = grease.layers.new("Stroke", set_active=True)
    fill_layer = grease.layers.new("Fill")
    for layer in (stroke_layer, fill_layer):
        layer.opacity = 1.0
        layer.use_lights = False

    add_stroke(stroke_layer, FIRST_FRAME, STROKE, 0)
    for frame_number, offset, opacity in ((13, -2.0, 1.0), (25, -2.0, 0.5), (41, 2.0, 1.0)):
        coordinates = [(x + offset, y, 0) for x, y in FILL]
        add_stroke(fill_layer, frame_number, coordinates, 1, opacity)
    # An explicit empty drawing ends the previous hold in Blender 5.2.
    fill_layer.frames.new(33)

    scene.frame_start = FIRST_FRAME
    scene.frame_end = LAST_FRAME
    scene.frame_set(FIRST_FRAME)
    configure_render(scene)
    scene.render.filepath = ""
    bpy.context.view_layer.objects.active = ink
    ink.select_set(True)
    result = observe(scene)
    if result["dependencies"]:
        raise RuntimeError("generated fixture has unexpected external dependencies")
    require_finished(bpy.ops.wm.save_as_mainfile(filepath=str(path)), "save the fixture")
    if not path.is_file():
        raise RuntimeError("Blender did not write the fixture")
    return result


def open_scene(path):
    if not path.is_file():
        raise FileNotFoundError(path)
    require_finished(
        bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False),
        "reopen the fixture",
    )
    return bpy.context.scene


def observe(scene):
    camera = scene.camera
    ink = scene.objects.get(DRAWING_OBJECT)
    if camera is None or camera.data.type != "ORTHO":
        raise RuntimeError("the fixture must have an orthographic render camera")
    if ink is None or ink.type != "GREASEPENCIL":
        raise RuntimeError("the native Grease Pencil fixture object is absent")
    layers = {
        layer.name: sorted(frame.frame_number for frame in layer.frames)
        for layer in ink.data.layers
    }
    return {
        "camera": camera.name,
        "frames": [scene.frame_start, scene.frame_end],
        "layers": layers,
        "dependencies": sorted(set(bpy.utils.blend_paths(packed=False, local=False))),
    }


def render_chunk(path, start, end, output):
    if not FIRST_FRAME <= start <= end <= LAST_FRAME or end - start + 1 > MAX_CHUNK:
        raise ValueError("render requires an inclusive range of 1–12 frames inside frames 1–48")
    if not output.is_dir() or any(output.iterdir()):
        raise ValueError("render requires an existing empty frame staging directory")

    scene = open_scene(path)
    if observe(scene)["dependencies"]:
        raise RuntimeError("the fixture has unexpected external dependencies")
    configure_render(scene)
    for frame in range(start, end + 1):
        scene.frame_set(frame)
        target = output / f"frame-{frame:04d}.png"
        scene.render.filepath = str(target)
        require_finished(bpy.ops.render.render(write_still=True), f"render frame {frame}")
        if not target.is_file() or target.is_symlink():
            raise RuntimeError(f"Blender did not write staged frame {frame}")
    return {"frames": [start, end]}


def main():
    if not bpy.app.background or bpy.app.version[:2] != (5, 2):
        raise RuntimeError("the fixture adapter requires Blender 5.2 running in background mode")
    if "--" not in sys.argv:
        raise ValueError("pass fixture arguments after Blender's -- separator")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    for name in ("author", "inspect"):
        commands.add_parser(name).add_argument("scene")
    render = commands.add_parser("render")
    render.add_argument("scene")
    render.add_argument("start", type=int)
    render.add_argument("end", type=int)
    render.add_argument("output")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    path = path_argument(args.scene, ".blend")
    if args.operation == "author":
        result = author(path)
    elif args.operation == "inspect":
        result = observe(open_scene(path))
    else:
        result = render_chunk(path, args.start, args.end, path_argument(args.output))
    print("SPLICE87_BLENDER_RESULT " + json.dumps({"operation": args.operation, **result}), flush=True)


if __name__ == "__main__":
    main()
