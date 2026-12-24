#!/usr/bin/env python3
"""Native finish: export a sequence from Premiere, measure loudness, apply a gain-only correction in Premiere,
re-export and verify. Standard library plus ffmpeg/ffprobe.

Run only by the single Premiere operator holding the Premiere lease, after `session.py preflight` said ready.

  native_finish.py --project ROOT --expect-project "My Film.prproj" --sequence "Film v07" --out /abs/Film_v07.mp4
                   --target -16.5 [--tp -2.0] [--tol 0.5] [--preset "H264 Match Source - High bitrate"] [--rounds 3]
                   [--max-track-gain 6] [--save] [--correct auto|export] [--gate cut|final|proof|none]

Loudness is the last step and gain-only: the same dB offset goes on every audio track's volume (set_track_volume,
relative to its current value), so the mix balance is unchanged. If true peak would exceed --tp, the offset is
reduced and the shortfall reported; no limiter is added. If a track would pass --max-track-gain, the offset is
reduced for every track alike. The reported numbers are always measured on the file delivered.

One full export is the aim. A loudness correction does not change the picture, so by default (--correct auto) the
same gain that goes on the tracks is applied to the export just made: the picture stream is copied bit for bit and
checked, the sound is encoded at 320 kb/s. Premiere exports the whole film again only when a gain cannot repair the
file (the mix already reaches full scale: the samples are clipped), when the export is not MP4/MOV, when the picture check fails, for a guided build, or with
--correct export. A peak-limited correction aims PEAK_MARGIN under the ceiling and a remainder under --tol is left
alone: 0.1 dB used to cost another export of the film.

The delivered file then goes through review_gate.py (technical, sound, picture and lessons) as --gate cut. What is
missing is printed; the exit code still reports the export.

Exports never overwrite: each round writes a new file (<out>.r1.mp4, <out>.r2.mp4 ...) and an existing --out or
round file stops the run. The last round becomes --out. Writes <out>.qa.json. Measured only: listening stays
with the director.

Musical metadata is checked before the first export: with --song-manifest (default
<project>/.film-editor/song-manifest.json when it exists) and the sequence's native-builder --plan(s), every on-screen
song title must sit over audio the manifest maps to that song, never over an unresolved or merely probable song, and
one clip segment must not be titled differently in two plans (song_manifest.py check). Problems refuse the export
(exit 2) unless --allow-title-mismatch "REASON" is given on the director's word; the reason goes into the QA file.
A manifest without --plan is a warning, recorded in the QA file.

Before each export, each track adjustment and the save, the operator rechecks its lease, the exact open project
path, and the active sequence name and ID. A changed identity stops the finish with exit 7. A script that chains several
builds or finishes must stop at the first exit 7 (premiere.md §6b).

Exit codes: 0 delivered within target, 1 usage, 2 refused or tool failed, 3 connector not configured, 4 timeout,
5 server/panel failure, 6 exported but loudness or true peak outside target, 7 lease or project check failed.
"""
import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_qa import audio_measurement_error, parse_ebur128_summary  # noqa: E402
import premiere_client as prc  # noqa: E402
import audio_master  # noqa: E402
import song_manifest  # noqa: E402
import storage  # noqa: E402
import storage_plan  # noqa: E402
from native_build import (BuildError, assumed_lease, check_lease, check_open_project, read_generation,  # noqa: E402
                          save_and_verify, timeline_fingerprint)


PEAK_MARGIN = 0.2          # dB under the ceiling for a peak-limited correction: AAC moves the peak a little
CLIPPED_TP = -0.1          # an export peaking here has clipped samples that no later gain can restore


def measure(path):
    """Integrated loudness (LUFS), loudness range (LU) and true peak (dBTP) with ffmpeg's ebur128."""
    try:
        result = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "level+info", "-xerror",
                                 "-abort_on", "empty_output", "-i", str(path), "-vn", "-sn", "-dn",
                                 "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True)
    except FileNotFoundError:
        raise BuildError("ffmpeg is not installed: the export exists but cannot be measured", 2)
    error = audio_measurement_error(result.returncode, result.stderr)
    if error:
        raise BuildError(f"could not measure {path}. {error}", 2)
    summary = parse_ebur128_summary(result.stderr)
    if summary is None or summary["LRA"] is None:
        raise BuildError(f"could not measure {path}: incomplete EBU R128 summary", 2)
    if summary["TP"] == -math.inf:
        raise BuildError(f"could not finish {path}: the measured audio stream is digitally silent", 2)
    if not all(math.isfinite(value) for value in summary.values()):
        raise BuildError(f"could not measure {path}: incomplete EBU R128 summary", 2)
    return summary


def probe(path):
    if not shutil.which("ffprobe"):
        return {"duration": None, "streams": [], "note": "ffprobe not installed"}
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True).stdout
    j = json.loads(out or "{}")
    return {"duration": float(j.get("format", {}).get("duration", 0)), "streams": j.get("streams", [])}


def correction(measured, target, tp_max, tol):
    """The gain offset (dB) to apply next, and why it was limited. 0.0 means done."""
    off = target - measured["I"]
    if abs(off) <= tol and measured["TP"] <= tp_max:
        return 0.0, None
    note = None
    if measured["TP"] + off > tp_max:
        limited = tp_max - measured["TP"]
        note = f"true peak limits the offset to {limited:+.2f} dB of the {off:+.2f} dB needed"
        reached = measured["I"] + limited - PEAK_MARGIN
        if measured["TP"] <= tp_max and (limited <= PEAK_MARGIN or (limited <= tol and reached < target - tol)):
            return 0.0, note                     # inside the ceiling already: what is left is not worth a new export
        off = limited - PEAK_MARGIN
    return (0.0 if abs(off) < 0.05 else round(off, 2)), note


def gain_copy(src, out, off):
    """OUT = SRC with OFF dB on the sound and the same picture, or None (and why) when Premiere has to export again."""
    if src.suffix.lower() not in (".mp4", ".mov", ".m4v"):
        return None, "not an MP4/MOV export"
    if out.exists() or out.is_symlink():
        raise BuildError(f"{out} appeared during the run: exports are never overwritten", 1)
    try:
        sound = audio_master.probe(src)["audio"] or {}
        if sound.get("codec") != "aac" or (sound.get("channels") or 0) > 2:
            return None, f"its sound is {sound.get('codec')}, {sound.get('channels')} channels: not a stereo AAC delivery"
        audio_master.encode(src, out, f"volume={off:.2f}dB", "320k")
        picture = audio_master.video_md5(src)
        if picture and picture == audio_master.video_md5(out):
            return out, None
        why = "the copied picture is not identical"
    except (audio_master.Refused, audio_master.Rejected) as e:
        why = str(e)
    out.unlink(missing_ok=True)                  # our own round file, just written
    return None, why


def review(a, out):
    """Run the review gate on the delivered file. A problem here is printed, never turned into the export's result."""
    root = a.gate_project or a.project
    try:
        p = subprocess.run([sys.executable, str(Path(__file__).with_name("review_gate.py")), "check", "--project", str(root),
                            "--export", str(out), "--kind", a.gate, "--platform", a.gate_platform,
                            *(["--fps", f"{a.gate_fps:g}"] if a.gate_fps else []),
                            *(x for r in a.gate_black_ok for x in ("--black-ok", r))],
                           capture_output=True, text=True, timeout=1800)
        print(p.stdout.rstrip() or p.stderr.rstrip()[-600:])
    except (OSError, subprocess.SubprocessError) as e:
        print(f"native_finish: the review gate did not run ({e}); run review_gate.py check before showing the film",
              file=sys.stderr)


def deliver(src, out):
    """Move our own round file to --out without ever replacing a file there, also on exFAT (no hard links, no
    exclusive rename). --out only ever appears complete; see exclusive_publish."""
    try:
        storage_plan.publish_output(src, out)
    except FileExistsError:
        raise BuildError(f"{out} appeared during the run; the result stays at {src}", 1)


def round_path(out, n):
    return out.with_name(f"{out.stem}.r{n}{out.suffix}")


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def guided_inputs(a, out):
    root = Path(a.project).resolve()
    plan = root / "editing" / "plan.json"
    project = root / a.expect_project
    receipt = Path(a.guided_build_report).resolve()
    if (not a.save or a.retention != "report" or project.parent != root or project.resolve() != project
            or [Path(p).resolve() for p in a.plan] != [plan] or plan.resolve() != plan
            or receipt.parent != root / ".film-editor" / "handoff" / "native"
            or out.resolve().parent != root / "exports" or not receipt.name.endswith(".build.json")):
        raise BuildError("guided finish requires its native build report, editing/plan.json, --save and --retention report", 2)
    raw = receipt.read_bytes()
    try:
        report = json.loads(raw)
    except ValueError as exc:
        raise BuildError("the guided build report is unreadable", 2) from exc
    if (not isinstance(report, dict) or report.get("saved") is not True or report.get("readback_problems") != []
            or report.get("sequence") != a.sequence or report.get("plan") != str(plan)):
        raise BuildError("the guided build report lacks a matching verified save and readback", 2)
    guided = report.get("guided")
    if (not isinstance(guided, dict) or guided.get("project") != str(project)
            or guided.get("export") != str(out.resolve()) or guided.get("plan_sha256") != file_sha256(plan)
            or guided.get("project_sha256") != file_sha256(project) or not guided.get("sequence_id")):
        raise BuildError("the guided plan, output or saved project differs from the native build", 2)
    for field in ("plan_subject_sha256", "timeline_sha256"):
        digest = guided.get(field)
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise BuildError(f"the guided build report lacks a valid {field}", 2)
    return guided, hashlib.sha256(raw).hexdigest()


def check_guided_decision(a, guided):
    """The live handoff must still authorize this exact plan and edition at each finish boundary."""
    if guided is None or guided.get("evidence_level") != "native":
        return
    from handoff import guided_native_build
    try:
        paths, _, plan_sha = guided_native_build(a.project, guided["plan_subject_sha256"], a.sequence, a.plan[0],
                                                 a.guided_build_report, a.expect_project)
    except (OSError, ValueError) as exc:
        raise BuildError(f"the guided finish is no longer authorized: {exc}", 7) from exc
    if guided["plan_sha256"] != plan_sha or guided["export"] != str(paths.export):
        raise BuildError("the current guided finish plan or export changed", 7)


def music_check(a):
    """Song-title consistency before export. Returns notes for the QA file; raises BuildError(2) on problems
    without --allow-title-mismatch."""
    manifest = Path(a.song_manifest) if a.song_manifest else Path(a.project) / ".film-editor" / "song-manifest.json"
    if not manifest.is_file():
        if a.song_manifest:
            raise BuildError(f"song manifest not found: {manifest}", 1)
        return []
    if not a.plan:
        if not a.allow_title_mismatch:
            raise BuildError(f"{manifest} exists but no --plan was given, so song titles cannot be checked: pass the "
                             "sequence's --plan, or --allow-title-mismatch REASON on the director's word", 2)
        note = f"musical metadata NOT checked ({a.allow_title_mismatch}): {manifest} exists but no --plan was given"
        print(f"WARN  {note}", file=sys.stderr)
        return [note]
    try:
        problems = song_manifest.export_check(manifest, a.plan, a.allow_probable, sequence=a.sequence,
                                              allow_no_titles=a.no_titles)
    except song_manifest.ManifestError as e:
        raise BuildError(f"song titles cannot be checked: {e}", 2)
    if not problems:
        print(f"song titles : consistent with {manifest.name} ({len(a.plan)} plans)")
        return [f"song titles consistent with {manifest}"]
    for pr in problems:
        print(f"SONG TITLE: {pr}", file=sys.stderr)
    if not a.allow_title_mismatch:
        raise BuildError(f"{len(problems)} song-title problems: export refused (fix the titles or the manifest; "
                         "--allow-title-mismatch REASON only on the director's word)", 2)
    return [f"song-title problems exported by override ({a.allow_title_mismatch}): " + "; ".join(problems)]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True)
    ap.add_argument("--expect-project", required=True, help="the open Premiere project's name; anything else stops")
    ap.add_argument("--sequence", required=True)
    ap.add_argument("--out", required=True, help="absolute path of the delivered file (must not exist)")
    ap.add_argument("--guided-build-report", help="bind a guided finish to the exact saved native build and checked plan")
    ap.add_argument("--target", type=float, required=True, help="integrated loudness target, LUFS")
    ap.add_argument("--tp", type=float, default=-2.0, help="true-peak ceiling, dBTP")
    ap.add_argument("--tol", type=float, default=0.5)
    ap.add_argument("--preset", default="H264 Match Source - High bitrate")
    ap.add_argument("--rounds", type=int, default=3, help="maximum exports")
    ap.add_argument("--correct", choices=("auto", "export"), default="auto",
                    help="auto: loudness corrections reuse the exported picture; export: Premiere exports the film again")
    ap.add_argument("--gate", choices=("proof", "cut", "final", "none"), default="cut",
                    help="review_gate.py stage to run on the delivered file")
    ap.add_argument("--gate-platform", choices=("youtube", "reel", "square", "none"), default="none")
    ap.add_argument("--gate-fps", type=float, help="review_gate.py --fps: the film's own frame rate")
    ap.add_argument("--gate-black-ok", action="append", default=[], metavar="START-END", help="review_gate.py --black-ok")
    ap.add_argument("--gate-project", help="production folder of the gate records (default --project)")
    ap.add_argument("--max-track-gain", type=float, default=6.0, help="no track volume above this, dB")
    ap.add_argument("--save", action="store_true", help="save_project at the end (ask the director first)")
    ap.add_argument("--timeout", type=float, default=1800.0, help="seconds per call (exports block)")
    ap.add_argument("--song-manifest", help="song manifest (default <project>/.film-editor/song-manifest.json if present)")
    ap.add_argument("--plan", action="append", default=[], help="native-builder plan(s) of the exported sequence and its siblings")
    ap.add_argument("--allow-probable", action="store_true", help="probable songs may carry titles")
    ap.add_argument("--no-titles", action="store_true", help="the exported film deliberately shows no song titles")
    ap.add_argument("--allow-title-mismatch", metavar="REASON", help="export despite song-title problems (director's word)")
    ap.add_argument("--retention", choices=("auto", "off", "report", "apply"), default="auto",
                    help="native sequence retention (native_retention.py) once the review export is delivered within target: "
                         "report = plan only, apply = remove obsolete version sequences (requires --save), "
                         "auto reports pending native acceptance")
    ap.add_argument("--generation", type=int, help="the project-lease generation printed by `session.py claim` "
                    "(default: read from the project's lease at start); every lease re-check passes it")
    ap.add_argument("--assume-lease", nargs="?", const=True, default=False, help=argparse.SUPPRESS)   # fake server tests only
    storage.add_override(ap)
    a = ap.parse_args(argv)
    if a.gate_black_ok:
        import review_gate
        for r in a.gate_black_ok:
            review_gate.black_range(r)          # a typing error is told before the export, not after it
    out = Path(a.out)
    started = time.monotonic()
    try:
        if not out.is_absolute():
            raise BuildError("--out must be an absolute path")
        if a.rounds < 1:
            raise BuildError("--rounds must be at least 1")
        if a.retention == "apply" and not a.save:
            raise BuildError("--retention apply needs --save: retention saves the project first, which would save this "
                             "finish's gain changes without the director's go-ahead. Pass --save (after asking), or "
                             "--retention report", 1)
        outputs = [out, *(round_path(out, n) for n in range(1, a.rounds + 1))]
        clash = [str(p) for p in outputs + [Path(f"{p}.round.json") for p in outputs[1:]]
                 if p.exists() or p.is_symlink()]
        if clash:
            raise BuildError(f"would overwrite {', '.join(clash)}: exports are never overwritten; bump the version")
        prc.require_storage_ready(a.project, "export_sequence")
        music_notes = music_check(a)
        storage.gate_or_exit(out.parent, "export", override=a.storage_override, project=a.project)
        out.parent.mkdir(parents=True, exist_ok=True)
        generation = a.generation if a.generation is not None else read_generation(a.project)
        lease = assumed_lease(a.assume_lease) if a.assume_lease else (lambda: check_lease(a.project, generation))
        if lease:
            lease()                           # at the start, and again before every export and every correction
        guided_qa = {}
        guided = None
        if a.guided_build_report:
            guided, guided_qa["guided_build_sha256"] = guided_inputs(a, out)
            check_guided_decision(a, guided)
        with prc.open_client(a.project, a.timeout) as s:
            connected, _ = s.status(wait=15)
            if not connected:
                raise prc.ClientError(prc.NOT_CONNECTED, 5)
            if guided:
                level = "simulated" if a.assume_lease or prc.simulated_connector(s) else "native"
                if guided.get("evidence_level") != level:
                    raise BuildError("the guided build evidence level differs from the finish environment", 7)
                guided_qa["evidence_level"] = level
            project_info = check_open_project(s.call_json, a.expect_project, a.project)
            seqs = [q for q in s.call_json("get_sequences") if q["name"] == a.sequence]
            if len(seqs) != 1:
                raise BuildError(f"{len(seqs)} sequences named {a.sequence!r}", 1)
            sq = seqs[0]
            if guided and (project_info["path"] != guided["project"] or str(sq.get("id")) != guided["sequence_id"]):
                raise BuildError("the project or sequence differs from the guided build", 7)
            if not sq.get("id"):
                raise BuildError(f"{a.sequence!r} has no verified sequence ID", 7)
            if not sq.get("audioTracks"):
                raise BuildError(f"{a.sequence!r} has no audio tracks: nothing to measure or correct", 1)

            def check_target(require_active=True):
                check_guided_decision(a, guided)
                if lease:
                    lease()
                current = check_open_project(s.call_json, a.expect_project, a.project)
                if current["path"] != project_info["path"]:
                    raise BuildError("the open project path changed during the finish", 7)
                if require_active:
                    active = s.call_json("get_active_sequence") or {}
                    if active.get("id") != sq["id"] or active.get("name") != a.sequence:
                        raise BuildError("the active sequence changed during the finish", 7)

            def check_timeline():
                check_target()
                inventory = s.call_json("get_timeline_clips", trackType="all")
                clips = inventory.get("clips") if isinstance(inventory, dict) else None
                if (not isinstance(clips, list) or not clips or inventory.get("sequence") != a.sequence
                        or any(not isinstance(clip, dict) or not clip.get("clipId") for clip in clips)
                        or timeline_fingerprint(clips) != guided["timeline_sha256"]):
                    raise BuildError("the live timeline differs from the guided build", 7)
                check_target()

            check_target(require_active=False)
            s.call_json("set_active_sequence", sequence=sq["id"])
            rounds, notes, applied = [], list(music_notes), 0.0
            exports, copied = 0, None
            for n in range(1, a.rounds + 1):
                path = round_path(out, n)
                if guided:
                    check_timeline()
                else:
                    check_target()
                method = "gain on the exported picture" if copied else "export"
                if not copied:
                    s.call_json("export_sequence", outputPath=str(path), preset=a.preset, sequence=sq["id"])
                    exports += 1
                copied = None
                if guided:
                    check_timeline()
                if not path.is_file():
                    raise BuildError(f"export_sequence reported success but {path} does not exist", 2)
                if lease:
                    lease()
                with Path(f"{path}.round.json").open("x") as record:
                    json.dump(dict(kind="film-editor/native-export-round", sequence=a.sequence, round=n,
                                   method=method, file=str(path), sha256=file_sha256(path), bytes=path.stat().st_size), record, indent=1)
                    record.write("\n")
                m = dict(measure(path), file=str(path), method=method)
                rounds.append(m)
                print(f"round {n}: I {m['I']} LUFS · LRA {m['LRA']} LU · TP {m['TP']} dBTP")
                off, note = correction(m, a.target, a.tp, a.tol)
                if note:
                    notes.append(note)
                if off == 0.0 or n == a.rounds:
                    break
                check_target()
                current = [float(s.call_json("get_track_volume", trackIndex=i).get("volumeDb") or 0.0)
                           for i in range(sq["audioTracks"])]
                room = max(0.0, a.max_track_gain - max(current))
                if off > room:                    # only a boost can hit the ceiling; a cut is never limited
                    notes.append(f"track gain ceiling {a.max_track_gain:+g} dB limits the offset to {room:+.2f} dB")
                    off = round(room, 2)
                if abs(off) < 0.05:
                    break
                for i, cur in enumerate(current):
                    check_target()
                    s.call_json("set_track_volume", trackIndex=i, volumeDb=round(cur + off, 2))
                applied += off
                if a.correct == "auto" and not guided and m["TP"] < CLIPPED_TP:
                    copied, why = gain_copy(path, round_path(out, n + 1), off)
                    if why:
                        notes.append(f"round {n + 1} exported again from Premiere: {why}")
            if guided:
                saved = save_and_verify(s.call_json, a.expect_project, a.project, before=check_timeline, require_write=True)
                check_timeline()
                if saved["path"] != guided["project"]:
                    raise BuildError("the guided save did not write the pinned project", 7)
                guided_qa["saved_project_sha256"] = file_sha256(Path(saved["path"]))
                if (file_sha256(Path(a.guided_build_report)) != guided_qa["guided_build_sha256"]
                        or file_sha256(Path(a.plan[0])) != guided["plan_sha256"]):
                    raise BuildError("the guided build report or plan changed during the finish", 7)
                check_target()
            elif a.save:
                check_target()
                s.call_json("save_project")
            current = check_open_project(s.call_json, a.expect_project, a.project)
            same_sequence = [q for q in s.call_json("get_sequences") if q["id"] == sq["id"] and q["name"] == a.sequence]
            native = None
            if current.get("path") == project_info["path"] and len(same_sequence) == 1:
                native = {"project": str(Path(project_info["path"]).resolve()), "sequence_id": sq["id"],
                          "name": a.sequence, "width": sq.get("width"), "height": sq.get("height"),
                          "duration": sq.get("duration"), "fps": sq.get("fps")}
        check_guided_decision(a, guided)
        if guided and not native:
            raise BuildError("the guided finish could not verify its saved sequence", 7)
        final = rounds[-1]
        deliver(Path(final["file"]), out)
        final = dict(final, file=str(out))
        rounds[-1] = final
        qa = dict(sequence=a.sequence, file=str(out), preset=a.preset, target_lufs=a.target, tp_max=a.tp,
                  gain_applied_db=round(applied, 2), full_exports=exports, rounds=rounds, final=final, notes=notes,
                  loudness_ok=abs(final["I"] - a.target) <= a.tol, true_peak_ok=final["TP"] <= a.tp,
                  probe=probe(out), sha256=file_sha256(out), native_sequence=native, finished_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
                  note="Measured only. Nobody has listened: the heard verdict is the director's.", **guided_qa)
        Path(f"{out}.qa.json").write_text(json.dumps(qa, indent=1) + "\n")
        try:                                    # the count is for the studio; the film is delivered either way
            import review_gate
            review_gate.append_jsonl(review_gate.data_home() / "review-gate-events.jsonl",
                                     {"at": review_gate.now(), "event": "export", "sha256": qa["sha256"], "gate": a.gate,
                                      "production": review_gate.production_name(a.gate_project or a.project),
                                      "full_exports": exports, "seconds": round(time.monotonic() - started)})
        except Exception as e:  # noqa: BLE001
            print(f"native_finish: the export was not counted ({e})", file=sys.stderr)
        print(json.dumps({k: qa[k] for k in ("final", "gain_applied_db", "full_exports", "loudness_ok", "true_peak_ok", "notes")}))
        if a.gate != "none":
            review(a, out)
        if not (qa["loudness_ok"] and qa["true_peak_ok"]):
            return 6
        if a.retention == "off" or native is None:
            return 0
        # the review export is verified: the validated checkpoint at which obsolete native sequences may go. The export and
        # its QA are the result of this command: whatever happens below is reported, never turned into its exit code.
        import native_retention as NR
        mode = NR.resolve_mode(a.project, a.retention)
        if a.retention == "auto" and not a.save:
            mode = "report"
        try:
            if lease:
                lease()
            with prc.open_client(a.project, a.timeout) as s:
                connected, _ = s.status(wait=15)
                outcome = NR.at_checkpoint(s, a.project, a.expect_project, mode, lease=lease, protect=[a.sequence, sq["id"]],
                                           trigger="review-export") if connected \
                    else dict(mode=mode, exit=5, outcome="failed", error="the connector is not connected: retention not run")
        except (BuildError, prc.ClientError, OSError) as e:
            outcome = dict(mode=mode, exit=getattr(e, "code", 2), outcome="failed", error=f"retention not run: {e}")
        print(json.dumps({"retention": {k: outcome.get(k) for k in ("mode", "outcome", "planned_removals", "removed", "backup", "error",
                                                                       "exit", "files")}}))
        if outcome.get("exit"):
            print(f"native_finish: the export is delivered, but native sequence retention did not finish: {outcome.get('error')}",
                  file=sys.stderr)
        return 0
    except (BuildError, prc.ClientError, OSError) as e:
        print(f"native_finish: {e}", file=sys.stderr)
        return getattr(e, "code", 2)


if __name__ == "__main__":
    sys.exit(main())
