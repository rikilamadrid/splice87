"""Private continuity snapshots. The lease and task ledger remain authoritative."""

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import socket
import subprocess
import tempfile
from pathlib import Path


SCHEMA = 'splice87.session-checkpoint/1'
BOUNDARIES = ('delegation', 'render', 'implementation', 'native', 'integration', 'context-reset', 'handoff', 'progress')
CHECKPOINT_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}')


def session():
    import session as guard
    return guard


def location(key=None, project=None):
    if key is None:
        if project is None:
            raise ValueError('give --id or --project')
        key = 'project-' + hashlib.sha256(os.fsencode(Path(project).resolve())).hexdigest()[:20]
    if not CHECKPOINT_ID.fullmatch(key):
        raise ValueError('checkpoint ID must be a short slug')
    return session().DATA / 'coordination' / 'checkpoints' / f'{key}.json'


def read(path):
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    if not isinstance(doc, dict) or doc.get('schema') != SCHEMA:
        raise ValueError('unrecognized checkpoint format')
    return doc


def private_save(path, document):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(document, out, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def git_snapshot(worktree):
    def git(*args):
        res = subprocess.run(['git', '--no-optional-locks', '-C', str(worktree), *args],
                             capture_output=True, timeout=10, check=True)
        return os.fsdecode(res.stdout)

    worktree = Path(worktree).resolve()
    root = Path(git('rev-parse', '--show-toplevel').rstrip('\n')).resolve()
    branch = git('rev-parse', '--abbrev-ref', 'HEAD').strip()
    return dict(worktree=str(root), branch=None if branch == 'HEAD' else branch,
                head=git('rev-parse', '--verify', 'HEAD').strip(),
                changes=git('status', '--porcelain=v1', '-z', '--untracked-files=all', '--no-renames').split('\0')[:-1])


def allowance(percent=None, source=None):
    if percent is None and source is None:
        return dict(percent_remaining=None, source=None, mode='periodic-checkpoints')
    if percent is None or not 0 <= percent <= 100 or not (source or '').strip():
        raise ValueError('account usage requires both a valid remaining percentage and an observed source')
    mode = ('handoff' if percent < 5 else 'no-new-workers' if percent < 10 else
            'finish-current' if percent < 20 else 'normal')
    return dict(percent_remaining=percent, source=source, mode=mode, observed_at=session().now())


def owner_relation(owner, env, workstation):
    s = session()
    if workstation != socket.gethostname() or not owner.get('pid_started'):
        return 'unverified'
    if s.same_process(owner, env):
        return 'current'
    if owner.get('harness') == env.get('harness') == 'codex' and (owner.get('pid'), owner.get('pid_started')) == (
            env.get('pid'), env.get('pid_started')):
        return 'unverified'  # a shared server's PID cannot attest to a different thread
    state = s.proc_status(owner.get('pid'), owner.get('pid_started'))['state']
    return 'exited' if state in {'absent', 'reused', 'zombie'} else 'live' if state == 'alive' else 'unverified'


def observed_allowance(doc, env):
    if doc and owner_relation(doc['owner'], env, doc['workstation']) == 'current':
        usage = doc['usage']
        if usage.get('observed_at'):
            age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(usage['observed_at'])
            if dt.timedelta(0) <= age <= dt.timedelta(hours=1):
                return usage
    return allowance()


def current_allowance(project, env):
    """Use only a recent observation from this exact host session, never a predecessor's balance."""
    return observed_allowance(read(location(project=project)), env)


def file_state(path):
    try:
        st = path.stat()
        return dict(size=st.st_size, updated_ns=st.st_mtime_ns)
    except FileNotFoundError:
        return None
    except OSError:
        return {'state': 'unavailable'}


def lease_snapshot(project):
    s = session()
    lease_paths = {'premiere': s.PREMIERE_LEASE}
    if project and Path(project).is_dir():
        lease_paths['project'] = s.lease_path(project)
    for app in ('after-effects', 'photoshop', 'media-encoder', 'blender'):
        lease_paths[app] = s.application_lease_path(app)
    leases = {}
    for name, path in lease_paths.items():
        row = s.load(path)
        if row:
            holder = row.get('holder') or {}
            leases[name] = dict(generation=row.get('generation'), project=row.get('project'), holder=holder,
                                process=s.proc_status(holder.get('pid'), holder.get('pid_started'))['state'])
        elif path.exists():
            leases[name] = dict(process='unavailable')
    return leases


def project_state(project):
    if not project or not Path(project).is_dir():
        return None
    s = session()
    task_path = s.tasks_path(project)
    ledger = s.load(task_path)
    tasks = []
    for key, task in (ledger or {}).get('tasks', {}).items():
        runs = (task.get('phase') or {}).get('runs', {})
        tasks.append(dict(id=key, status=task['status'], owner=task.get('owner'), files=task.get('files', []),
                          runs=[dict(id=run_id, **{k: run.get(k) for k in (
                              'worker_id', 'harness', 'mechanism', 'status', 'outputs', 'dependencies',
                              'evidence', 'process', 'started_at', 'finished_at')}) for run_id, run in runs.items()]))
    return dict(tasks=tasks, task_ledger='recorded' if ledger is not None else
                'unavailable' if task_path.exists() else 'absent',
                continuations=s.leftovers(project), inflight=s.inflight_operations(project))


def tracked_process(pid, owner):
    """Record identity and reachability. Explicit observations do not grant control of a process."""
    info = session().proc_status(pid)
    result = dict(pid=pid, pid_started=info.get('started'), state=info['state'], ownership='unverified')
    if owner.get('pid_started'):
        current = pid
        seen = set()
        while current and current not in seen and len(seen) < 30:
            seen.add(current)
            row = session().proc(current)
            if not row:
                break
            if current == owner['pid'] and row[1] == owner['pid_started']:
                result['ownership'] = 'harness-process-tree'
                break
            current = row[0]
    return result


def snapshot(path, env, *, identity, initiative, boundary, next_operation, project=None, worktree=None,
             verified=None, specialists=(), pids=(), artifacts=(), tests=(), prs=(), remaining=(),
             usage=None, handoff_from=None):
    s = session()
    project = str(Path(project).resolve()) if project else None
    owner = {k: env.get(k) for k in ('harness', 'pid', 'pid_started', 'thread_id')}
    git = git_snapshot(worktree) if worktree else None
    if verified and (not git or git['head'] != verified):
        raise ValueError('--verified-commit must match the worktree HEAD exactly')
    with s.locked(path):
        old = read(path)
        if old:
            relation = owner_relation(old['owner'], env, old['workstation'])
            if relation == 'live':
                raise ValueError('the previous checkpoint owner is still live; use a different ID or its handoff')
            # Some tool hosts cannot expose the runner PID. An explicit handoff acknowledgment preserves that uncertainty.
            if relation == 'unverified' and handoff_from != old['recorded_at']:
                raise ValueError('previous ownership is unverified; reconcile workers first and pass --handoff-from with its recorded_at')
        doc = dict(schema=SCHEMA, identity=identity, owner=owner, workstation=socket.gethostname(),
                   recorded_at=dt.datetime.now(dt.timezone.utc).isoformat(), initiative=initiative, boundary=boundary, next_operation=next_operation,
                   project=project, git=git, verified_commit=verified, usage=usage or observed_allowance(old, env),
                   specialists=list(specialists), processes=[tracked_process(pid, owner) for pid in pids],
                   artifacts={str(Path(p).resolve()): file_state(Path(p)) for p in artifacts},
                   tests=list(tests), pr_dependencies=list(prs), remaining=list(remaining),
                   production=project_state(project), leases=lease_snapshot(project))
        private_save(path, doc)
    return doc


def inspect(doc, env):
    same_host = doc['workstation'] == socket.gethostname()
    process = {p['pid']: session().proc_status(p['pid'], p['pid_started'])['state']
               if same_host and p['pid_started'] else 'unverified' for p in doc['processes']}
    git = doc['git']
    current = None
    if git:
        try:
            current = git_snapshot(git['worktree'])
        except (OSError, subprocess.SubprocessError):
            current = None
    production = project_state(doc['project'])
    if production:
        for task in production['tasks']:
            for run in task['runs']:
                if run['status'] != 'done' or not run['evidence']:
                    continue
                try:
                    observed = session().phase_evidence(Path(doc['project']), run['evidence'])
                    run['evidence_matches'] = observed == run['evidence']
                except (ValueError, OSError):
                    run['evidence_matches'] = False
    return dict(owner=owner_relation(doc['owner'], env, doc['workstation']), processes=process,
                git=current, worktree_matches=current == git if git and current else None,
                artifacts={p: file_state(Path(p)) == state if state is not None and 'size' in state else None
                           for p, state in doc['artifacts'].items()},
                production=production, leases=lease_snapshot(doc['project']))


def add_parser(parser):
    commands = parser.add_subparsers(dest='checkpoint_action', required=True)
    for action in ('save', 'show', 'recover'):
        sub = commands.add_parser(action)
        sub.add_argument('--id', help='stable name, e.g. my-film; otherwise use the production ID')
        sub.add_argument('--project', help='production folder whose leases and ledger are recorded')
        sub.add_argument('--json', action='store_true')
    save = commands.choices['save']
    for option in ('identity', 'initiative', 'next-operation'):
        save.add_argument('--' + option, required=True)
    save.add_argument('--boundary', required=True, choices=BOUNDARIES)
    save.add_argument('--worktree')
    save.add_argument('--verified-commit')
    save.add_argument('--handoff-from', help='previous recorded_at, after manually reconciling an unverified owner')
    save.add_argument('--account-remaining', type=float)
    save.add_argument('--account-source', help='host account usage display or other reliable observation')
    for option in ('specialist', 'artifact', 'test', 'pr', 'remaining'):
        save.add_argument('--' + option, action='append', default=[])
    save.add_argument('--pid', action='append', type=int, default=[])


def command(a):
    try:
        path = location(a.id, a.project)
        env = session().environment(getattr(a, 'harness', None))
        if a.checkpoint_action == 'save':
            if any(pid < 1 for pid in a.pid):
                raise ValueError('process IDs must be positive')
            doc = snapshot(path, env, identity=a.identity, initiative=a.initiative, boundary=a.boundary,
                           next_operation=a.next_operation, project=a.project, worktree=a.worktree,
                           verified=a.verified_commit, specialists=a.specialist, pids=a.pid, artifacts=a.artifact,
                           tests=a.test, prs=a.pr, remaining=a.remaining, handoff_from=a.handoff_from,
                           usage=allowance(a.account_remaining, a.account_source)
                           if a.account_remaining is not None or a.account_source is not None else None)
        else:
            doc = read(path)
            if doc is None:
                raise ValueError(f'no checkpoint at {path}')
        result = dict(path=str(path), checkpoint=doc)
        if a.checkpoint_action == 'recover':
            result['observed'] = inspect(doc, env)
        # Show and recover yield the evidence in full, for either host and without a separate dashboard.
        if a.json or a.checkpoint_action != 'save':
            print(json.dumps(result, indent=2))
        else:
            print(f"Saved {path} (account usage policy: {doc['usage']['mode']}). Next: {doc['next_operation']}")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        parser_error = f'checkpoint blocked: {err}'
        print(json.dumps({'error': parser_error}) if a.json else parser_error)
        return 2
