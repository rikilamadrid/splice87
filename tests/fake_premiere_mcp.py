#!/usr/bin/env python3
"""A fake premiere-connector MCP server (stdio, newline-delimited JSON-RPC) for tests. No Premiere, no network.

It keeps a small in-memory project (items, one sequence's tracks and clips) and reproduces the connector
behaviours the skill's builders must handle, as observed on Premiere 26.3:
  - overwrite_clip of a video with audio also places its linked audio on the same-index audio track;
  - overwrite_clip of audio from an item with video also places the linked VIDEO on a new top video track;
  - a linked half aimed at a LOCKED track is not blocked: it is redirected to the next unlocked track of its
    kind (a new one if none is free), so locking never replaces removing the unwanted half;
  - mutations answer with two JSON text blocks: the result, then a change report.

Behaviour from the environment:
  FAKE_PANEL      connected (default) | disconnected | late:N (connected from the Nth get_status on)
  FAKE_PANEL_GONE_AFTER  N: the panel answers disconnected from the (N+1)th get_status on (needs FAKE_STATE)
  FAKE_HANG       a tool name that never answers (simulates a modal dialog in Premiere)
  FAKE_EXPORT_REPLY  return a synthetic export bridge error after writing bytes, or "eof" to exit without a reply
  FAKE_EXPOSE     comma-separated extra tool names to list
  FAKE_LOG        file: every request is appended as one JSON line
  FAKE_CRASH      'init': exit before answering initialize, with a message on stderr
  FAKE_PROJECT    the open project's name (default Sandbox.prproj)
  FAKE_NO_PROJECT 'yes': get_status reports the panel connected but no active project
  FAKE_SHIFT      an item name whose placements land 0.5 s late (to test readback)
  FAKE_SHORT      an item name whose placements end one sequence frame early
  FAKE_STILL_TIMEBASE an item name placed as Premiere 26.5.3 places a still (native acceptance 2026-12-11): conformed
                  to a 29.97 fps item timebase, so it ends one sequence frame early, and reported from source 3600 s
  FAKE_LONG       an item name whose placements ignore source out and run ten seconds longer
  FAKE_SLIP       an item name whose source range starts one frame later without moving its timeline bounds
  FAKE_WRONG_ITEM an item name whose placements report a different project item ID under the same clip name
  FAKE_RESIDUAL   an item name whose placement leaves an unreported one-frame clip immediately after it
  FAKE_DURATION_DROP  an item name whose placement in front of a later clip on the same lane leaves every clip where
                  it was but makes the reported sequence duration end at the placed clip (Premiere 26.5.3 shortened
                  a five-second active sequence to three seconds this way in a middle-slot control)
  FAKE_NO_DURATION  'yes': get_timeline_clips omits the sequence duration
  FAKE_CHECKPOINT_SEQUENCE  'yes': create_checkpoint also adds a copy of the active sequence named
                  "<active> · <label>" (a connector checkpoint copy) with a new sequence ID
  remove_clip with ripple:true closes the gap: later clips on the same track move left by the removed duration
  FAKE_PROJECT_PATH  the open project's path (default /tmp/sandbox.prproj)
  FAKE_OTHER_OPEN  a second open project's name
  FAKE_DUPLICATE  an item name that exists twice (in two bins)
  FAKE_SWITCH_AT 'N': after the Nth mutation another sequence becomes active (the director clicked another tab)
  FAKE_SWITCH_AT    'N': after the Nth mutation another sequence becomes active (the director clicked another tab)
  FAKE_NO_ACTIVATE  'yes': set_active_sequence does nothing
  FAKE_TRACK_DB   starting volume of every audio track, dB
  FAKE_SEQUENCE   name of an existing sequence (4 audio tracks) for export/finish tests
  FAKE_STATE      file: the project state is loaded from it and saved to it after every call, so a second server
                  process (a re-run after an interruption) sees what the first one did
  FAKE_PICTURE_LOST  an item name whose video overwrite reports success but leaves only the linked audio on the timeline
  FAKE_CLIP_OFFLINE  an item name whose video clips come back flagged offline (media failed to import or decode)
  FAKE_KEY_BOUNDARY  'yes': a Volume key within 0.2 ms of a clip's start or end is rejected as "at the clip boundary"
  FAKE_OFFLINE    an item name that find_project_items reports offline
  FAKE_ITEM_OFFLINE  an item name whose media went offline after import, as the real connector reports it:
                  get_project_items and get_project_item_info say `offline: true`; its timeline clips carry no offline field
  FAKE_DETACH_PROJECT_ON  tool: move the fake project directory aside after this call and withhold the reply
  FAKE_DETACH_PATH  with FAKE_DETACH_PROJECT_ON: the directory moved aside instead (a simulated source volume)
  FAKE_DETACH_REPLY  'yes': answer the detaching call normally (the loss is found at the next request)
  FAKE_HANG_AT    N: the Nth mutating call is applied (and saved), then never answered (a timeout that may have applied)
  FAKE_IMPORT_HANG_AT  N: the Nth import_media imports its files, then answers only after FAKE_HANG_SECS (default 3)
  FAKE_LEASE_FILE / FAKE_LEASE_LOSE_AFTER  N: after the Nth mutating call the fake writes "lost" into that file
                  (native_build --assume-lease FILE reads it as the lease check: a lease lost mid-build)
  Sequence retention (native_retention.py): a seeded sequence may carry "media" (absolute paths) and "nests" (names of
  sequences it contains); save_project then writes a gzip Premiere-like project of exactly those (gzip XML, the shape
  lifecycle.sequence_media reads), so the saved file always mirrors the fake's sequences.
  FAKE_ACTIVE_UNKNOWN_AFTER  N: once N mutations have been applied (0 = from the start) the connector reports the active
                        sequence nowhere: get_project_info has no activeSequence and get_active_sequence answers an error
  FAKE_DELETE_FAIL      a sequence name whose delete_sequence answers an error
  FAKE_DELETE_NOOP      a sequence name whose delete_sequence answers success and removes nothing
  FAKE_DELETE_COLLATERAL  "A=B": deleting sequence A also removes sequence B (a kept one)
  FAKE_BASE_DB    export level offset in dB (default 0): export_sequence writes a 4 s 440 Hz tone with ffmpeg at
                  this level plus the mean track volume, so loudness passes can be measured for real
"""
from copy import deepcopy
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

DENIED_SERVER_SIDE_HIDDEN = {"execute_extendscript", "elevenlabs_list_voices", "elevenlabs_generate_speech",
                             "elevenlabs_voice_lines"}
TOOLS = ["get_status", "get_project_info", "get_active_sequence", "get_timeline_clips", "get_clip_info", "get_sequences",
         "create_sequence", "find_project_items", "import_media", "move_project_item", "add_tracks", "rename_track",
         "get_project_item_info", "get_project_items", "overwrite_clip", "unlink_clip", "remove_clip", "trim_clip",
         "set_clip_transform",
         "set_keyframe_interpolation", "apply_effect", "set_effect_property", "set_clip_volume", "get_clip_volume",
         "fade_clip_volume", "get_track_info",
         "add_markers", "set_track_locked", "remove_empty_tracks", "save_project", "set_active_sequence",
         "export_sequence", "get_track_volume", "set_track_volume", "create_bin",
         "clone_sequence", "delete_sequence", "create_checkpoint", "save_project_as", "close_project", "create_proxy", "relink_media", "set_scratch_disks", "set_xmp_metadata"]
TOOLS += [t for t in os.environ.get("FAKE_EXPOSE", "").split(",") if t]

# name -> (has video, has audio, Video Info)
ITEMS = {
    "A001.mov": (True, True, "3840 x 2160 (1.0)"),
    "B002.mov": (True, True, "1920 x 1080 (1.0)"),
    "portrait.jpg": (True, False, "3024 x 4032 (1.0)"),   # ffprobe may report 4032 x 3024 (EXIF orientation)
    "song.wav": (False, True, ""),
    "interview.mov": (True, True, "1920 x 1080 (1.0)"),
}
state = {"status_calls": 0, "next": 0, "items": {n: {"nodeId": f"n{i}", "name": n, "type": "clip"}
                                                 for i, n in enumerate(ITEMS)},
         "sequences": [], "locked": set(), "volumes": {}, "bins": set(), "media": {}, "mutations": 0, "imports": 0}
if os.environ.get("FAKE_SEQUENCE"):
    state["sequences"].append({"id": "seq-1", "name": os.environ["FAKE_SEQUENCE"], "videoTracks": 3, "audioTracks": 4,
                               "clips": []})


def load_state():
    path = os.environ.get("FAKE_STATE")
    if path and os.path.exists(path):
        saved = json.load(open(path))
        saved["locked"] = {tuple(x) for x in saved["locked"]}
        saved["bins"] = set(saved["bins"])
        saved["volumes"] = {int(k): v for k, v in saved["volumes"].items()}
        state.update(saved)
        for n, info in state["media"].items():
            ITEMS[n] = tuple(info)


def active_unknown():
    after = os.environ.get("FAKE_ACTIVE_UNKNOWN_AFTER")
    return after not in (None, "") and state["mutations"] >= int(after)


def prproj_bytes():
    """A gzip Premiere-like project of the fake's sequences: Sequence -> track group -> track -> item -> subclip -> clip ->
    source -> Media (paths) or, for a nested sequence, source -> Sequence."""
    import gzip
    from xml.sax.saxutils import escape
    parts, n = ['<?xml version="1.0" encoding="UTF-8"?>', '<PremiereData Version="3">'], [0]

    def oid():
        n[0] += 1
        return str(n[0])
    uids = {q["name"]: f"seq-uid-{i}" for i, q in enumerate(state["sequences"])}
    for q in state["sequences"]:
        tg, tr = oid(), f"track-{oid()}"
        parts.append(f'<Sequence ObjectUID="{uids[q["name"]]}"><Node Version="1"/><Name>{escape(q["name"])}</Name>'
                     f'<TrackGroups><TrackGroup><Second ObjectRef="{tg}"/></TrackGroup></TrackGroups></Sequence>')
        items = []
        sources = [("media", m) for m in q.get("media", [])] + [("nest", m) for m in q.get("nests", []) if m in uids]
        for kind, m in sources:
            ti, sc, cl, so = oid(), oid(), oid(), oid()
            items.append(f'<TrackItem ObjectRef="{ti}"/>')
            parts.append(f'<VideoClipTrackItem ObjectID="{ti}"><ClipTrackItem><SubClip ObjectRef="{sc}"/></ClipTrackItem></VideoClipTrackItem>')
            parts.append(f'<SubClip ObjectID="{sc}"><Clip ObjectRef="{cl}"/></SubClip>')
            parts.append(f'<VideoClip ObjectID="{cl}"><Clip><Source ObjectRef="{so}"/></Clip></VideoClip>')
            if kind == "media":
                mu = f"media-{oid()}"
                parts.append(f'<VideoMediaSource ObjectID="{so}"><MediaSource><Media ObjectURef="{mu}"/></MediaSource></VideoMediaSource>')
                parts.append(f'<Media ObjectUID="{mu}"><FilePath>{escape(m)}</FilePath><ActualMediaFilePath>{escape(m)}</ActualMediaFilePath></Media>')
            else:
                parts.append(f'<SequenceSource ObjectID="{so}"><Source><Sequence ObjectURef="{uids[m]}"/></Source></SequenceSource>')
        parts.append(f'<VideoTrackGroup ObjectID="{tg}"><TrackGroup><Tracks><Track Index="0" ObjectURef="{tr}"/></Tracks></TrackGroup></VideoTrackGroup>')
        parts.append(f'<VideoClipTrack ObjectUID="{tr}"><ClipTrack><ClipItems><TrackItems>{"".join(items)}</TrackItems></ClipItems></ClipTrack></VideoClipTrack>')
    parts.append("</PremiereData>")
    return gzip.compress("\n".join(parts).encode())


def save_state():
    path = os.environ.get("FAKE_STATE")
    if path:
        out = dict(state, locked=sorted(state["locked"]), bins=sorted(state["bins"]), media={})
        out["media"] = {n: list(ITEMS[n]) for n in state["media"]}
        json.dump(out, open(path + ".tmp", "w"))
        os.replace(path + ".tmp", path)


load_state()


def hang():
    """Never answer, but leave as soon as the client closes its end (so a test does not wait for a kill)."""
    def watch():
        sys.stdin.read()
        os._exit(0)
    threading.Thread(target=watch, daemon=True).start()
    time.sleep(3600)


def log(msg):
    path = os.environ.get("FAKE_LOG")
    if path:
        with open(path, "a") as f:
            f.write(json.dumps(msg) + "\n")


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def reply(rid, result):
    send({"jsonrpc": "2.0", "id": rid, "result": result})


def text(*objs, error=False):
    return {"content": [{"type": "text", "text": json.dumps(o, indent=2)} for o in objs], "isError": error}


def connected():
    gone = os.environ.get("FAKE_PANEL_GONE_AFTER")
    if gone and state["status_calls"] > int(gone):
        return False
    panel = os.environ.get("FAKE_PANEL", "connected")
    if panel.startswith("late:"):
        return state["status_calls"] >= int(panel.split(":")[1])
    return panel == "connected"


def new_seq_id():
    """A sequence ID from a monotonic counter, never reused after delete_sequence (a real connector's IDs must not be
    either: a deleted sequence's ID naming a new one would let a stale plan act on the wrong sequence)."""
    used = [int(q["id"][4:]) for q in state["sequences"] if str(q.get("id", "")).startswith("seq-") and q["id"][4:].isdigit()]
    state["seq_next"] = max(state.get("seq_next", 0), *used, 0) + 1
    return f"seq-{state['seq_next']}"


def new_id():
    state["next"] += 1
    return f"c{state['next']}"


def seq():
    """The active sequence, else the newest."""
    active = next((q for q in state["sequences"] if q["name"] == state.get("active")), None)
    return active or state["sequences"][-1]


def seq_summary(q):
    return {"name": q["name"], "id": q["id"], "width": q.get("width", 1920), "height": q.get("height", 1080), "fps": round(q.get("fps", 30), 4), "duration": 0,
            "videoTracks": q["videoTracks"], "audioTracks": q["audioTracks"]}


def clips():
    return seq()["clips"]


def overwrite(item, kind, track, start, source_in, source_out):
    fps = seq().get("fps", 30)
    shift = 0.5 if item == os.environ.get("FAKE_SHIFT") else 0.0
    still_timebase = item == os.environ.get("FAKE_STILL_TIMEBASE")
    short = 1 if item == os.environ.get("FAKE_SHORT") or still_timebase else 0
    head = round((start + shift) * fps) / fps
    tail = (round((start + shift + source_out - source_in) * fps) - short) / fps
    if item == os.environ.get("FAKE_LONG"):
        tail += 10
    nid = state["items"][item]["nodeId"]
    if item == os.environ.get("FAKE_WRONG_ITEM"):
        nid = next(v["nodeId"] for v in state["items"].values() if v["type"] == "clip" and v["nodeId"] != nid)
    if item == os.environ.get("FAKE_SLIP"):
        source_in += 1 / fps
    if still_timebase:
        source_in += 3600 - 1 / fps            # native readback: sourceIn 3599.9667 for a still placed from 0
    clip = {"clipId": new_id(), "trackType": kind, "trackIndex": track, "start": head,
            "end": tail, "name": item, "sourceIn": source_in, "projectItemId": nid}
    for existing in list(clips()):
        if existing["trackType"] != kind or existing["trackIndex"] != track:
            continue
        if existing["end"] <= head or existing["start"] >= tail:
            continue
        if existing["start"] < head and existing["end"] > tail:
            right = dict(existing, clipId=new_id(), start=tail,
                         sourceIn=existing["sourceIn"] + tail - existing["start"])
            right.pop("linkedIds", None)
            clips().append(right)
        if existing["start"] < head:
            existing["end"] = head
        elif existing["end"] > tail:
            existing["sourceIn"] += tail - existing["start"]
            existing["start"] = tail
        else:
            clips().remove(existing)
    clips().append(clip)
    if item == os.environ.get("FAKE_DURATION_DROP") and any(
            c["trackType"] == kind and c["trackIndex"] == track and c["start"] >= tail - 1e-6 for c in clips()):
        seq()["reportedDuration"] = tail
    if item == os.environ.get("FAKE_RESIDUAL"):
        clips().append(dict(clip, clipId=new_id(), name="residual.mov",
                            start=tail, end=tail + 1 / fps, sourceIn=0,
                            projectItemId=state["items"]["A001.mov"]["nodeId"]))
    return clip


def unlocked(kind, track):
    """Locked tracks redirect a linked half to the next unlocked track (adding one), as Premiere does."""
    key = "videoTracks" if kind == "video" else "audioTracks"
    while (kind, track) in state["locked"]:
        track += 1
    if track >= seq()[key]:
        seq()[key] = track + 1
    return track


def timeline_details():
    out = []
    indices = {}
    for c in sorted(clips(), key=lambda c: (c["trackType"] == "audio", c["trackIndex"], c["start"])):
        track = c["trackType"], c["trackIndex"]
        i = indices.get(track, 0)
        duration = c["end"] - c["start"]
        details = {k: v for k, v in c.items() if k not in ("linkedIds", "volumeKeys", "volumeDb")}
        details.update(clipIndex=i, start=round(c["start"], 4), end=round(c["end"], 4), duration=round(duration, 4),
                       sourceIn=round(c["sourceIn"], 4), sourceOut=round(c["sourceIn"] + duration, 4))
        out.append(details)
        indices[track] = i + 1
    return out


def track_details(kind, track):
    items = [c for c in timeline_details() if c["trackType"] == kind and c["trackIndex"] == track]
    return {"index": track, "type": kind, "name": f"{kind} {track + 1}", "clips": len(items), "muted": False,
            "locked": (kind, track) in state["locked"], "items": items}


def clip_volume(clip):
    keys = sorted(clip.get("volumeKeys", []), key=lambda k: k["time"])
    if keys:
        return {"keyframes": [dict(k, index=i) for i, k in enumerate(keys)]}
    return {"volumeDb": clip.get("volumeDb", 0)}


def tool(name, args):
    if name == "get_status":
        state["status_calls"] += 1
        if not connected():
            return text({"connected": False, "port": 8095})
        if os.environ.get("FAKE_NO_PROJECT") == "yes":
            return text({"connected": True, "premiere": "26.3.0", "project": None})
        return text({"connected": True, "premiere": "26.3.0",
                     "project": {"name": os.environ.get("FAKE_PROJECT", "Sandbox.prproj")}})
    if name == "get_project_info":
        pname = os.environ.get("FAKE_PROJECT", "Sandbox.prproj")
        path = os.environ.get("FAKE_PROJECT_PATH", "/tmp/sandbox.prproj")
        open_ = [{"name": pname, "path": path}]
        if os.environ.get("FAKE_OTHER_OPEN"):
            open_.append({"name": os.environ["FAKE_OTHER_OPEN"], "path": "/elsewhere/" + os.environ["FAKE_OTHER_OPEN"]})
        info = {"name": pname, "path": path, "openProjects": open_, "activeSequence": state.get("active")}
        if active_unknown():
            del info["activeSequence"]
        return text(info)
    if name == "set_active_sequence":
        if os.environ.get("FAKE_NO_ACTIVATE") != "yes":
            state["active"] = next(s["name"] for s in state["sequences"]
                                   if args["sequence"] in (s.get("id"), s["name"]))
        return text({"active": state.get("active")})
    if name == "get_active_sequence":
        if active_unknown():
            return text({"error": "no active sequence information available"}, error=True)
        s = next((s for s in state["sequences"] if s["name"] == state.get("active")), None)
        if not s:
            return text({"name": None})
        overview = seq_summary(s)
        for kind in ("video", "audio"):
            overview[kind] = [track_details(kind, i) for i in range(s[kind + "Tracks"])]
        return text(overview)
    if name == "get_sequences":
        return text([seq_summary(s) for s in state["sequences"]])
    if name == "create_sequence":
        fps = args.get("fps", 30)
        fps = {23.976: 24000 / 1001, 23.98: 24000 / 1001, 29.97: 30000 / 1001, 59.94: 60000 / 1001}.get(fps, fps)
        state["sequences"].append({"id": new_seq_id(), "name": args["name"],
                                   "fps": fps, "videoTracks": 3, "audioTracks": 4, "clips": []})
        state["items"][args["name"]] = {"nodeId": "s" + state["sequences"][-1]["id"][4:], "name": args["name"], "type": "sequence"}
        return text(seq_summary(state["sequences"][-1]), {"changes": ["sequence"]})
    if name == "clone_sequence":
        src = next((q for q in state["sequences"] if args["sequence"] in (q.get("id"), q["name"])), None)
        if src is None or any(q["name"] == args.get("newName") for q in state["sequences"]):
            return text({"error": "no such sequence, or the new name exists"}, error=True)
        ids = {c["clipId"]: new_id() for c in src["clips"]}
        copied = [dict(deepcopy(c), clipId=ids[c["clipId"]],
                       linkedIds=[ids[i] for i in c.get("linkedIds", []) if i in ids])
                  for c in src["clips"]]
        copy = dict(src, id=new_seq_id(), name=args["newName"], clips=copied)
        state["sequences"].append(copy)
        state["items"][args["newName"]] = {"nodeId": "s" + copy["id"][4:], "name": args["newName"], "type": "sequence"}
        return text(seq_summary(copy), {"changes": ["sequence"]})
    if name in ("delete_sequence", "delete_inactive_sequence"):
        if name == "delete_inactive_sequence":
            target = next((q for q in state["sequences"] if q["id"] == args.get("sequenceId")), None)
            if (not target or target["name"] != args.get("sequenceName")
                    or args.get("projectPath") != os.environ.get("FAKE_PROJECT_PATH") or os.environ.get("FAKE_OTHER_OPEN")):
                return text({"error": "project or sequence identity changed"}, error=True)
            if os.environ.get("FAKE_ACTIVATE_AT_DELETE") == target["name"]:
                state["active"] = target["name"]
            if active_unknown() or state.get("active") == target["name"]:
                return text({"error": "active sequence cannot be removed"}, error=True)
        else:
            target = next((q for q in state["sequences"] if args.get("sequence") in (q.get("id"), q["name"])), None)
        if target is None:
            return text({"error": f"no sequence {args.get('sequence')!r}"}, error=True)
        if os.environ.get("FAKE_DELETE_FAIL") == target["name"]:
            return text({"error": f"cannot delete {target['name']!r}"}, error=True)
        if os.environ.get("FAKE_DELETE_NOOP") != target["name"]:
            state["sequences"].remove(target)
            state["items"].pop(target["name"], None)
            if state.get("active") == target["name"]:
                state["active"] = None
            collateral = dict(x.split("=", 1) for x in os.environ.get("FAKE_DELETE_COLLATERAL", "").split(",") if "=" in x)
            if target["name"] in collateral:
                state["sequences"] = [q for q in state["sequences"] if q["name"] != collateral[target["name"]]]
        return text({"deleted": target["name"]}, {"changes": ["sequence"]})
    if name == "find_project_items":
        q, t = args.get("query", ""), args.get("type")
        hits = [dict(v) for v in state["items"].values() if q.lower() in v["name"].lower()
                and (not t or t == "all" or v["type"] == t or (t == "clip" and v["type"] == "file"))]
        for h in hits:
            if h["name"] == os.environ.get("FAKE_OFFLINE"):
                h["offline"] = True
        hits += [dict(h, nodeId=h["nodeId"] + "-copy") for h in hits if h["name"] == os.environ.get("FAKE_DUPLICATE")]
        return text(hits)
    if name == "import_media":
        state["imports"] += 1
        imported = []
        for path in args["filePaths"]:
            n = os.path.basename(path)
            ITEMS.setdefault(n, (True, False, "1920 x 1080 (1.0)"))
            state["media"][n] = ITEMS[n]
            state["items"][n] = {"nodeId": f"n{len(state['items'])}", "name": n, "type": "file", "mediaPath": path,
                                 "bin": args.get("targetBinPath", "")}
            imported.append({"path": path, "name": n, "nodeId": state["items"][n]["nodeId"]})
        if state["imports"] == int(os.environ.get("FAKE_IMPORT_HANG_AT", "0")):
            save_state()
            time.sleep(float(os.environ.get("FAKE_HANG_SECS", "3")))
        return text({"imported": imported}, {"changes": ["import"]})
    if name == "get_project_item_info":
        item = next(v for v in state["items"].values() if v["nodeId"] == args["nodeId"])
        offline = {"offline": True} if item["name"] == os.environ.get("FAKE_ITEM_OFFLINE") else {}
        return text({**item, **offline, "Video Info": ITEMS[item["name"]][2]})
    if name == "get_project_items":
        rows = [dict(v) for v in state["items"].values()]
        for r in rows:
            if r["name"] in (os.environ.get("FAKE_ITEM_OFFLINE"), os.environ.get("FAKE_OFFLINE")):
                r["offline"] = True
        return text(rows)
    if name == "add_tracks":
        seq()["videoTracks"] += args.get("videoTracks", 0)
        seq()["audioTracks"] += args.get("audioTracks", 0)
        return text({"ok": True}, {"changes": ["tracks"]})
    if name == "overwrite_clip":
        n = [v["name"] for v in state["items"].values() if v["nodeId"] == args["nodeId"]][0]
        has_v, has_a, _ = ITEMS[n]
        bounds = args["time"], args["sourceIn"], args["sourceOut"]
        kind, track = args["trackType"], args["trackIndex"]
        if (kind, track) in state["locked"]:
            return text({"error": f"{kind} track {track} is locked"}, error=True)
        placed = [overwrite(n, kind, track, *bounds)]
        if kind == "video" and has_a:
            placed.append(overwrite(n, "audio", unlocked("audio", track), *bounds))
        if kind == "audio" and has_v:
            seq()["videoTracks"] += 1                     # linked video lands on a new top track
            placed.append(overwrite(n, "video", unlocked("video", seq()["videoTracks"] - 1), *bounds))
        if n == os.environ.get("FAKE_CLIP_OFFLINE"):
            for c in placed:
                if c["trackType"] == "video":
                    c["offline"] = True
        placed_ids = {c["clipId"] for c in placed}
        reported_extra = []
        if n == os.environ.get("FAKE_PICTURE_LOST") and kind == "video":
            for c in [c for c in placed if c["trackType"] == "video"]:
                clips().remove(c)
                reported_extra.append(c)
        for c in placed:
            c["linkedIds"] = sorted(placed_ids - {c["clipId"]})
        # The connector also returns preexisting instances of this item at the same time.
        # Faults in the fake retain the placement IDs in the response even when the readback has drifted.
        reported = [c for c in timeline_details() if c["clipId"] in placed_ids or
                    (c["projectItemId"] == args["nodeId"] and abs(c["start"] - bounds[0]) < 1 / seq().get("fps", 30))]
        return text({"placed": reported + reported_extra}, {"changes": sorted(placed_ids)})
    if name == "set_track_locked":
        key = (args["trackType"], args["trackIndex"])
        (state["locked"].add if args["locked"] else state["locked"].discard)(key)
        return text({"locked": args["locked"]}, {"changes": ["lock"]})
    if name == "get_track_info":
        return text(track_details(args["trackType"], args["trackIndex"]))
    if name == "create_bin":
        path = "/".join(x for x in (args.get("parentBinPath"), args["name"]) if x)
        if path in state["bins"]:
            return text({"error": f"bin {path} exists"}, error=True)
        state["bins"].add(path)
        state["items"]["bin:" + path] = {"nodeId": f"b{len(state['bins'])}", "name": args["name"], "type": "bin"}
        return text({"created": path}, {"changes": ["bin"]})
    if name == "trim_clip":                  # index-addressed, as the connector's trimClip (tail only here)
        details = timeline_details()
        row = next(c for c in details if all(c[k] == args[k] for k in ("trackType", "trackIndex", "clipIndex")))
        target = next(c for c in clips() if c["clipId"] == row["clipId"])
        if args.get("newEnd", -1) >= 0:
            target["end"] = args["newEnd"]
        return text(next(c for c in timeline_details() if c["clipId"] == target["clipId"]), {"changes": [target["clipId"]]})
    if name in ("unlink_clip", "remove_clip"):
        target = next(c for c in clips() if c["clipId"] == args["clipId"])
        linked_ids = {target["clipId"], *target.get("linkedIds", [])}
        if name == "unlink_clip":
            for c in clips():
                if c["clipId"] in linked_ids:
                    c["linkedIds"] = []
            return text({}, {"changes": sorted(linked_ids)})
        ids = linked_ids if args.get("includeLinked", True) else {target["clipId"]}
        seq()["clips"] = [c for c in clips() if c["clipId"] not in ids]
        if args.get("ripple"):
            gap = target["end"] - target["start"]
            for c in clips():
                if (c["trackType"], c["trackIndex"]) == (target["trackType"], target["trackIndex"]) \
                        and c["start"] >= target["end"] - 1e-6:
                    c["start"] -= gap
                    c["end"] -= gap
        return text({"removed": args["clipId"]}, {"changes": [args["clipId"]]})
    if name == "get_clip_info":
        details = timeline_details()
        if "clipId" in args and not any(c["clipId"] == args["clipId"] for c in details):
            return text({"error": f"clip {args['clipId']} not found"}, error=True)
        if "clipId" in args:
            clip = next(c for c in details if c["clipId"] == args["clipId"])
        else:
            clip = next(c for c in details if all(c[k] == args[k] for k in ("trackType", "trackIndex", "clipIndex")))
        target = next(c for c in clips() if c["clipId"] == clip["clipId"])
        linked = [{k: c[k] for k in ("trackType", "trackIndex", "name")}
                  for c in details if c["clipId"] in target.get("linkedIds", [])]
        return text(dict(clip, linked=linked, effects=[]))
    if name == "get_timeline_clips":
        q = seq()
        out = [c for c in timeline_details() if args.get("trackType", "all") in ("all", c["trackType"])
               and args.get("trackIndex", c["trackIndex"]) == c["trackIndex"]]
        answer = {"sequence": q["name"], "duration": round(q.get("reportedDuration", max([c["end"] for c in clips()] or [0])), 4),
                  "clips": out}
        if os.environ.get("FAKE_NO_DURATION") == "yes":
            del answer["duration"]
        return text(answer)
    if name == "create_checkpoint" and os.environ.get("FAKE_CHECKPOINT_SEQUENCE") == "yes":
        src = seq()
        ids = {c["clipId"]: new_id() for c in src["clips"]}
        copy = dict(deepcopy(src), id=new_seq_id(), name=f"{src['name']} \u00b7 {args.get('label', 'checkpoint')}",
                    clips=[dict(deepcopy(c), clipId=ids[c["clipId"]]) for c in src["clips"]])
        state["sequences"].append(copy)
        state["items"][copy["name"]] = {"nodeId": "s" + copy["id"][4:], "name": copy["name"], "type": "sequence"}
        return text({"checkpoint": copy["name"]}, {"changes": ["sequence"]})
    if name == "save_project":
        # a real save rewrites the project file; FAKE_SAVE_NOOP leaves it alone, FAKE_SAVE_EMPTY truncates it
        target = os.environ.get("FAKE_PROJECT_PATH")
        if target and not os.environ.get("FAKE_SAVE_NOOP"):
            if any("media" in q or "nests" in q for q in state["sequences"]) and not os.environ.get("FAKE_SAVE_EMPTY"):
                with open(target, "wb") as f:
                    f.write(prproj_bytes())
            else:
                with open(target, "w") as f:
                    f.write("" if os.environ.get("FAKE_SAVE_EMPTY") else json.dumps(state.get("sequences", []))[:2000] or "x")
        state["saves"] = state.get("saves", 0) + 1
        return text({"saved": True}, {"changes": []})
    if name in ("get_clip_volume", "set_clip_volume"):
        clip = next(c for c in clips() if c["clipId"] == args["clipId"] and c["trackType"] == "audio")
        if name == "get_clip_volume":
            return text(clip_volume(clip))
        volume = args["volumeDb"]
        if "time" in args:
            time_s = args["time"]
            if not clip["start"] - 0.00005 <= time_s <= clip["end"] + 0.00005:
                return text({"error": f"Time {time_s}s is outside the clip"}, error=True)
            if os.environ.get("FAKE_KEY_BOUNDARY") and (abs(time_s - clip["start"]) < 0.0002 or abs(time_s - clip["end"]) < 0.0002):
                return text({"error": f"Keyframe at {time_s}s is exactly at the clip boundary"}, error=True)
            clip.setdefault("volumeKeys", []).append({"time": round(time_s, 4), "value": round(volume, 4)})
            return text(dict(clip_volume(clip), keyframeAt=time_s, volumeDb=volume), {"changes": [clip["clipId"]]})
        if clip.get("volumeKeys"):
            return text({"error": "An animated clip needs a keyframe time"}, error=True)
        clip["volumeDb"] = volume
        return text(clip_volume(clip), {"changes": [clip["clipId"]]})
    if name == "get_track_volume":
        start = float(os.environ.get("FAKE_TRACK_DB", "0"))
        return text({"trackIndex": args["trackIndex"], "volumeDb": state["volumes"].get(args["trackIndex"], start)})
    if name == "set_track_volume":
        state["volumes"][args["trackIndex"]] = args["volumeDb"]
        return text({"trackIndex": args["trackIndex"], "volumeDb": args["volumeDb"]}, {"changes": ["volume"]})
    if name == "export_sequence":
        n = seq()["audioTracks"]
        start = float(os.environ.get("FAKE_TRACK_DB", "0"))
        level = float(os.environ.get("FAKE_BASE_DB", "0")) + sum(state["volumes"].get(i, start) - start
                                                                  for i in range(n)) / n
        picture = (["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=4"]
                   if args["outputPath"].endswith(".mp4") else [])
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=4", *picture,
                        "-af", f"volume={level}dB", args["outputPath"]], check=True)
        return text({"exported": args["outputPath"], "exists": True}, {"changes": []})
    if name == "set_keyframe_interpolation":
        return text({"interpolation": "bezier" if args.get("interpolation") == "ease" else args.get("interpolation")})
    if name in TOOLS:
        return text({"ok": True, "tool": name}, {"changes": []})
    return text({"error": f"unknown tool {name}"}, error=True)


for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    log(msg)
    method, rid = msg.get("method"), msg.get("id")
    if method == "initialize":
        if os.environ.get("FAKE_CRASH") == "init":
            sys.stderr.write("Error: Cannot find module 'ws'\n")
            sys.exit(1)
        send({"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info"}})
        reply(rid, {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                    "serverInfo": {"name": "premiere-connector", "version": "0-fake"}})
    elif method == "tools/list":
        available = TOOLS if os.environ.get("FAKE_LEGACY_DELETE_ONLY") else [*TOOLS, "delete_inactive_sequence"]
        reply(rid, {"tools": [{"name": t, "inputSchema": {"type": "object"}} for t in available]})
    elif method == "tools/call":
        name = msg["params"]["name"]
        if name == "export_sequence" and (export_reply := os.environ.get("FAKE_EXPORT_REPLY")):
            Path(msg["params"]["arguments"]["outputPath"]).write_bytes(b"synthetic encode bytes")
            if export_reply == "eof":
                sys.exit(0)
            reply(rid, text(export_reply, error=True))
            continue
        if name == os.environ.get("FAKE_HANG"):
            time.sleep(3600)
        mutating = not name.startswith(("get_", "find_"))
        try:
            answer = tool(name, msg["params"].get("arguments") or {})
        except (KeyError, IndexError, StopIteration) as e:
            answer = text({"error": f"{name}: {e!r}"}, error=True)
        if mutating:
            state["mutations"] += 1
            if state["mutations"] == int(os.environ.get("FAKE_LEASE_LOSE_AFTER", "0")) and os.environ.get("FAKE_LEASE_FILE"):
                with open(os.environ["FAKE_LEASE_FILE"], "w") as f:
                    f.write("lost")
        if name == os.environ.get("FAKE_CHANGE_CLIP_AFTER"):
            seq()["clips"][0]["end"] += 0.125
        if mutating and state["mutations"] == int(os.environ.get("FAKE_PROJECT_SWITCH_AT", "0")):
            current_path = Path(os.environ["FAKE_PROJECT_PATH"])
            os.environ["FAKE_PROJECT_PATH"] = str(current_path.parent / "other" / current_path.name)
        if mutating and state["mutations"] == int(os.environ.get("FAKE_SWITCH_AT", "0")):
            if not any(q["name"] == "Other (switched to)" for q in state["sequences"]):
                state["sequences"].insert(0, {"name": "Other (switched to)", "id": "other", "videoTracks": 1,
                                              "audioTracks": 1, "clips": [], "fps": 30})
            state["active"] = "Other (switched to)"
        save_state()
        if name == os.environ.get("FAKE_DETACH_PROJECT_ON") and not os.environ.get("FAKE_DETACHED"):
            os.environ["FAKE_DETACHED"] = "1"
            root = Path(os.environ.get("FAKE_DETACH_PATH") or Path(os.environ["FAKE_PROJECT_PATH"]).parent)
            root.rename(root.with_name(root.name + ".detached"))
            root.mkdir()
            if os.environ.get("FAKE_DETACH_REPLY") != "yes":
                hang()
        if mutating and state["mutations"] == int(os.environ.get("FAKE_HANG_AT", "0")):
            hang()                          # applied and saved, never answered: the director sees a timeout
        reply(rid, answer)
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "not found"}})
