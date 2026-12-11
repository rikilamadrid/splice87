# Photography as material

Load this when the film uses photographs the director supplies as ZIPs or folders (albums, exports, a photographer's gallery): stage 2 ingestion, stage 3 curation, and before building stills into a cut. Photos in an Apple Photos library come in through `references/footage-analysis.md` §0.

`scripts/photo_ingest.py` (standard library plus ffmpeg for sheets) makes photographs first-class media: hashed, read-only, with only the metadata the files themselves carry. Manifest: `<project root>/.film-editor/ingest/photo-ingest.json`.

```
python3 -I "$SKILL_DIR/scripts/photo_ingest.py" ingest --project "<project root>" ~/Downloads/album-1.zip ~/Downloads/album-2.zip
python3 -I "$SKILL_DIR/scripts/photo_ingest.py" sheets --project "<project root>" [--album NAME] [--cols 8 --rows 6 --cell 300]
python3 -I "$SKILL_DIR/scripts/photo_ingest.py" pick   --project "<project root>" --set "Rome#12=hero,landscape" --note "Rome#12=dawn, no people" --clear "Rome#3"
python3 -I "$SKILL_DIR/scripts/photo_ingest.py" report --project "<project root>"
```

## Ingest

- Each ZIP or folder is read, never modified. Every image (jpg, png, heic, tif, webp) is hashed (SHA-256) and written byte for byte to `00 - Source/photos/<album>/<name>` (`--dest` to change), verified, then made read-only. The album is the folder that holds it in the archive, the photographer's own grouping; export suffixes such as `_123456789` are dropped.
- **Incremental.** Run it again with the same or new archives: a hash already in the manifest is logged as a duplicate and not written, so only what is new is imported. A repeated archive is noted, and its members are still re-checked by hash.
- **Dedup** works inside one ZIP and across ZIPs and albums by content, not name. Duplicates are listed in the manifest (`of` names the kept copy); none is deleted from the source.
- **Same name, different bytes** keeps both (`IMG.jpg`, `IMG-1.jpg`). Nothing is overwritten.
- **Member paths** are reduced to their last two components, so `../`, absolute and backslash paths in an archive cannot write outside the destination.
- Needs free space: run the storage preflight first (`references/storage.md`).

## Verified and inferred metadata

For any still used large (a cover, a print, a full-frame photo beat) use the camera original at full resolution, never a frame grabbed from an old edit; an old edit is evidence of what was filmed, not of when.


Verified, from the file's own EXIF: capture time (`DateTimeOriginal` plus the offset when the camera wrote one), camera make and model, orientation, pixel size and GPS. South and west are negative. A GPS of 0,0 is a camera with no fix, not a place, and is dropped.

Nothing else is inferred. A photo with no EXIF has `captured: null` and `gps: null`; `date_evidence` and `place_evidence` say what each value came from (`EXIF DateTimeOriginal`, `EXIF GPS`, or null). The album name is `album_label`: the director's grouping, never a verified place or date. Do not caption a photo with a place or date unless the evidence field backs it or the director gave it; say which in the credit or note.

## Sheets, pick and report

- `sheets` writes numbered contact sheets per album to `.film-editor/photos/sheets/` (`<album>_01.jpg`, 8×6 cells by default) and records each photo's `sheet_index`. Cells are normalised to RGB, because a sheet that mixes greyscale and colour stills breaks the tile filter otherwise.
- Without ffmpeg's `drawtext` (freetype), cells are unlabelled and the script says so: the index is the position, row-major, across sheets (`(sheet-1) × cells per sheet + position`). Check `ffmpeg -filters | grep drawtext` before counting on labels.
- `pick` records roles per photo (protagonist, landscape, culture, activity, detail, people, composition, hero, cover, exclude, or the film's own), named by id (`Album/name.jpg`) or `Album#sheet_index`, plus an optional note. Picks are the director's: propose them, record what is approved. `exclude` hides nothing and deletes nothing.
- `report` counts photos per album, EXIF date and GPS coverage, duplicates, picks and exclusions. Use the coverage to say how much of a story is verified and how much is the director's account.

**Verify picks against the rendered card.** Choosing by sheet index from an unlabelled grid caused off-by-one picks in production. Before a pick enters the edit, render the card or still for that id and look at it (or have the director look); do not trust the index alone. Prefer labelled sheets or ids, and re-check after the album changes, because an incremental ingest can renumber an album.

## In the cut

Photographs are stills: motion comes from the edit. Use the `image` layer for a fixed window with a small push (`references/motion-design.md`), or place the stills natively. Keep the photographer's credit with the film's rights note.

**Clips that run past a scene cut.** When a clip is extended to fill a beat or a music length, it can run past the end of its scene and show people, faces or a different place the shot was never meant to include (found on a travel film's cutdown). Find the scene boundary (`scripts/analyze_footage.py` scene cuts or the frames themselves) and either stop on the last frame of the scene, hold that frame, or replace the shot. Check the last frames of every extended clip before delivery.
