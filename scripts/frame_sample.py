#!/usr/bin/env python3
"""Single-pass analysis-frame sampling (SPLICE87 skill). Standard library + ffmpeg.

Writes small JPEGs on a regular time grid for detectors, attribute questions and contact sheets, with ONE
decode pass per clip (fps filter with start_time and round=near) instead of one seek per frame; on macOS it
tries VideoToolbox decoding first and falls back to software. Rotation is applied, so portrait phone clips are
upright. Frames are named by their time (f_<ms>.jpg), cached, and a clip already sampled is skipped.

Usage:
  frame_sample.py OUT_DIR MEDIA [MEDIA ...] [--step 1.5] [--max 24] [--size 512] [--workers 4]
  frame_sample.py OUT_DIR --media MEDIA.json ...          # {"A": "/path/clip_a.mov", ...}

OUT_DIR/<clip>/f_<t_ms>.jpg and OUT_DIR/list.txt. The step widens for long clips so that no clip yields more
than --max frames. Keep OUT_DIR outside the footage folder (the script refuses a folder named like footage).
"""
import argparse, json, os, re, shutil, subprocess, sys
from concurrent.futures import ThreadPoolExecutor


def grid(dur, step, mx):
    d = max(float(dur or 0), 0.1)
    step = max(step, d / mx)
    t, ts = min(0.4, d / 2), []
    while t < d - 0.05 and len(ts) < mx:
        ts.append(round(t, 3))
        t += step
    return ts or [round(d / 2, 3)]


def duration(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return None


def sample(clip, path, out, step, mx, size):
    d = os.path.join(out, clip)
    os.makedirs(d, exist_ok=True)
    dur = duration(path)
    if dur is None:
        return []
    ts = grid(dur, step, mx)
    want = [os.path.join(d, f'f_{int(round(t * 1000)):07d}.jpg') for t in ts]
    if all(os.path.exists(f) for f in want):
        return want
    st = ts[1] - ts[0] if len(ts) > 1 else max(dur, 0.1)
    tmp = os.path.join(d, '.tmp')
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    vf = (f"fps=fps=1/{st}:start_time={ts[0]}:round=near,"
          f"scale='if(gt(iw,ih),{size},-2)':'if(gt(iw,ih),-2,{size})'")
    base = ['-nostdin', '-v', 'error', '-i', path, '-vf', vf, '-frames:v', str(len(ts)), '-q:v', '4', '-y',
            os.path.join(tmp, '%d.jpg')]
    ok = False
    if sys.platform == 'darwin':
        ok = subprocess.run(['ffmpeg', '-hwaccel', 'videotoolbox'] + base).returncode == 0 and os.listdir(tmp)
    if not ok:
        for f in os.listdir(tmp):
            os.remove(os.path.join(tmp, f))
        subprocess.run(['ffmpeg'] + base)
    made = []
    for f, t in zip(sorted(os.listdir(tmp), key=lambda x: int(x.split('.')[0])), ts):
        dst = os.path.join(d, f'f_{int(round(t * 1000)):07d}.jpg')
        os.replace(os.path.join(tmp, f), dst)
        made.append(dst)
    shutil.rmtree(tmp, ignore_errors=True)
    return made


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('out'); ap.add_argument('files', nargs='*')
    ap.add_argument('--media', help='JSON map of clip id -> path')
    ap.add_argument('--step', type=float, default=1.5); ap.add_argument('--max', type=int, default=24)
    ap.add_argument('--size', type=int, default=512); ap.add_argument('--workers', type=int, default=4,
                    help='at most this many ffmpeg workers; the host resource broker may grant fewer (logged)')
    a = ap.parse_args()
    if not (shutil.which('ffmpeg') and shutil.which('ffprobe')):
        sys.exit('missing dependency: ffmpeg/ffprobe (install ffmpeg, e.g. `brew install ffmpeg`)')
    if any(re.fullmatch(r'(?i)(\d+\s*-\s*)?(original\s+)?footage', part) for part in os.path.abspath(a.out).split(os.sep)):
        sys.exit(f'REFUSING to write frames inside a footage folder: {a.out}')
    media = json.load(open(a.media)) if a.media else {}
    for f in a.files:
        media[re.sub(r'[^A-Za-z0-9_.-]+', '_', os.path.splitext(os.path.basename(f))[0])] = f
    if not media:
        ap.error('no media given')
    os.makedirs(a.out, exist_ok=True)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # run with -I: siblings are not on the path
    import resource_broker   # fewer workers when the host is busy (same frames, slower); never silent
    workers = resource_broker.allowed_workers(per_worker_mem_gb=0.4, per_worker_cores=1, max_workers=max(1, a.workers))
    with ThreadPoolExecutor(workers) as ex:
        frames = [f for fs in ex.map(lambda kv: sample(kv[0], kv[1], a.out, a.step, a.max, a.size), media.items()) for f in fs]
    with open(os.path.join(a.out, 'list.txt'), 'w') as fh:
        fh.write('\n'.join(frames) + '\n')
    print(f'{len(media)} clips, {len(frames)} frames -> {os.path.join(a.out, "list.txt")}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
