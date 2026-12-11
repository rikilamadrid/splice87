#!/usr/bin/env python3
"""Make cached browser-only previews for originals with less portable codecs.

    python3 scripts/archive_previews.py --project /path/to/archive

These small H.264/AAC copies are navigation aids, never masters or remasters.
Originals are hash-verified and never modified. No network or Premiere access.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import os
import fcntl

import exclusive_publish  # noqa: E402
from takeout_import import atomic_json, digest, safe_output, now


def build(project):
    root = Path(project).resolve()
    location = safe_output(root, '.film-editor/archive/manifest.json')
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        raise ValueError('ffmpeg and ffprobe are required')
    with safe_output(root, '.film-editor/archive/.import.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        doc = json.loads(location.read_text())
        made = 0
        for film in doc['films']:
            if film.get('video_codec') == 'h264' and film.get('audio_codec') in ('aac', 'mp3', None):
                continue
            sha = film['sha256']
            if len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
                raise ValueError('invalid source checksum')
            source = safe_output(root, film['local_path'])
            if digest(source) != sha:
                raise ValueError('original checksum changed; refusing preview')
            target = safe_output(root, f'.film-editor/archive/previews/{sha}.mp4')
            target.parent.mkdir(parents=True, exist_ok=True)
            expected = (film.get('preview_source_sha256') == sha and film.get('preview_path') == str(target.relative_to(root)))
            if target.exists() and not expected:
                raise ValueError('unregistered preview already exists; refusing overwrite')
            if not target.exists():
                estimate = int((film.get('duration') or 3600) * 1024 * 1024)
                if shutil.disk_usage(root).free < estimate + 2 * 1024 ** 3:
                    raise ValueError('insufficient free space for browser preview')
                with tempfile.TemporaryDirectory(prefix='.preview-', dir=target.parent) as tmp:
                    temp = Path(tmp) / 'preview.mp4'
                    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-n', '-i', str(source),
                                    '-map', '0:v:0', '-map', '0:a:0?', '-vf', "scale=w='min(960,iw)':h='min(540,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
                                    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '25', '-pix_fmt', 'yuv420p',
                                    '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', str(temp)],
                                   check=True, timeout=3600)
                    validate(temp, film.get('duration'))
                    exclusive_publish.publish(temp, target)     # never replaces; exFAT has no hard links
                made += 1
            else:
                validate(target, film.get('duration'))
            film.update(preview_path=str(target.relative_to(root)), preview_kind='browser-proxy',
                        preview_source_sha256=sha)
            doc['updated_at'] = now()
            atomic_json(location, doc)
        return made


def validate(path, duration):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)],
                            capture_output=True, text=True, check=True, timeout=60)
    data = json.loads(result.stdout)
    if not any(s.get('codec_name') == 'h264' for s in data.get('streams', [])):
        raise ValueError('preview has no H.264 video')
    if duration and abs(float(data['format']['duration']) - duration) > max(1, duration * .01):
        raise ValueError('preview duration does not match original')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True, type=Path)
    args = parser.parse_args()
    try:
        print(f'Browser-only previews created: {build(args.project)}')
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'BLOCKED: {error}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
