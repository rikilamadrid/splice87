"""Constrained Adobe operation transport. Root operator only; no arbitrary script CLI.

An operation lease survives timeouts/crashes. It is never reclaimed by age or automatically:
Adobe may still be executing the request after its client exits. Its holder is the session's
identity (session.environment: harness pid and start time), so `session.py recover --app APP`
can tell a provably gone holder (absent, zombie, pid reused) from a live one; it clears the
lease only then, under this operation lock, and only with --acknowledge-inflight once the
director has inspected the application. A live holder's lease is never cleared.

Every operation also holds, for its whole length: an `interactive` reservation in the host resource broker
(resource_broker.py: heavy jobs of every session back off while Adobe works), and a power assertion
(`caffeinate -d -i -u -w <pid>`, power_assertion.py) so display sleep cannot stall a probe. The lease records the
operation process (pid and start time) and a heartbeat, and each osascript call is written to it the moment it is
dispatched and again when it ends, so a crash leaves the evidence on disk.

When an operation fails, the lease is marked `uncertain` and records its `cause`: the error, and whether every
osascript call made under the lease returned (`returned`), timed out (`timeout`) or was never seen to return
(`unknown`). The session that holds the lease can give it up with
`session.py recover --app APP --release-own --generation TOKEN`. That works only when the cause is `returned`, the
operation lock is free, and the application is either not running or found idle by `idle_probe`. Two kinds of proof
count as "returned" besides a returned call: a readiness script that timed out but whose readiness marker (written by
the scripting engine as the script's last statement) exists and validates, with nothing dispatched after it; and a
lease left `running` by an operation process that is provably gone, whose persisted calls all returned. A timeout
during a build, run or render has no such proof and keeps the lease until the director inspects the application.
See references/environments.md.
"""
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from splice_home import data_home, refuse_real_state
import exclusive_publish  # noqa: E402

APPS = {'after-effects': 'com.adobe.AfterEffects.application',
        'illustrator': 'com.adobe.illustrator', 'photoshop': 'com.adobe.Photoshop', 'media-encoder': 'com.adobe.ame.application.27'}
FLOOR = 60 * 1024**3          # the free-space floor of any job that declares no workload
READINESS_SCRIPT_TIMEOUT = 90    # was 30 s: with the display asleep a probe that answers in 0-5 s took 61 s
READINESS_EVIDENCE_GRACE = 60    # after that timeout, how long to look for the marker before giving up
DISPLAY_WAKE_S = 10              # how long a probe waits for a sleeping display to report awake
HEARTBEAT_S = 30                 # the operation lease's heartbeat
INTERACTIVE_WAIT_S = 300         # how long an Adobe operation waits for host resources before it is deferred
_WRITERS = {}                    # id(lease record) -> function that persists it (set by application_operation)


class AdobeError(RuntimeError):
    pass


def storage_check(path, reserve=512 * 1024**2, need=None):
    """Refuse work that would leave the volume under its floor.

    A job that declares its workload passes a floor sized to it (storage_plan.required_free, never below the OS
    headroom). A job that declares none keeps 60 GiB. There is no environment override: the workload-sized
    requirement is the supported way to run on a smaller disk.
    """
    p = Path(path).resolve()
    while not p.exists():
        p = p.parent
    limit = FLOOR if need is None else need
    if shutil.disk_usage(p).free - reserve < limit:
        raise AdobeError('Adobe work refused: must retain %g GiB free after estimated output' % (limit / 1024**3))


def _attestation_key():
    """A per-installation secret (0600, in the data home, never printed). It signs what the transport really ran.

    Created through a private temporary file and an atomic link, so a concurrent reader never sees a partial key; a key
    shorter than 32 bytes is refused (an empty key would let anyone forge a signature).
    """
    path = data_home() / 'attest.key'
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name('attest.key.' + uuid.uuid4().hex + '.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(os.urandom(32))
                f.flush()
                os.fsync(f.fileno())
            try:
                exclusive_publish.publish(tmp, path)   # exclusive (also on exFAT): first writer wins, never partial
            except FileExistsError:
                pass
        finally:
            tmp.unlink(missing_ok=True)
    key = path.read_bytes()
    if len(key) < 32:
        raise AdobeError('The attestation key is missing or truncated; refusing to sign or verify with it')
    return key


def _sign(payload):
    return hmac.new(_attestation_key(), json.dumps(payload, sort_keys=True).encode(), hashlib.sha256).hexdigest()


def transport_attestation(app, script_sha256, generation):
    """Signed record that this script was dispatched to this application under this lease generation."""
    payload = {'app': app, 'script_sha256': script_sha256, 'generation': generation}
    return {'payload': payload, 'sig': _sign(payload)}


def _transport(out):
    return json.loads((Path(out) / 'transport.json').read_text())


def _dispatched(t, app, script_sha256):
    a = t['attestation']
    p = a['payload']
    return (t.get('state') == 'returned' and t.get('app') == app and t.get('script_sha256') == script_sha256
            and p == {'app': app, 'script_sha256': script_sha256, 'generation': p['generation']}
            and hmac.compare_digest(a['sig'], _sign(p)))


def _file_hashes(out, names):
    hashes = {}
    for name in names:
        p = Path(out) / name
        if p.is_symlink() or not p.is_file() or p.resolve().parent != Path(out).resolve():
            raise AdobeError('Cannot seal %s: not a regular file in the package' % name)
        hashes[name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes


def seal_artifacts(out, app, script_sha256, names):
    """While the application lease is still held, sign the hashes of the files the run produced.

    Callable only inside the run (the lease must be 'running' under the generation the transport recorded), so a
    report written or an output swapped afterwards, outside a leased run, cannot be sealed and never verifies.
    """
    out = Path(out)
    t = _transport(out)
    if not _dispatched(t, app, script_sha256):
        raise AdobeError('No valid transport record to seal')
    lease = json.loads((data_home() / 'leases' / (app + '.json')).read_text())
    if lease.get('state') != 'running' or lease.get('generation') != t['attestation']['payload']['generation']:
        raise AdobeError('The application lease is not held by this run; outputs cannot be sealed')
    artifacts = _file_hashes(out, names)
    t['artifacts'] = artifacts
    t['seal'] = _sign({'payload': t['attestation']['payload'], 'artifacts': artifacts})
    atomic_json(out / 'transport.json', t)


def try_seal(out, app, script_sha256, names):
    """seal_artifacts() for a verifier: sealed inside a leased run, quietly not sealed anywhere else."""
    try:
        seal_artifacts(out, app, script_sha256, names)
        return True
    except (AdobeError, OSError, ValueError, KeyError, TypeError):
        return False


def diagnose(out, app, script_sha256, required=()):
    """Why this package is not attested, or None when it is. `required` names files that must be in the sealed set."""
    try:
        t = _transport(out)
    except (OSError, ValueError):
        return 'no transport record: the package was not produced by a leased run here'
    try:
        if not _dispatched(t, app, script_sha256):
            return 'the transport record is unsigned, for another application or for another script'
        artifacts = t.get('artifacts')
        if not artifacts:
            return 'the run was signed but its outputs were never sealed (the seal is made only inside the leased run)'
        if not hmac.compare_digest(t.get('seal', ''), _sign({'payload': t['attestation']['payload'], 'artifacts': artifacts})):
            return 'the seal signature is invalid'
        missing = [n for n in required if n not in artifacts]
        if missing:
            return 'not sealed: ' + ', '.join(missing)
        if _file_hashes(out, artifacts) != artifacts:
            return 'a sealed file changed after the run'
    except (OSError, ValueError, KeyError, TypeError, AdobeError) as exc:
        return 'cannot check the seal: %s' % exc
    return None


def attested(out, app, script_sha256, required=()):
    """True only for a package whose run was signed and whose sealed output files are unchanged.

    native-verified needs this: a hand-written report, a swapped output, a copied folder or a record for another script
    has no valid signature or seal. It proves provenance, not correctness (the application's readback must still match),
    and it does not stop someone who reads the installation key. Files are sealed when the verifier observes them inside
    the leased run, so a swap in the moments between Adobe finishing and that observation is not detected.
    """
    return diagnose(out, app, script_sha256, required) is None


def native_status(out, app, script_sha256, required=()):
    """'native-verified' only for an attested, sealed run; otherwise the observation is only 'native-inspected'."""
    return 'native-verified' if attested(out, app, script_sha256, required) else 'native-inspected'


def atomic_json(path, value):
    path = Path(path)
    refuse_real_state(path)
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    tmp.write_text(json.dumps(value, indent=2) + '\n')
    os.replace(tmp, path)


APPLE_EVENT_TIMEOUT = -1712      # errAETimeout: osascript gave up waiting; the application may still be running it
_ERROR_NUMBER = re.compile(r'\((-?\d+)\)\s*$')


def call_outcome(returncode, stderr):
    """How one osascript call ended: 'returned' only when it definitely completed.

    Exit 0 is returned. A nonzero exit is returned only when stderr ends with a definite error number other than an
    AppleEvent timeout, for example the application's own script error (8800) or an Automation refusal (-1743).
    An AppleEvent timeout (-1712, "AppleEvent timed out"; osascript's default wait is about 120 s) leaves the
    application possibly still executing the script, and a nonzero exit with no error number shows no definite
    completion: both are 'timeout' and never releasable."""
    if returncode == 0:
        return 'returned'
    text = (stderr or '').strip()
    found = _ERROR_NUMBER.search(text)
    if 'timed out' in text.lower() or not found or int(found.group(1)) == APPLE_EVENT_TIMEOUT:
        return 'timeout'
    return 'returned'


def _persist(lease):
    writer = _WRITERS.get(id(lease)) if lease is not None else None
    if writer is not None:
        writer()


def osascript(lease, stage, argv, timeout, extra=None):
    """Run one osascript call and record its outcome on the operation lease. The record is kept in memory and
    written only if the operation fails. Each call is dispatched, then either returned (it definitely completed,
    see call_outcome) or timeout, with its exit code and the end of its stderr. Only a call recorded as returned
    proves the application is no longer executing it."""
    call = {'stage': stage, 'state': 'dispatched', **(extra or {})}
    if lease is not None:
        lease.setdefault('osascript', []).append(call)
        _persist(lease)               # on disk before the call goes out: a crash still shows it was dispatched
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        call['state'] = 'timeout'
        _persist(lease)
        raise
    call.update(state=call_outcome(result.returncode, result.stderr), returncode=result.returncode,
                stderr=(result.stderr or '').strip()[-300:])
    _persist(lease)
    return result


def failure_cause(record, error):
    """The cause an uncertain lease records: the error, and how its osascript calls ended. The cause is `returned`
    only when at least one call was made and every call returned. Any timeout makes it `timeout`. Anything else
    is `unknown`."""
    calls = [dict(c) for c in record.get('osascript', [])]
    states = {c.get('state') for c in calls}
    summary = ('timeout' if 'timeout' in states else
               'returned' if calls and states == {'returned'} else 'unknown')
    return {'error': (type(error).__name__ + ': ' + str(error))[:500], 'osascript': summary, 'calls': calls}


def idle_probe(app):
    """Read-only check that the application is executing no script. It sends no script and changes nothing.

    Returns {'running': False, 'idle': True} when the application is not running, and {'running': True, 'idle':
    True} when it answers a read-only query within 5 s, which it cannot do while a script holds its event loop.
    idle is False when that query times out (-1712), and None (cannot tell) on any other answer. A cold application
    is never launched.

    Photoshop and Illustrator are asked for the document count. After Effects exposes no
    read-only property in its AppleScript dictionary, so it is asked for the standard `frontmost` property, which
    is also sent to the application (not System Events) and answered by its event loop. Neither query has been
    observed against a busy application yet (unverified)."""
    if app not in ('after-effects', 'photoshop', 'illustrator'):
        raise AdobeError('No idle probe for this application')
    try:
        running = subprocess.run(['osascript', '-e', 'get running of application id "' + APPS[app] + '"'],
                                 capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return {'running': None, 'idle': None, 'detail': 'the running-state check timed out'}
    if running.returncode:
        return {'running': None, 'idle': None, 'detail': 'the running-state check failed: ' + running.stderr.strip()[:200]}
    if running.stdout.strip().lower() != 'true':
        return {'running': False, 'idle': True, 'detail': 'the application is not running'}
    query = 'count documents' if app != 'after-effects' else 'get frontmost'
    source = ('with timeout of 5 seconds\ntell application id "' + APPS[app] + '" to ' + query + '\nend timeout')
    try:
        answer = subprocess.run(['osascript', '-e', source], capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return {'running': True, 'idle': False, 'detail': 'the application did not answer within 15 s'}
    if answer.returncode == 0:
        if app == 'illustrator' and answer.stdout.strip() != '0':
            return {'running': True, 'idle': False, 'detail': 'Cannot establish an empty Illustrator workspace'}
        return {'running': True, 'idle': True, 'detail': 'the application answered a read-only query at once'}
    if '-1712' in answer.stderr:
        return {'running': True, 'idle': False, 'detail': 'the application is busy (AppleEvent timed out, -1712)'}
    return {'running': True, 'idle': None, 'detail': 'the idle probe failed: ' + answer.stderr.strip()[:200]}


@contextlib.contextmanager
def application_operation(app, output_dir, reserve=512 * 1024**2, estimate=None, resources=None):
    """Hold an application's operation lock and lease for a with-block. `resources` ({'cores', 'mem_gb'}) sizes the
    operation's interactive reservation in the host resource broker; the default (1 core, 0.5 GB) covers a script
    the application runs itself (its own memory is protected by the broker while it runs)."""
    if app not in APPS:
        raise AdobeError('Unsupported Adobe application')
    if app == 'media-encoder':
        raise AdobeError('The Media Encoder lease is persistent and never auto-released; use adobe_ame.py arm')
    import session
    env = session.environment()
    if not session.require_authorised(env):
        raise AdobeError('Adobe operation requires the registered root harness')
    if estimate is None:
        storage_check(output_dir, reserve)
        storage_check('/', reserve)  # Internal Adobe scratch/cache also needs the floor.
    else:  # a declared workload: the requirement follows the estimate, never below the OS headroom
        import storage_plan
        storage_check(output_dir, reserve, storage_plan.required_free(estimate))
        scratch = storage_plan.volumes().get('scratch')
        # Configuring a scratch volume does not prove Adobe uses it, so the system volume keeps the scratch term.
        storage_check('/', reserve, storage_plan.HEADROOM + int(estimate['scratch_bytes'] * storage_plan.MARGIN))
        if scratch and Path(scratch).exists():
            storage_check(scratch, reserve, storage_plan.HEADROOM // 2 + int(estimate['scratch_bytes'] * storage_plan.MARGIN))
    import adobe_scheduler  # no new operation while a better-priority or long-waiting production queues for this app
    refusal = adobe_scheduler.op_gate(app, env, output_dir)
    if refusal:
        raise AdobeError('Adobe scheduler: ' + refusal)
    import resource_broker
    import power_assertion
    res = dict({'cores': 1.0, 'mem_gb': 0.5}, **(resources or {}))
    with contextlib.ExitStack() as hold:
        try:      # before the lock and the lease: a deferred operation leaves nothing behind
            grant = hold.enter_context(resource_broker.reservation(
                'adobe-' + app, 'interactive', res['cores'], res['mem_gb'], wait_max=0 if app == 'illustrator' else INTERACTIVE_WAIT_S,
                command='%s operation in %s' % (app, Path(output_dir).resolve())))
        except resource_broker.REFUSALS as e:
            raise AdobeError('Adobe operation not started, nothing was sent (host resources): %s' % e) from e
        except Exception as e:     # the broker itself is unavailable (unreadable ledger, home, ps): never block Adobe
            if app == 'illustrator':
                raise AdobeError('Illustrator requires a host reservation') from e
            import sys
            print('adobe_common: resource broker unavailable; the operation proceeds without a host reservation '
                  '(run `resource-broker status`): %s' % e, file=sys.stderr, flush=True)
            grant = None
        if app == 'illustrator' and (not getattr(grant, 'id', None) or getattr(grant, 'nested', False)):
            raise AdobeError('Illustrator requires its own live host reservation')
        power = hold.enter_context(power_assertion.held())
        with _leased(app, output_dir, env, session, grant, power) as record:
            yield record


@contextlib.contextmanager
def _leased(app, output_dir, env, session, grant, power):
    root = data_home() / 'leases'
    refuse_real_state(root)
    root.mkdir(parents=True, exist_ok=True)
    lease = root / (app + '.json')
    with (root / (app + '.operation.lock')).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise AdobeError('Application busy; another operation holds its lock') from e
        if lease.exists():
            raise AdobeError('Application lease already exists. Inspect application and coordinate recovery '
                             '(`session.py recover --app ' + app + '` shows whether its holder is gone); '
                             'never retry blindly: ' + str(lease))
        token = uuid.uuid4().hex
        import resource_broker      # the start time as session.proc reports it (ps lstart), read without subprocess.run
        me = resource_broker.process_table().get(os.getpid())
        record = {'holder': env, 'project': str(Path(output_dir).resolve()), 'generation': token,
                  'claimed_at': session.now(), 'state': 'running', 'app': app,
                  'operation': {'pid': os.getpid(), 'pid_started': me['started'] if me else None},
                  'heartbeat_at': session.now(), 'heartbeat_s': HEARTBEAT_S,
                  'power': power, 'reservation': getattr(grant, 'id', None)}
        guard, live = threading.Lock(), [True]

        def write():
            with guard:
                if live[0]:
                    atomic_json(lease, record)
        atomic_json(lease, record)
        _WRITERS[id(record)] = write
        stop = threading.Event()

        def beat():      # a heartbeat shows the operation process is alive; expiry alone never releases a lease
            while not stop.wait(HEARTBEAT_S):
                record['heartbeat_at'] = session.now()
                write()
        beating = threading.Thread(target=beat, daemon=True)
        beating.start()

        def finish():
            stop.set()
            beating.join(timeout=5)
            with guard:
                live[0] = False
            _WRITERS.pop(id(record), None)
        try:
            yield record
        except BaseException as error:
            finish()
            record['state'] = 'uncertain'
            record['cause'] = failure_cause(record, error)
            atomic_json(lease, record)
            raise
        else:
            finish()
            lease.unlink()


def validate_readiness_marker(marker, app):
    """The readiness report a marker holds, or ValueError. The marker is written by the scripting engine itself as
    the probe script's last statement, so a valid one proves the probe script ran to its end."""
    marker = Path(marker)
    if marker.is_symlink() or not marker.is_file():
        raise ValueError('scripting engine wrote no readiness marker')
    report = json.loads(marker.read_text())
    if report.get('schema') != 1 or report.get('app') != app or not isinstance(report.get('version'), str) or not report['version'].strip():
        raise ValueError('invalid readiness identity')
    key = 'items' if app == 'after-effects' else 'documents'
    if type(report.get(key)) is not int or report[key] < 0:
        raise ValueError('invalid readiness object count')
    if app == 'after-effects' and type(report.get('saved')) is not bool:
        raise ValueError('invalid readiness project state')
    return report


def marker_evidence(marker, app, grace=0.0, sleep=time.sleep, clock=time.monotonic):
    """Wait at most `grace` seconds for a valid readiness marker; its evidence record, or None."""
    t0 = clock()
    while True:
        try:
            report = validate_readiness_marker(marker, app)
        except (OSError, ValueError, TypeError, AttributeError):
            report = None
        if report is not None:
            return {'marker': str(marker), 'sha256': hashlib.sha256(Path(marker).read_bytes()).hexdigest(),
                    'report': report, 'seen_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                    'basis': 'the scripting engine wrote the readiness marker as the probe script\'s last statement'}
        if clock() - t0 >= grace:
            return None
        sleep(min(2.0, max(0.1, grace / 10)))


def late_readiness_evidence(lease):
    """For a lease whose cause is `timeout`: proof that the application is executing nothing this lease sent. Every
    call must be a readiness stage; every timed-out one must be the readiness script, with a marker inside the
    lease's own output folder that now exists and validates. Any other stage (a build, run or render) or any
    missing proof returns None, and the existing rule (director inspection) applies."""
    cause = lease.get('cause') if isinstance(lease.get('cause'), dict) else {}
    calls = cause.get('calls') or lease.get('osascript') or []
    if not calls or not lease.get('project'):
        return None
    proof = []
    for c in calls:
        if not str(c.get('stage', '')).startswith('readiness'):
            return None
        if c.get('state') == 'returned':
            continue
        if c.get('state') != 'timeout' or c.get('stage') != 'readiness script' or not c.get('marker'):
            return None
        marker = Path(c['marker'])
        if marker.parent != Path(lease['project']) or not marker.name.startswith('readiness-'):
            return None
        found = marker_evidence(marker, lease.get('app'))
        if not found:
            return None
        proof.append(found)
    return proof or None


def readiness_probe(app, output_dir, lease=None):
    """Fixed, read-only app probe. Caller must already hold its operation lease.

    Never launch a cold application or interpret osascript exit zero as JS success.
    For AE, a uniquely named marker must be written by the scripting engine itself.
    Photoshop checks running state only. Illustrator also reports version and document count.
    """
    if app not in ('after-effects', 'photoshop', 'illustrator'):
        raise AdobeError('No readiness probe for this application')
    out = Path(output_dir).resolve()
    marker = out / ('readiness-' + uuid.uuid4().hex + '.json')
    running_source = 'get running of application id "' + APPS[app] + '"'
    try:
        running = osascript(lease, 'readiness running-state', ['osascript', '-e', running_source], 15)
    except subprocess.TimeoutExpired as exc:
        raise AdobeError('Adobe running-state probe timed out; inspect app before retrying') from exc
    if running.returncode:
        raise AdobeError('Adobe running-state probe failed; inspect macOS Automation permission: ' + running.stderr.strip())
    if running.stdout.strip().lower() != 'true':
        raise AdobeError('Adobe app is not already running; launch it manually and finish startup dialogs before a fresh operation')
    if marker.exists() or marker.is_symlink():
        raise AdobeError('Readiness marker collision; refuse stale evidence')
    import power_assertion   # the operation holds caffeinate -d -i -u: a slept display wakes; wait for it (bounded)
    display = power_assertion.wait_awake(DISPLAY_WAKE_S)
    if lease is not None:
        lease['display'] = display
    if app == 'illustrator':
        # No script, document metadata, foregrounding or launch. Rechecked in the typed JSX.
        source = ('with timeout of 5 seconds\ntell application id "' + APPS[app]
                  + '"\nreturn (version as text) & "|" & ((count documents) as text)\nend tell\nend timeout')
        answer = osascript(lease, 'empty workspace', ['osascript', '-e', source], 10)
        match = re.fullmatch(r'([0-9]+(?:\.[0-9]+){1,3})\|([0-9]+)', answer.stdout.strip())
        if answer.returncode or not match:
            raise AdobeError('Cannot prove the Illustrator version and empty workspace')
        return {'app': app, 'version': match[1], 'documents': int(match[2]), 'display': display}
    if app == 'photoshop':
        return {'app': app, 'running': True, 'scope': 'running-state only', 'display': display}
    # Path enters only as a JSON string literal. No project/document or settings mutations.
    code = '(function(){var f=new File(' + json.dumps(str(marker), ensure_ascii=True) + ');'
    code += 'if(f.exists)throw Error("Readiness marker already exists");'
    code += 'var v=String(app.version);if(!/^[0-9A-Za-z._ -]{1,80}$/.test(v))throw Error("Unexpected app version");'
    code += 'if(!app.project)throw Error("AE project interface unavailable");'
    code += 'var n=app.project.numItems,s=app.project.file!==null;'
    payload = '{"schema":1,"app":"after-effects","version":"' + "'+v+'" + '","items":' + "'+n+'" + ',"saved":' + "'+s+'" + '}'
    code += "f.encoding='UTF-8';if(!f.open('w'))throw Error('Readiness file write refused');f.write('" + payload + "');f.close();})();"
    probe_script = marker.with_suffix('.jsx')
    with probe_script.open('x', encoding='utf-8') as stream:
        stream.write(code)
    source = ('on run argv\nset scriptPath to item 1 of argv\ntell application id "' + APPS[app]
              + '"\nDoScriptFile (POSIX file scriptPath)\nend tell\nend run')
    try:
        result = osascript(lease, 'readiness script', ['osascript', '-e', source, str(probe_script)],
                           READINESS_SCRIPT_TIMEOUT, extra={'marker': str(marker)})
    except subprocess.TimeoutExpired as exc:
        # Finish only on evidence: the marker proves the probe script completed; nothing else was dispatched.
        found = marker_evidence(marker, app, READINESS_EVIDENCE_GRACE)
        if found is None:
            raise AdobeError('Adobe readiness script timed out after %d s (display %s) and wrote no marker within %d s; '
                             'inspect startup/dialog state before retrying'
                             % (READINESS_SCRIPT_TIMEOUT, display['after'], READINESS_EVIDENCE_GRACE)) from exc
        if lease is not None:
            lease['osascript'][-1].update(state='returned', evidence=found)
            _persist(lease)
        raise AdobeError('Adobe readiness answered late (over %d s; display %s before the probe): its marker proves the '
                         'probe finished and nothing else was dispatched. The operation stopped before any composition '
                         'script. The lease records cause `returned`: release it with `session.py recover --app %s '
                         '--release-own --generation TOKEN` (the idle probe still decides), then run again'
                         % (READINESS_SCRIPT_TIMEOUT, display['before'], app)) from exc
    if result.returncode:
        raise AdobeError('Adobe readiness script refused; inspect permissions/startup dialogs: ' + result.stderr.strip())
    try:
        report = validate_readiness_marker(marker, app)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise AdobeError('Adobe scripting engine is not ready: ' + str(exc) + '; no composition/document script was dispatched') from exc
    return dict(report, display=display)


def run_script(app, script_path, output_dir, verify=None, pre_dispatch=None, estimate=None,
               separate_receipt=False):
    """Only called by typed recipe builders after regenerating/checking their package.

    AppleScript receives the script path as argv, never interpolated code. An OS
    permission error needs director action; the uncertain lease deliberately stays.
    """
    script = Path(script_path).resolve()
    out = Path(output_dir).resolve()
    if script.parent != out or script.suffix != '.jsx' or not script.is_file():
        raise AdobeError('Script must be a generated JSX directly in its package')
    if app not in ('after-effects', 'photoshop', 'illustrator'):
        raise AdobeError('No script transport for this application')
    if app == 'illustrator' and (verify is None or pre_dispatch is None or separate_receipt):
        raise AdobeError('Illustrator requires a typed package, window check and native verifier')
    # Recipe runners verify their complete manifest before invoking this internal API.
    command = ('DoScriptFile (POSIX file scriptPath)' if app == 'after-effects'
               else 'do javascript scriptText')
    source = ('on run argv\nset scriptPath to item 1 of argv\nset scriptText to read (POSIX file scriptPath) as «class utf8»\ntell application id "' + APPS[app] +
              '"\n' + command + '\nend tell\nend run')
    if estimate is None:  # a generated script builds a project or still; it renders no movie
        import storage_plan
        estimate = storage_plan.estimate('script_light')
    _attestation_key()      # a key problem must surface before Adobe is touched, not after it has run
    with application_operation(app, out, estimate=estimate) as lease:
        readiness = readiness_probe(app, out, lease)
        if app == 'illustrator':
            if readiness['documents']:
                return None  # clean deferral, no JSX dispatched, no uncertain lease
            if pre_dispatch(readiness) is not True:
                return None  # window closed after a successful read-only check
        elif pre_dispatch is not None:
            pre_dispatch()
        try:
            p = osascript(lease, 'script', ['osascript', '-e', source, str(script)], 120)
        except subprocess.TimeoutExpired as e:
            raise AdobeError('Adobe timed out; result uncertain. Inspect app/report; do not retry.') from e
        if p.returncode:
            raise AdobeError('Adobe refused/failed. Check macOS Automation permission or app dialog; do not retry: ' + p.stderr.strip())
        script_sha = hashlib.sha256(script.read_bytes()).hexdigest()
        receipt = f'{script.stem}-transport.json' if separate_receipt else 'transport.json'
        atomic_json(out / receipt, {'app': app, 'state': 'returned', 'script_sha256': script_sha,
                    'stdout': p.stdout.strip(), 'readiness': readiness,
                    'attestation': transport_attestation(app, script_sha, lease['generation'])})
        if verify is not None:
            verify()
    return p.stdout.strip()
