#!/usr/bin/env python3
"""Polite client for a LOCAL vision-language model server (SPLICE87 skill). Standard library; ffmpeg for frames.

Optional. It talks to an OpenAI-compatible llama.cpp `llama-server` on this machine (127.0.0.1) with a vision
model, for example a Qwen2.5-VL 7B GGUF and its mmproj file kept in $FILM_EDITOR_HOME/models (never in a
project or this repository). Nothing leaves the machine; frames are written under --frames and never printed.

Shared-server etiquette (the default): another session or production may own the server. Before each request
the client polls /slots and sends only when no slot is processing; when the server is unreachable or
restarting it WAITS (up to --max-wait) instead of hammering it; it retries failed requests with backoff; and
error answers are written as errors and retried on the next run, never cached as done. --owned skips the
/slots wait when this session started the server itself. Never stop or restart a server you did not start.

What it is good for (validated in two personal productions): scene description, focused per-frame questions
(where is the child looking, is a trophy held up), and person ATTRIBUTES on face crops (child/adult, age band,
glasses). What it is NOT good for: identity. A 7B VLM said the protagonist was present in most unrelated clips;
use attributes per used window (subject_qa.py) and the director's corrections, never a VLM "is this X?".

Usage:
  vlm_client.py ask IMAGE [IMAGE ...] --question "... answer ONLY JSON ..."
  vlm_client.py scan MEDIA T0 T1 STEP --question Q OUT.jsonl [--clip ID] [--size 640]
  vlm_client.py attrs WINDOWS.tsv DETECTIONS.jsonl OUT.jsonl [--per-window 3]
Common: [--url URL] [--owned] [--poll 3] [--max-wait 3600] [--tries 3] [--frames DIR] [--project ROOT]

Provenance: after a run that got at least one answer, the endpoint identity (scheme://host:port, never credentials,
path or query) and the model id the server reported go to ROOT/.film-editor/model_provenance.json as
"user-supplied, unverified" (model_provenance.py). ROOT defaults to the folder that holds --frames' .film-editor
(the current folder with the default --frames).

WINDOWS.tsv lines: CLIP<TAB>PATH<TAB>T0<TAB>T1 (the source windows a cut actually uses).
DETECTIONS.jsonl: vision_dense.swift output (faces as [x, y, w, h, quality], top-left origin).
attrs output lines: {"clip", "t", "window": [t0, t1], "key", "r": {"person", "sex", "age", "glasses", "hair",
"face_visible"}}, the input of subject_qa.py.
"""
import argparse, base64, hashlib, json, os, shutil, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

DEFAULT_URL = os.environ.get('FILM_EDITOR_VLM_URL', 'http://127.0.0.1:8080')
ATTR_Q = ('Look at the person in the centre of this crop from a home video. Never use names. Answer ONLY JSON: '
          '{"person":"child|adult|unclear","sex":"boy|girl|man|woman|unsure","age":<integer estimate>,'
          '"glasses":"yes|no|unsure","hair":"<colour and style, 2-4 words>","face_visible":"yes|partly|no"}')


class Client:
    def __init__(self, url=DEFAULT_URL, polite=True, poll=3.0, max_wait=3600.0, tries=3, timeout=600):
        self.url, self.polite, self.poll, self.max_wait = url.rstrip('/'), polite, poll, max_wait
        self.tries, self.timeout = tries, timeout
        self.answered, self.reported_model = 0, None      # for the provenance record (model_provenance.py)

    def wait_idle(self):
        """True when the server is reachable and no slot is processing; False after max_wait."""
        t0 = time.time()
        while time.time() - t0 <= self.max_wait:
            try:
                with urllib.request.urlopen(self.url + '/slots', timeout=10) as r:
                    if not any(s.get('is_processing') for s in json.load(r)):
                        return True
            except urllib.error.HTTPError:
                return True          # /slots disabled on this server: it is up, but its load cannot be seen
            except Exception:
                pass                 # down or restarting: wait, never hammer a server someone else owns
            time.sleep(self.poll)
        return False

    def ask(self, images, question, max_tokens=300):
        content = [{'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' +
                                                       base64.b64encode(open(i, 'rb').read()).decode()}} for i in images]
        content.append({'type': 'text', 'text': question})
        body = json.dumps({'messages': [{'role': 'user', 'content': content}], 'temperature': 0,
                           'max_tokens': max_tokens, 'response_format': {'type': 'json_object'}}).encode()
        err = 'no attempt'
        for k in range(self.tries):
            if self.polite and not self.wait_idle():
                err = f'server not idle or unreachable for {self.max_wait:g}s'
                continue
            try:
                req = urllib.request.Request(self.url + '/v1/chat/completions', body, {'Content-Type': 'application/json'})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    reply = json.load(r)
                out = reply['choices'][0]['message']['content']
                self.answered += 1
                if isinstance(reply.get('model'), str) and reply['model'].strip():
                    self.reported_model = reply['model']
                return json.loads(out[out.find('{'): out.rfind('}') + 1])
            except Exception as e:     # noqa: BLE001 - any failure is retried, then reported as an error answer
                err = str(e)
                time.sleep(min(30.0, self.poll * (2 ** k)))
        return {'error': err[:200]}


    def server_model(self):
        """The model id the server reports (OpenAI-compatible /v1/models), or None."""
        try:
            with urllib.request.urlopen(self.url + '/v1/models', timeout=10) as r:
                data = json.load(r)
            rows = data.get('data') if isinstance(data, dict) else None
            ids = [m.get('id') for m in rows or [] if isinstance(m, dict) and isinstance(m.get('id'), str)]
            return ids[0] if len(ids) == 1 else None
        except Exception:      # noqa: BLE001 - the id is optional evidence; its absence is recorded as such
            return None


def record_provenance(cl, url, project):
    """Record the endpoint this run used in the production's model provenance ledger. A ledger that cannot be
    written is a warning on stderr: it never replaces the run's own result."""
    if not cl.answered:
        return None
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import model_provenance as MP
        return MP.note(project, MP.endpoint_record(url, cl.reported_model or cl.server_model()), 'vlm_client')
    except Exception as e:     # noqa: BLE001 - provenance is reported, the answers already written stand
        print(f'warning: the VLM endpoint provenance was not recorded ({e})', file=sys.stderr)
        return None


def default_project(frames):
    base = Path(frames).parent
    return base.parent if base.name == '.film-editor' else base


def done_keys(path):
    """Keys already answered. Error answers do not count: they are retried."""
    done = set()
    if os.path.exists(path):
        for line in open(path):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if 'error' not in (d.get('r') or {}):
                done.add(d['key'])
    return done


def need_ffmpeg():
    if not shutil.which('ffmpeg'):
        sys.exit('missing dependency: ffmpeg (install ffmpeg, e.g. `brew install ffmpeg`)')


def grab(path, t, out, size=640, vf=None):
    if not os.path.exists(out):
        os.makedirs(os.path.dirname(out), exist_ok=True)
        scale = f"scale='if(gt(iw,ih),{size},-2)':'if(gt(iw,ih),-2,{size})'"
        subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{max(0.0, t):.3f}', '-i', path, '-frames:v', '1',
                        '-vf', vf or scale, '-q:v', '3', '-y', out])
    return out if os.path.exists(out) else None


def tag(path):
    return hashlib.sha1(os.path.abspath(path).encode()).hexdigest()[:12]


def cmd_scan(a, cl):
    need_ffmpeg()
    qh = hashlib.sha1(a.question.encode()).hexdigest()[:10]
    clip = a.clip or os.path.basename(a.media)
    done = done_keys(a.out)
    n = errors = 0
    t = a.t0
    with open(a.out, 'a') as fh:
        while t <= a.t1 + 1e-6:
            tt = round(t, 2)
            key = f'{clip}@{tt:.2f}@{qh}'
            if key not in done:
                img = grab(a.media, tt, os.path.join(a.frames, 'scan', f'{tag(a.media)}_{int(tt * 1000):07d}_{a.size}.jpg'), a.size)
                if img:
                    r = cl.ask([img], a.question)
                    errors += 'error' in r
                    fh.write(json.dumps({'clip': clip, 't': tt, 'q': qh, 'key': key, 'r': r}) + '\n')
                    fh.flush()
                    n += 1
            t += a.step
    print(f'{n} frame(s) asked, {errors} error(s) (retried on the next run) -> {a.out}')
    return 2 if errors else 0


def cmd_attrs(a, cl):
    need_ffmpeg()
    wins = []
    for line in open(a.windows):
        p = line.rstrip('\n').split('\t')
        if len(p) >= 4:
            wins.append((p[0], p[1], float(p[2]), float(p[3])))
    faces = {}
    for line in open(a.detections):
        if line.strip():
            d = json.loads(line)
            for f in d.get('faces', []):
                faces.setdefault(d.get('clip'), []).append((float(d['t']), f))
    done = done_keys(a.out)
    n = errors = 0
    with open(a.out, 'a') as fh:
        for clip, path, t0, t1 in wins:
            cand = sorted(((f[2] * f[3] * (0.5 + (f[4] if len(f) > 4 else 0.5)), t, f) for t, f in faces.get(clip, [])
                           if t0 - 0.2 <= t <= t1 + 0.2), key=lambda z: -z[0])
            picked = []
            for _, t, f in cand:                 # spread the picks over the window
                if all(abs(t - u) > 1.0 for u, _ in picked):
                    picked.append((t, f))
                if len(picked) >= a.per_window:
                    break
            for t, f in picked:
                key = f'{clip}@{t0:.2f}-{t1:.2f}@{t:.2f}@{f[0]:.3f},{f[1]:.3f}'
                if key in done:
                    continue
                cx, cy = f[0] + f[2] / 2, f[1] + f[3] / 2
                side = min(0.95, max(f[2], f[3]) * 3.2)       # head and shoulders, at full resolution
                vf = (f"crop=iw*{side:.4f}:iw*{side:.4f}:"
                      f"max(0\\,min(iw-iw*{side:.4f}\\,iw*{cx:.4f}-iw*{side:.4f}/2)):"
                      f"max(0\\,min(ih-iw*{side:.4f}\\,ih*{cy:.4f}-iw*{side:.4f}/2)),scale=448:448")
                img = grab(path, t, os.path.join(a.frames, 'faces', f'{tag(path)}_{int(t * 1000):07d}.jpg'), vf=vf)
                if not img:
                    continue
                r = cl.ask([img], ATTR_Q, 160)
                errors += 'error' in r
                fh.write(json.dumps({'clip': clip, 't': round(t, 2), 'window': [t0, t1], 'key': key,
                                     'face_area': round(f[2] * f[3], 5), 'r': r}) + '\n')
                fh.flush()
                n += 1
    print(f'{n} face crop(s) asked over {len(wins)} window(s), {errors} error(s) (retried on the next run) -> {a.out}')
    return 2 if errors else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--url', default=DEFAULT_URL, help='llama-server base URL (default $FILM_EDITOR_VLM_URL or 127.0.0.1:8080)')
    ap.add_argument('--owned', action='store_true', help='this session started the server: skip the idle-slot wait')
    ap.add_argument('--poll', type=float, default=3.0); ap.add_argument('--max-wait', type=float, default=3600.0)
    ap.add_argument('--tries', type=int, default=3)
    ap.add_argument('--frames', default='.film-editor/vision', help='where frames and crops are written (local only)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    ap.add_argument('--project', help='production root for the provenance record (default: from --frames)')
    p = sub.add_parser('ask'); p.add_argument('images', nargs='+'); p.add_argument('--question', required=True)
    p = sub.add_parser('scan'); p.add_argument('media'); p.add_argument('t0', type=float); p.add_argument('t1', type=float)
    p.add_argument('step', type=float); p.add_argument('out'); p.add_argument('--question', required=True)
    p.add_argument('--clip'); p.add_argument('--size', type=int, default=640)
    p = sub.add_parser('attrs'); p.add_argument('windows'); p.add_argument('detections'); p.add_argument('out')
    p.add_argument('--per-window', type=int, default=3)
    a = ap.parse_args()
    cl = Client(a.url, polite=not a.owned, poll=a.poll, max_wait=a.max_wait, tries=a.tries)
    try:
        if a.cmd == 'ask':
            r = cl.ask(a.images, a.question)
            print(json.dumps(r))
            return 2 if 'error' in r else 0
        return cmd_scan(a, cl) if a.cmd == 'scan' else cmd_attrs(a, cl)
    finally:
        record_provenance(cl, a.url, a.project or default_project(a.frames))


if __name__ == '__main__':
    sys.exit(main())
