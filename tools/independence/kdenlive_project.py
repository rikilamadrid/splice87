#!/usr/bin/env python3
"""Backend-neutral edit list (JSON) -> Kdenlive project (.kdenlive, MLT XML), written in ONE write.

Stdlib only. Usage:
  kdenlive_project.py EDIT.json OUT.kdenlive --media-dir DIR [--kdenlive-version 26.08.3] [--mlt-version 7.43.0]

Layout produced (MLT track index): 0 black, 1 A1 (music), 2 A2 (clip audio), 3 V1, 4 V2.
Same-track transitions use Kdenlive's "mix" structure: each track is a tractor of two playlists; the
incoming clip's overlapped head is a separate cut on playlist 1 (kdenlive:mixcut), its tail continues on
playlist 0, and luma (video) / mix (audio) transitions sit inside the track tractor.
Animations are clip filters (qtblend filter rect keyframes, volume filter level keyframes).
"""
import argparse, json, math, subprocess, uuid, os, sys
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

def esc(s):
    return escape(str(s), {'"': "&quot;"})

def prop(name, value):
    return f'<property name="{esc(name)}">{esc(value)}</property>'

# The audio track's mixer filters, written the way Kdenlive writes a neutral track: 0 dB, centred, disabled. An enabled
# track `panner` crashed Kdenlive 26.08.3 (MLT 7.43.0) within seconds of opening the project, in mlt_frame_get_audio
# (issue #115), and the old `level` 1 was +1 dB on every audio track (MLT reads `level` in dB).
TRACK_AUDIO_FILTERS = ('<filter mlt_service="volume">' + prop("internal_added", 237) + prop("level", 0)
                       + prop("kdenlive_id", "volume") + prop("disable", 1) + "</filter>"
                       '<filter mlt_service="panner">' + prop("internal_added", 237) + prop("channel", -1)
                       + prop("start", 0.5) + prop("kdenlive_id", "audiopan") + prop("disable", 1) + "</filter>")


def tc(frames, fps):
    ms = round(frames * 1000 / fps)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"

def probe(path):
    """(has_audio, has_video, frames_at_fps_or_None_seconds). Falls back to assumptions without ffprobe."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration",
                              "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
        j = json.loads(out)
        kinds = {s["codec_type"] for s in j.get("streams", [])}
        dur = float(j.get("format", {}).get("duration") or 0) or None
        return "audio" in kinds, "video" in kinds, dur
    except Exception:
        return True, True, None

def interp(pts, t):
    """piecewise-linear value of [(t, v)...] at t"""
    pts = sorted(pts)
    if t <= pts[0][0]: return pts[0][1]
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t <= t1:
            return v0 if t1 == t0 else v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return pts[-1][1]

def music_curve(m, dur, clip_ranges):
    """dB-level keyframes [(sec, dB)] = gain + fades + duck (additive dB, floor -60)."""
    gain = m.get("gain_db", 0)
    fi, fo = m.get("fade_in", 0), m.get("fade_out", 0)
    floor = -60.0
    fade = [(0, floor - gain if fi else 0), (fi, 0), (dur - fo, 0), (dur, floor - gain if fo else 0)]
    duck = []
    for d in m.get("duck", []):
        c = clip_ranges[d["under"]]
        a, r, amt = d.get("attack", 0.2), d.get("release", 0.5), d["amount_db"]
        duck += [(c[0] - a, 0), (c[0], amt), (c[1], amt), (c[1] + r, 0)]
    duck = sorted(set(duck)) or [(0, 0)]
    times = sorted({0, dur} | {t for t, _ in fade} | {t for t, _ in duck if 0 <= t <= dur})
    return [(t, max(floor, gain + interp(fade, t) + interp(duck, t))) for t in times]

def generate(edit, media_dir, kver, mver):
    W, H, fps = edit["width"], edit["height"], edit["fps"]
    F = lambda s: round(s * fps)
    media = {m["id"]: m for m in edit["media"]}
    info = {}
    for m in media.values():
        p = Path(media_dir) / m["file"]
        if not p.exists(): sys.exit(f"missing media {p}")
        a, v, d = probe(p)
        info[m["id"]] = dict(path=str(p.resolve()), has_audio=a, has_video=v, dur=d,
                             size=p.stat().st_size, kid=None)
    seq_uuid = "{" + str(uuid.uuid4()) + "}"
    doc_uuid = "{" + str(uuid.uuid4()) + "}"
    nid = [1]
    def newid():
        nid[0] += 1; return nid[0]
    out, defs = [], []   # defs: producers/chains (before playlists)

    # ---- bin entries (one chain per media) ----
    bin_entries = []
    for mid, m in media.items():
        i = info[mid]; i["kid"] = newid(); k = i["kid"]
        i["bin"] = f"chain{k}"
        kind = m["kind"]
        ctype = {"audio": 1, "image": 5}.get(kind, 3 if i["has_audio"] else 2)
        i["ctype"] = ctype
        dur_f = F(i["dur"]) if i["dur"] and kind != "image" else F(5)
        i["frames"] = dur_f
        body = [prop("length", dur_f), prop("eof", "pause"), prop("resource", i["path"]),
                prop("mlt_service", "qimage" if kind == "image" else "avformat-novalidate"),
                prop("seekable", 1), prop("kdenlive:clipname", Path(m["file"]).name),
                prop("kdenlive:id", k), prop("kdenlive:folderid", -1), prop("kdenlive:clip_type", ctype),
                prop("kdenlive:control_uuid", i.setdefault("cu", "{" + str(uuid.uuid4()) + "}")),
                prop("kdenlive:file_size", i["size"]), prop("kdenlive:duration", tc(dur_f, fps)),
                prop("kdenlive:monitorPosition", 0)]
        if kind == "image": body += [prop("ttl", 1), prop("aspect_ratio", 1), prop("meta.media.progressive", 1)]
        else: body += [prop("audio_index", 1 if kind == "audio" else (1 if i["has_audio"] else -1)),
                       prop("video_index", 0 if kind != "audio" else -1)]
        tag = "producer" if kind == "image" else "chain"
        defs.append(f'<{tag} id="{i["bin"]}" in="0" out="{dur_f - 1}">' + "".join(body) + f"</{tag}>")
        bin_entries.append(f'<entry in="0" out="{dur_f - 1}" producer="{i["bin"]}"/>')

    def inst(mid, role, label):
        """Timeline entries reference the bin producer itself (Kdenlive matches timeline clips to bin clips by
        producer id); audio/video separation is done by the track's hide= attribute."""
        return info[mid]["bin"]

    def cover_rect(mid, scale, px, py):
        """qtblend rect string for a still, fit=cover, scale, pan (fractions of frame)."""
        iw, ih = 2400, 1600
        try:
            o = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                "stream=width,height", "-of", "csv=p=0", info[mid]["path"]],
                               capture_output=True, text=True, check=True).stdout.strip().split(",")
            iw, ih = int(o[0]), int(o[1])
        except Exception: pass
        fit = max(W / iw, H / ih)
        w, h = iw * fit * scale, ih * fit * scale
        return round(W / 2 + px * W - w / 2), round(H / 2 + py * H - h / 2), round(w), round(h)

    clips = {c["id"]: c for c in edit["clips"]}
    clip_ranges = {c["id"]: (c["start"], c["start"] + c["duration"]) for c in edit["clips"]}
    total = max(max((e for _, e in clip_ranges.values()), default=0),
                max((t["start"] + t["duration"] for t in edit.get("titles", [])), default=0),
                edit["music"]["start"] + edit["music"]["duration"] if edit.get("music") else 0,
                max((x["start"] + x["duration"] for x in edit.get("sfx", [])), default=0))
    total_f = F(total)

    # ---- track models: lists of segments {playlist, start_f, in_f, out_f, producer, filters} ----
    # tracks by MLT index
    tracks = {1: dict(name="A1", audio=True), 2: dict(name="A2", audio=True),
              3: dict(name="V1", audio=False), 4: dict(name="V2", audio=False)}
    if any(c["track"] == "V3" for c in edit["clips"]):      # rendered overlays: their own track above titles
        tracks[5] = dict(name="V3", audio=False)
    for t in tracks.values(): t["seg"] = []; t["trans"] = []
    mixes = {x["to"]: x for x in edit.get("transitions", [])}
    mix_from = {x["from"]: x for x in edit.get("transitions", [])}

    def add_seg(tr, pl, start, in_f, n, prod, filters=(), extra=()):
        tracks[tr]["seg"].append(dict(pl=pl, start=start, in_f=in_f, n=n, prod=prod,
                                      filters=list(filters), extra=list(extra)))

    for c in edit["clips"]:
        m = media[c["media"]]; i = info[c["media"]]
        start, n, in_f = F(c["start"]), F(c["duration"]), F(c.get("in", 0))
        vtrack = {"V1": 3, "V2": 4, "V3": 5}[c["track"]]
        vf = []
        if m["kind"] == "image" and c.get("keyframes"):
            kf = c["keyframes"]
            ts = sorted({k["t"] for ch in kf.values() for k in ch})
            ev = lambda ch, t, d: interp([(k["t"], k["v"]) for k in kf[ch]], t) if ch in kf else d
            rect = ";".join(f"{F(t)}={'%d %d %d %d' % cover_rect(c['media'], ev('scale', t, 1), ev('pan_x', t, 0), ev('pan_y', t, 0))} 1"
                            for t in ts)
            vf.append(f'<filter mlt_service="qtblend" in="{in_f}" out="{in_f + n - 1}">' + prop("kdenlive_id", "qtblend")
                      + prop("rect", rect) + prop("rotation", 0) + prop("compositing", 0) + prop("distort", 0)
                      + prop("kdenlive:kfrhidden", 0) + "</filter>")
        elif m["kind"] == "image":
            x, y, w, h = cover_rect(c["media"], 1, 0, 0)
            vf.append(f'<filter mlt_service="qtblend" in="{in_f}" out="{in_f + n - 1}">' + prop("kdenlive_id", "qtblend")
                      + prop("rect", f"0={x} {y} {w} {h} 1") + prop("rotation", 0) + prop("compositing", 0) + "</filter>")
        static_vf = []
        if m["kind"] == "video" and c.get("fit") == "cover":   # constant rect: safe on both halves of a mix
            x, y, w, h = cover_rect(c["media"], 1, 0, 0)
            static_vf = vf = [f'<filter mlt_service="qtblend" in="{in_f}" out="{in_f + n - 1}">'
                              + prop("kdenlive_id", "qtblend") + prop("rect", f"0={x} {y} {w} {h} 1")
                              + prop("rotation", 0) + prop("compositing", 0) + "</filter>"]
        has_aud = c.get("audio") and i["has_audio"] and m["kind"] == "video"
        label = c["id"]
        vprod = inst(c["media"], "v", label)
        aprod = None   # clip audio stays on its video track (no shared producer across tracks)
        if c["id"] in mixes:      # incoming clip: overlapped head on playlist 1, tail on playlist 0
            x = mixes[c["id"]]; d = F(x["duration"])
            add_seg(vtrack, 1, start, in_f, d, vprod, static_vf, [prop("kdenlive:mixcut", d)])
            add_seg(vtrack, 0, start + d, in_f + d, n - d, vprod, vf)
            if aprod:
                add_seg(2, 1, start, in_f, d, aprod, [], [prop("kdenlive:mixcut", d)])
                add_seg(2, 0, start + d, in_f + d, n - d, aprod)
            tracks[vtrack]["trans"].append(("luma", start, d))
            if has_aud: tracks[vtrack]["trans"].append(("mix", start, d))
        else:
            add_seg(vtrack, 0, start, in_f, n, vprod, vf)
            if aprod: add_seg(2, 0, start, in_f, n, aprod)

    # titles
    title_ids = []
    for t in edit.get("titles", []):
        k = newid(); n = F(t["duration"]); pid = f"title{k}"
        col = t.get("color", "#ffffff").lstrip("#")
        rgba = ",".join(str(int(col[j:j + 2], 16)) for j in (0, 2, 4)) + ",255"
        size = t.get("size", 120)
        px = W / 2 + t.get("pos", {}).get("x", 0) * W
        py = H / 2 + t.get("pos", {}).get("y", 0) * H
        bw = int(W * 0.9)
        xml = (f'<kdenlivetitle LC_NUMERIC="C" width="{W}" height="{H}" out="{n - 1}">'
               f'<item type="QGraphicsTextItem" z-index="0"><position x="{px - bw / 2:.0f}" y="{py - size * 0.6:.0f}">'
               f'<transform>1,0,0,0,1,0,0,0,1</transform></position>'
               f'<content font="{esc(t.get("font", "Helvetica"))}" font-pixel-size="{size}" font-italic="0" font-underline="0" '
               f'letter-spacing="0" line-spacing="0" shadow="0;#64000000;3;3;3" font-outline-color="0,0,0,255" font-outline="0" '
               f'font-color="{rgba}" font-weight="700" tab-width="80" box-width="{bw}" box-height="{int(size * 1.3)}" alignment="4">'
               f'{esc(t["text"])}</content></item><startviewport rect="0,0,{W},{H}"/><endviewport rect="0,0,{W},{H}"/>'
               f'<background color="0,0,0,0"/></kdenlivetitle>')
        defs.append(f'<producer id="{pid}" in="0" out="{n - 1}">' + prop("length", n) + prop("eof", "pause")
                    + prop("resource", "") + prop("meta.media.progressive", 1) + prop("aspect_ratio", 1)
                    + prop("mlt_service", "kdenlivetitle") + prop("kdenlive:duration", tc(n, fps))
                    + prop("kdenlive:clipname", t["text"]) + prop("kdenlive:customname", t["text"]) + prop("xmldata", xml)
                    + prop("kdenlive:id", k) + prop("kdenlive:folderid", -1) + prop("kdenlive:clip_type", 2)
                    + prop("kdenlive:control_uuid", "{" + str(uuid.uuid4()) + "}") + prop("force_reload", 0)
                    + prop("transparency", 0) + "</producer>")
        bin_entries.append(f'<entry in="0" out="{n - 1}" producer="{pid}"/>')
        ent, ex = t.get("entrance"), t.get("exit")
        kfs = []
        e_f = F(ent["duration"]) if ent else 0
        x_f = F(ex["duration"]) if ex else 0
        up = round(H * 0.12)
        if ent: kfs += [(0, (0, up, W, H, 0)), (e_f, (0, 0, W, H, 1))]
        else: kfs += [(0, (0, 0, W, H, 1))]
        if ex: kfs += [(n - 1 - x_f, (0, 0, W, H, 1)), (n - 1, (0, 0, W, H, 0))]
        rect = ";".join(f"{f}=" + " ".join(str(x) for x in v) for f, v in kfs)
        flt = (f'<filter mlt_service="qtblend" in="0" out="{n - 1}">' + prop("kdenlive_id", "qtblend") + prop("rect", rect)
               + prop("rotation", 0) + prop("compositing", 0) + prop("distort", 0) + "</filter>")
        add_seg(4 if t["track"] == "V2" else 3, 0, F(t["start"]), 0, n, pid, [flt])

    # music
    m = edit.get("music")
    if m:
        mn, ms = F(m["duration"]), F(m["start"])
        mprod = inst(m["media"], "a", m["id"])
        pts = music_curve(m, m["duration"], clip_ranges)
        lvl = ";".join(f"{F(t)}={v:.2f}" for t, v in pts)
        mf = (f'<filter mlt_service="volume" in="{F(m.get("in", 0))}" out="{F(m.get("in", 0)) + mn - 1}">'
              + prop("kdenlive_id", "volume") + prop("level", lvl) + prop("kdenlive:collapsed", 0) + "</filter>")
        add_seg(1, 0, ms, F(m.get("in", 0)), mn, mprod, [mf])

    # sound effects: the second lane of A1, each at its own gain
    for s_ in edit.get("sfx", []):
        sn = max(1, F(s_["duration"]))
        sf = (f'<filter mlt_service="volume" in="{F(s_.get("in", 0))}" out="{F(s_.get("in", 0)) + sn - 1}">'
              + prop("kdenlive_id", "volume") + prop("level", f"0={s_.get('gain_db', 0):.2f}") + "</filter>")
        add_seg(1, 1, F(s_["start"]), F(s_.get("in", 0)), sn, inst(s_["media"], "a", s_["id"]), [sf])

    # ---- playlists + track tractors ----
    pl_xml, tr_xml, seq_tracks, seq_trans = [], [], [], []
    pid_counter = [0]
    for idx in sorted(tracks):
        t = tracks[idx]
        tp = []
        for pl in (0, 1):
            pname = f"playlist{pid_counter[0]}"; pid_counter[0] += 1
            segs = sorted([s for s in t["seg"] if s["pl"] == pl], key=lambda s: s["start"])
            body, cur = [], 0
            for s in segs:
                if s["start"] < cur:
                    raise ValueError(f"{t['name']}: entries overlap at frame {s['start']} (lane ends at {cur})")
                if s["start"] > cur: body.append(f'<blank length="{s["start"] - cur}"/>')
                body.append(f'<entry in="{s["in_f"]}" out="{s["in_f"] + s["n"] - 1}" producer="{s["prod"]}">'
                            + prop("kdenlive:id", newid()) + "".join(s["extra"]) + "".join(s["filters"]) + "</entry>")
                cur = s["start"] + s["n"]
            pl_xml.append(f'<playlist id="{pname}">' + (prop("kdenlive:audio_track", 1) if t["audio"] else "")
                          + "".join(body) + "</playlist>")
            tp.append(pname)
        tid = f"tractor_{t['name']}"
        hide = "video" if t["audio"] else "none"
        trans = []
        for kind, st, d in t["trans"]:
            if kind == "luma":
                trans.append(f'<transition mlt_service="luma" in="{st}" out="{st + d - 1}" a_track="0" b_track="1">'
                             + prop("resource", "") + prop("softness", 0) + prop("reverse", 0) + prop("alpha_over", 0)
                             + prop("kdenlive_id", "dissolve") + prop("kdenlive:mixcut", d) + "</transition>")
            else:
                trans.append(f'<transition mlt_service="mix" in="{st}" out="{st + d - 1}" a_track="0" b_track="1">'
                             + prop("start", 0) + prop("end", 1) + prop("accepts_blanks", 1) + prop("sum", 1)
                             + prop("always_active", 0) + prop("kdenlive_id", "mix") + "</transition>")
        tr_xml.append(f'<tractor id="{tid}" in="0" out="{total_f - 1}">'
                      + prop("kdenlive:trackheight", 67) + prop("kdenlive:timeline_active", 1)
                      + prop("kdenlive:collapsed", 0) + prop("kdenlive:track_name", t["name"])
                      + (prop("kdenlive:audio_track", 1) if t["audio"] else "")
                      + "".join(f'<track producer="{x}"' + (f' hide="{hide}"' if hide != "none" else "") + "/>" for x in tp)
                      + "".join(trans)
                      + (TRACK_AUDIO_FILTERS if t["audio"] else "") + "</tractor>")
        seq_tracks.append(f'<track producer="{tid}"/>')
    # sequence-level transitions: audio mix per audio track; qtblend composite per video track
    for b in sorted(tracks):
        seq_trans.append(f'<transition mlt_service="mix" a_track="0" b_track="{b}" always_active="1" sum="1">'
                         + prop("internal_added", 237) + prop("kdenlive_id", "mix") + "</transition>")
    # composite V1 onto black, V2 onto result (full length; titles/images carry own alpha)
    for b in sorted(i for i in tracks if not tracks[i]["audio"]):
        seq_trans.append(f'<transition mlt_service="qtblend" a_track="0" b_track="{b}" in="0" out="{total_f - 1}">'
                         + prop("compositing", 0) + prop("distort", 0) + prop("rotate_center", 0)
                         + prop("internal_added", 237) + prop("kdenlive_id", "qtblend") + "</transition>")

    black = (f'<producer id="producer_black" in="0" out="{total_f - 1}">' + prop("length", total_f + 1)
             + prop("eof", "pause") + prop("resource", "black") + prop("aspect_ratio", 1)
             + prop("mlt_service", "color") + prop("kdenlive:playlistid", "black_track")
             + prop("mlt_image_format", "rgba") + prop("set.test_audio", 0) + "</producer>")
    seq = (f'<tractor id="{seq_uuid}" in="0" out="{total_f - 1}">' + prop("kdenlive:uuid", seq_uuid)
           + prop("kdenlive:clipname", edit.get("name", "Sequence 1")) + prop("kdenlive:duration", tc(total_f, fps))
           + prop("kdenlive:maxduration", total_f) + prop("kdenlive:producer_type", 17)
           + prop("kdenlive:control_uuid", seq_uuid) + prop("kdenlive:id", newid())
           + prop("kdenlive:folderid", 2) + prop("kdenlive:sequenceproperties.hasAudio", 1)
           + prop("kdenlive:sequenceproperties.hasVideo", 1) + prop("kdenlive:sequenceproperties.tracksCount", len(tracks))
           + prop("kdenlive:sequenceproperties.verticalzoom", 1) + prop("kdenlive:sequenceproperties.zonein", 0)
           + prop("kdenlive:sequenceproperties.zoneout", total_f) + prop("kdenlive:sequenceproperties.zoom", 8)
           + prop("kdenlive:sequenceproperties.position", 0) + prop("kdenlive:sequenceproperties.scrollPos", 0)
           + prop("kdenlive:sequenceproperties.groups", "[]") + prop("kdenlive:sequenceproperties.activeTrack", 3)
           + '<track producer="producer_black"/>' + "".join(seq_tracks) + "".join(seq_trans) + "</tractor>")
    ptr = (f'<tractor id="tractor_project" in="0" out="{total_f - 1}">' + prop("kdenlive:projectTractor", 1)
           + f'<track in="0" out="{total_f - 1}" producer="{seq_uuid}"/></tractor>')
    binpl = ('<playlist id="main_bin">' + prop("kdenlive:folder.-1.2", "Sequences") + prop("kdenlive:sequenceFolder", 2)
             + prop("kdenlive:docproperties.version", "1.1") + prop("kdenlive:docproperties.kdenliveversion", kver)
             + prop("kdenlive:docproperties.uuid", seq_uuid) + prop("kdenlive:docproperties.documentid", str(int(uuid.uuid4().int % 10**13)))
             + prop("kdenlive:docproperties.opensequences", seq_uuid) + prop("kdenlive:docproperties.activetimeline", seq_uuid)
             + prop("kdenlive:docproperties.enableTimelineZone", 0) + prop("kdenlive:docproperties.enableexternalproxy", 0)
             + prop("kdenlive:docproperties.audioChannels", 2) + prop("kdenlive:docproperties.previewextension", "")
             + prop("kdenlive:docproperties.profile", "atsc_1080p_30") + prop("kdenlive:docproperties.documentnotes", "")
             + prop("kdenlive:docproperties.generateproxy", 0) + prop("kdenlive:docproperties.generateimageproxy", 0)
             + prop("kdenlive:docproperties.sessionid", str(uuid.uuid4()))
             + prop("xml_retain", 1) + f'<entry in="0" out="{total_f - 1}" producer="{seq_uuid}"/>'
             + "".join(bin_entries) + "</playlist>")
    profile = (f'<profile description="HD 1080p {fps} fps" width="{W}" height="{H}" progressive="1" '
               f'sample_aspect_num="1" sample_aspect_den="1" display_aspect_num="{W // math.gcd(W, H)}" '
               f'display_aspect_den="{H // math.gcd(W, H)}" frame_rate_num="{fps}" frame_rate_den="1" colorspace="709"/>')
    doc = ('<?xml version="1.0" encoding="utf-8"?>\n'
           f'<mlt LC_NUMERIC="C" version="{mver}" title="{esc(edit.get("name", "project"))}" producer="tractor_project">\n'
           + "\n".join([profile, black] + defs + pl_xml + tr_xml + [seq, binpl, ptr]) + "\n</mlt>\n")
    return doc

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("edit"); ap.add_argument("out")
    ap.add_argument("--media-dir", required=True)
    ap.add_argument("--kdenlive-version", default="26.08.3")
    ap.add_argument("--mlt-version", default="7.43.0")
    ap.add_argument("--variant", choices=["h16x9", "v9x16"], help="Benchmark 001 edit lists: build that aspect (see kdenlive_bench001.py)")
    ap.add_argument("--gain-db", type=float, default=0.0)
    a = ap.parse_args()
    edit = json.loads(Path(a.edit).read_text())
    if a.variant or "variants" in edit:   # Wave 03 benchmark edit list: delegate to the full native mapper
        import kdenlive_bench001
        doc = kdenlive_bench001.generate(edit, a.variant or "h16x9", a.media_dir, a.kdenlive_version, a.mlt_version, a.gain_db)
        Path(a.out).write_text(doc, encoding="utf-8"); print(f"wrote {a.out} ({len(doc)} bytes)"); return
    doc = generate(edit, a.media_dir, a.kdenlive_version, a.mlt_version)
    Path(a.out).write_text(doc, encoding="utf-8")   # the ONE write
    print(f"wrote {a.out} ({len(doc)} bytes)")

if __name__ == "__main__":
    main()
