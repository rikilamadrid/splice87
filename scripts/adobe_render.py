#!/usr/bin/env python3
"""Render a generated native AE queue; verify decoded output before reporting success."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess

from adobe_common import AdobeError, application_operation, atomic_json
from adobe_ae import validate, package_source

DEFAULT_RENDERER = '/Applications/Adobe After Effects 2027/aerender'


def render(package, renderer=DEFAULT_RENDERER):
    out = Path(package).resolve()
    request = json.loads((out/'request.json').read_text())
    config = validate(request['recipe'], request['content'], request['style'])
    manifest = json.loads((out/'package.json').read_text())
    if (out/'build.jsx').read_text() != package_source(config, out, manifest):
        raise AdobeError('Recipe source changed; refuse render')
    project, movie = out/'composition.aep', out/'composition.mov'
    if not project.is_file() or project.is_symlink() or movie.exists() or movie.is_symlink():
        raise AdobeError('Missing project or existing render; use a fresh package')
    native = json.loads((out/'native-verification.json').read_text())
    from adobe_common import attested
    from adobe_common import diagnose
    why = diagnose(out, 'after-effects', hashlib.sha256((out/'build.jsx').read_bytes()).hexdigest(), ('composition.aep',))
    if why:
        raise AdobeError('No signed transport record for this package (%s): the project was not created and sealed by a '
                         'real, leased After Effects run here; refuse render' % why)
    if (native.get('schema') != 1 or native.get('status') != 'native-verified'
            or native.get('app') != 'after-effects' or native.get('config') != config
            or native.get('project_sha256') != hashlib.sha256(project.read_bytes()).hexdigest()
            or native.get('script_sha256') != hashlib.sha256((out/'build.jsx').read_bytes()).hexdigest()):
        raise AdobeError('Native project changed or lacks creation verification; refuse render')
    evidence = native.get('evidence', {})
    if (evidence.get('status') not in ('native-created', 'observed') or evidence.get('queued') is not True
            or (evidence.get('status') == 'observed' and
                (evidence.get('project_matches') is not True or evidence.get('queue_output_matches') is not True))):
        raise AdobeError('Native project has not passed application creation/readback')
    # aerender writes the ProRes file directly; its disk cache is bounded by the application, so allow 2 GiB for it.
    import storage_plan  # a requirement sized to this render, not one number for every job
    estimate = storage_plan.estimate('prores4444_alpha', config['duration'], config['width'], config['height'], config['fps'])
    estimate['scratch_bytes'] += 2 * 1024**3
    # aerender is a separate process beside After Effects: reserve its cores and memory in the host broker
    with application_operation('after-effects', out, reserve=0, estimate=estimate,
                               resources={'cores': 4, 'mem_gb': 4.0}):
        if hashlib.sha256(project.read_bytes()).hexdigest() != native['project_sha256']:
            raise AdobeError('Native project changed before renderer dispatch')
        try:
            with (out/'aerender.log').open('x') as log:
                p = subprocess.run([str(renderer), '-project', str(project), '-rqindex', '1', '-output', str(movie)],
                                   stdout=log, stderr=subprocess.STDOUT, timeout=600)
        except subprocess.TimeoutExpired as e:
            raise AdobeError('Render timed out; inspect renderer/application before recovery; never retry blindly') from e
        if p.returncode or movie.is_symlink() or not movie.is_file() or not movie.stat().st_size:
            raise AdobeError('Native render failed; inspect aerender.log')
        with movie.open('rb') as handle:
            rendered_stat = os.fstat(handle.fileno())
            output_digest = hashlib.file_digest(handle, 'sha256').hexdigest()
        probe = subprocess.run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(movie)],
                               capture_output=True,text=True,timeout=60,check=True)
        info=json.loads(probe.stdout)
        video=next((s for s in info['streams'] if s.get('codec_type')=='video'),None)
        if not video or (video['width'],video['height']) != (config['width'],config['height']):
            raise AdobeError('Render dimensions disagree with native comp')
        try:
            duration = float(info['format']['duration'])
            rate = video.get('avg_frame_rate', '0/1').split('/')
            fps = float(rate[0]) / float(rate[1])
            if not math.isfinite(duration) or not math.isfinite(fps) or duration <= 0 or fps <= 0:
                raise ValueError('nonfinite or nonpositive metadata')
        except (ValueError, KeyError, TypeError, IndexError, ZeroDivisionError) as e:
            raise AdobeError('Malformed native render timing metadata') from e
        if abs(duration-config['duration']) > 1/config['fps']+.001:
            raise AdobeError('Render duration disagrees with native comp')
        if not any(k in video.get('pix_fmt','') for k in ('rgba','argb','bgra','abgr','yuva','gbrap')):
            raise AdobeError('Render has no alpha-capable pixel format')
        if abs(fps-config['fps']) > .001:
            raise AdobeError('Render frame rate disagrees with native comp')
        subprocess.run(['ffmpeg','-nostdin','-v','error','-xerror','-i',str(movie),'-f','null','-'],
                       capture_output=True,timeout=300,check=True)
        with movie.open('rb') as handle:
            same_file = os.path.samestat(rendered_stat, os.fstat(handle.fileno()))
            actual_digest = hashlib.file_digest(handle, 'sha256').hexdigest()
            current = movie.lstat()
        if (not same_file or not os.path.samestat(rendered_stat, current) or current.st_size != rendered_stat.st_size
                or current.st_mtime_ns != rendered_stat.st_mtime_ns or current.st_ctime_ns != rendered_stat.st_ctime_ns
                or actual_digest != output_digest):
            raise AdobeError('Native render changed during probe or decode; no render evidence was written')
        result={'state':'rendered-and-decoded','project_sha256':hashlib.sha256(project.read_bytes()).hexdigest(),
                'output_sha256':output_digest, 'probe':info,
                'scope':'native render, metadata, full decode and alpha-capable format; visual/alpha content not approved'}
        atomic_json(out/'render-evidence.json',result)
        sidecar=out/'composition.mov.splice87.json'
        data=json.loads(sidecar.read_text());data['status']='rendered-and-decoded';atomic_json(sidecar,data)
        return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--package',required=True)
    a=p.parse_args()
    try:
        result=render(a.package)
        print(json.dumps({'state':result['state'], 'evidence':str(Path(a.package).resolve()/'render-evidence.json'),
                          'output_sha256':result['output_sha256']}))
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as e:
        p.exit(2,str(e)+'\n')


if __name__=='__main__':
    main()
