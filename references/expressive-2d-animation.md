# Expressive 2D performance renderer

`scripts/performance2d/` animates characters from a production's approved SVG masters so they act rather than slide. It's built for dialogue scenes in a mid-century limited-animation idiom: strong key poses, anticipation, overlap, eye acting and listening, exposure on twos, a subtle line boil. Use [character acting and voice direction](animation-acting.md) to plan the performance. This renderer carries out that plan.

Use it when a shot needs believable acting from layered vector masters and a native rig in Blender or Pencil2D isn't approved or available. Don't use it for full turnarounds, lip-sync close-ups that need hand-drawn mouths for every phoneme, or anything that has to stay editable in a native animation package. The output is a rendered master. The scene script is the editable source.

## Pipeline

| Stage | Module | What it does |
| --- | --- | --- |
| Masters | `svgsource.py` | Reads named groups, `<use>`, CSS classes and inherited styles into flat cubic shapes, without editing the master. `children()` picks unnamed detail strokes by position. |
| Geometry | `paths.py`, `deform.py` | SVG path ⇄ cubics. Volume-preserving squash and stretch, arc bend (necks, pads, feathers), velocity smear and per-drawing line boil. |
| Rig | `rig.py`, `components.py` | A part tree with pivots. A child can ride its parent's deformation rigidly (`carry`, a head on a bending neck) or bend with it (`deform`, a face printed on a flexing body). Components cover an eye with fill or line lids, a rubber-hose limb with substitutable hand drawings, and a hinged beak or jaw. |
| Timing | `motion.py` | Keys are spring targets. `snap`, `pop`, `settle`, `glide`, `firm` and `drag` set frequency and damping, so moves overshoot and settle instead of interpolating linearly. Automatic anticipation, `follow`, `spring_filter` secondaries, and exposure on twos with ones for fast action. |
| Life | `acting.py` | Irregular seeded blinks, plus forced blinks at thought changes. Eyes lead and the head follows. Micro-saccades in holds, drifting breath, seeded weight shifts, and listener nods on the speaker's accents. |
| Voice | `audio.py`, `speech.py` | Loudness, pitch, brightness and syllable peaks, decoded through ffmpeg. Spanish syllables and orthographic stress. Cue files with English or Spanish keys. Visemes, accent beats and pitch peaks. Without word timings it falls back to loudness peaks. |
| Picture | `scene.py`, `backends.py`, `encode.py` | Layers, a spring camera, ink colour, fill registration offset and paper grain. The display list goes to SVG (standard library) or to skia-python. Frames stream to ffmpeg, so no frame dump is written. |

The core runs on the Python standard library. Raster output (PNG stills, `encode`) needs the optional extras skia-python and NumPy, installed in the production's virtual environment, never globally: `python3 -m pip install skia-python numpy`. They are imported only when a raster renderer is made. Without them, raster output refuses with that command, and the SVG writer, voice analysis (a slower pure-Python path) and every core test still work. `python3 scripts/optional_extras.py` and `splice.py doctor` report them. Licences are in `LICENSES/registry.json` (both BSD-3-Clause).

## Rig a master

1. Keep the master read-only. Map each part to a group id and use the model sheet's pivots. Order parts back to front as the sheet's reading order states.
2. Give flexible masses a `bend` axis (origin, angle, length, falloff, optional `region`) and a `squash_origin`. Keep a rest pose equal to the master: every channel at its default draws the master exactly.
3. Add only the drawings the master can't express: hand shapes, a viseme family based on the approved mouth, and a closed-lid line. Keep them beside the production's rig, never in this repository.
4. Render a pose library sheet and check silhouettes, contact points and line weight at delivery size before animating.

JSON rigs (`Rig.from_json`) cover simple cases. Rigs with components are written as Python in the production's private folder.

## Direct a scene

- Block key poses per change of thought and add anticipation to every major action (`anticipate=0.15–0.35`). Use `snap` or `pop` for accents and `glide` for drifts.
- Key the eyes first. `Gaze`, or an actor's `look`, turns the head about 0.13 s later. Blinks are forced at thought changes. Suppress them through a wide-eyed hold or a closed-eye punchline.
- Listening is acting. Run `perform()` so that whoever isn't speaking looks at the speaker, nods late on some accents and inhales before their own line. Add punchline reactions by hand.
- Overlap: drive counterweights, feathers and trailing pads with `Character.secondary()` from the baked motion (positions and velocities), with low frequency and damping. Layer gaze, speech and pose on the same channel with `channel@layer`.
- Place characters with `root.x`, `root.y` and `root.scale` (depth). Root channels place the character once and never reach a rig part. Secondaries respond to how far their source departs from its rest value.
- Use the `cut` tempo for instant jumps such as editorial cuts or teleports. Springs stiffer than 12 Hz are refused because they blow up at 24 fps.
- Give the `Camera` `bounds` equal to the painted plate so pushes and pans never reveal the edge.
- A body without arms can grow one: `components.ElasticArm` is a tapering hose from an anchor hidden inside the silhouette to a designed mitten hand (rest, open, wave, grasp, point, pinch). Key `out` with an anticipating, overshooting tempo to emerge and back to 0 to retract. Set `tx`/`ty` to put the hand on a target, and use `point(..., 'tip')` for chalk or a prop.
- Give a long neck two or more bend axes, listed from base to tip and read from `bend`, `bend2` and so on. Opposite signs make an S-curve; the same sign makes a bow.
- Vary the eyes over long lines with `smile` (eye smile), `squint`, `lid_arch` (delight or boredom on a line-mode lid), `tilt`, `pupil` and side glances, so no gesture repeats.
- Use `locomotion.Locomotion` for travel: `hop`, `small_hop`, `squash_land`, `scoot`, `lean_walk`, `spin`, `turn`. Each move takes seeded variation, so no two arcs repeat.
- Keep reusable acting in a performance library (`library`): poses and timed actions in JSON. `library.play` drops an action anywhere, and `library.validate` checks it against the rig.
- Characters without a mouth speak with pupil dilation on stressed syllables, a hand beat on the accents and a lid lift at the pitch peak. Beaks open on vowels, wider on stressed ones, and rest while the character listens.

## Check and deliver

- Render a draft at 1280×720, read stills at key changes and strips through each action, and judge against the brief: pose clarity, anticipation, overlap, eyes, listeners. Iterate before the final 1920×1080 pass.
- `encode.encode()` writes H.264 yuv420p at the scene rate, AAC 48 kHz from the dialogue mix, with `+faststart`. `python -m performance2d verify` runs ffprobe and a full decode. `contact` writes a contact sheet.
- Keep the acting log, meaning the keys, steps, syllables and accents per line, next to the render. It is the exposure sheet.
- Keep the render bounded: one process, `nice`, and check memory pressure first. Measured cost is about 0.15 s per 720p frame for three rigged characters over a photographic plate.

Limits: views don't turn in 3D, because turnarounds are drawing substitutions. Stroke reveals use trim effects. Mouths are drawn substitutions, not deformed meshes. Speech rules are Spanish, and other languages fall back to vowel groups. Treat output as `experimental` until an independent reviewer accepts a shot.
