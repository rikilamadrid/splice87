# Multi-person reframing and concert continuity

## Reframing between 16:9 and 9:16 (`scripts/reframe.py`)

A vertical version of a landscape clip (or the reverse) needs a crop that keeps the people who matter in frame.
With several people (a selfie of friends singing along, a band across a wide stage) a single crop often cannot hold
them all. `reframe.py` plans the treatment from per-frame subject boxes and writes it as a native-builder plan.

```sh
# boxes: Apple Vision face and human rectangles (frame_track.py --detect runs scripts/vision_dense.swift)
python3 scripts/reframe.py plan --detections dets.jsonl --clip A --src "clip_0042.mov" --src-size 1920 1080 \
    --target 1080x1920 --in 63.0 --out 79.5 --seq-start 12.0 --beats beats.json [--audio] --write reel-A.json
python3 scripts/reframe.py check --detections dets.jsonl --clip A --src-size 1920 1080 --target 1080x1920 --plan reel-A.json
```

Subjects get anonymous ids (S1, S2 ...) by frame-to-frame overlap. Anyone present in less than `--min-presence`
(20 %) of the sampled frames is a passer-by and is ignored. Boxes are evidence of people, never of who they are.

| Treatment | When |
|---|---|
| `hold` | every tracked subject fits one static crop; if they move, several holds, cut on beats |
| `split` | two subjects too far apart for one crop, portrait target: two stacked crops (left subject on top) |
| `cut` | three or more (or a landscape target): cut between subjects on beats, round robin |
| `punch_in` | inside a hold of one subject of 3 s or more, a tighter crop from a downbeat on, as a cut |
| `letterbox` | nothing else keeps everyone within the exclusion limit: the whole frame, fitted |

The rules it keeps, and `check` verifies:

- no tracked subject is out of frame longer than `--max-exclusion` (4 s), and every exclusion starts at a cut,
  never by drifting out of a static crop;
- framing changes only at cuts, on beats when there are beats (`beats.json`: a list, or `{"beats", "downbeats"}`);
  there is never a continuous pan between faces;
- crops are never tighter than the maximum window / `--max-zoom` (2.5), and holds leave room for a punch-in.

The plan has one picture item per segment (two for a split, roles `picture` and `panel`) with static `x`, `y`,
`scale` and, for splits, `crop`. That is the transform `native_build.py`'s cover-fit uses, so the builder places
it exactly. With `--audio` the clip's own sound is one continuous spine item, so the picture cuts do not cut the
audio. Merge the items into the deliverable's plan and build as usual.

Review the actual portrait render independently from the landscape cut. Sample the shot's entrance, the extremes of motion,
and its last visible frame. Check that the faces, hands and object needed to read the action stay visible together. Inspect
titles against the changing picture, especially the brightest frames. If the crop loses a shared gesture or the place needed
to understand the shot, use a composition that keeps the full frame or a verified alternate view. Check layered panels for
accidental repetition of the same source action.

## Concert continuity advisory (`scripts/continuity.py`)

A concert film stays anchored in the show when personal moments return to the stage and the crowd. The advisory
reads a plan and what each picture shows (`content` on the item, or a labels file per source range:
`performer`/band/stage, `audience`/crowd, `reaction`/selfie/friend) and reports:

- stretches longer than `--max-gap` (20 s) with neither performer nor audience;
- personal reactions longer than `--max-reaction` (8 s), and two reactions back to back;
- how many reactions return to the stage or crowd, and how many full reaction → performer → audience movements
  there are;
- unlabelled picture time.

```sh
python3 scripts/continuity.py yt-plan.json --labels shot-labels.json
```

It is advice, never a rule: exit 0 unless `--strict`. A long reaction can be the film's emotional centre; the
director decides.
