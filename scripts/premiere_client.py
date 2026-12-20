#!/usr/bin/env python3
"""Premiere Connector stdio client: one operator drives Premiere through the premiere-connector MCP server.

Standard library only. For the session that holds the Premiere lease when its harness does not expose the
connector's tools (for example, orchestration where sub-agents lack the connector: the orchestrator is then
the operator). Sub-agents never run this. It enforces the same deny list as the harness adapters.

  premiere_client.py list    [--project ROOT]                      tools the server offers; denied ones marked
  premiere_client.py call    TOOL ['{json}'] [TOOL ['{json}'] ...]  call tools in order, one server session
  premiere_client.py probe   [--project ROOT]                      live get_status + denied-tool refusal check

Options: --project ROOT (adds the project's .claude/settings.json deny rules), --timeout S per call
(default 90, env FILM_EDITOR_PRC_TIMEOUT), --wait S for the Premiere panel to connect (default 15), --json.

The server is found as in session.py: FILM_EDITOR_CONNECTOR_NODE/_SERVER, else FILM_EDITOR_HOME/connector.json.

Deny list: the skill's canonical list (assets/harness/claude-settings.json) plus any premiere-connector rule in
the project's .claude/settings.json and .claude/settings.local.json. A project can add denied tools, never remove
one; `mcp__premiere-connector__*`, the bare `mcp__premiere-connector` and glob patterns are honoured. A denied tool
is refused here and is never sent to the server. A `call` sequence with a denied tool is refused whole, before
anything is sent; it stops at the first tool error.

Exit codes: 0 ok, 1 usage, 2 refused (denied tool) or tool error, 3 connector not configured,
4 timeout (Premiere did not answer), 5 server failed or Premiere not connected.
"""
import argparse
import fnmatch
import json
import math
import os
import queue
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402
from production_roots import storage_pauses  # noqa: E402

SKILL = Path(__file__).resolve().parents[1]
SERVER_NAME = "premiere-connector"
PREFIX = f"mcp__{SERVER_NAME}__"
PROTOCOL = "2024-11-05"
INIT_TIMEOUT = 20.0
EXPORT_OBSERVE_INTERVAL = 15.0
BLOCKING_EXPORTS = frozenset({"export_sequence", "export_audio"})

TIMEOUT_DIAGNOSIS = (
    "Premiere did not answer {tool} within {secs:g}s. Possible causes include a modal dialog (save, offline media, "
    "warning or crash report), a long render or import, or a busy panel. Ask the operator to check Premiere "
    "without dismissing a dialog that has not been identified. If storage disconnected, verify the original "
    "volumes and check Premiere's media state after remount. Do not repeat a mutation blindly: it may have applied. Re-read "
    "get_status, get_project_info and the timeline before retrying."
)
NOT_CONNECTED = (
    "the connector server runs but the Premiere panel is not connected: Premiere must be running with "
    "Window > Extensions > Premiere Connector open (or a dialog is blocking the panel). Never enable CEP "
    "debug mode or work around the connector."
)


# ---- busy scripting engine (2026-12-19 incident: refresh_media held Premiere's engine for minutes; each 60 s client
# timeout queued another request behind it and the panel looked dead). A timeout leaves a host-level marker; while it
# is unresolved a client sends ONE lightweight engine probe and never re-sends the request that timed out.
BUSY_PATH = Path(os.environ.get("SPLICE87_PREMIERE_BUSY", str(Path.home() / ".splice87" / "state" / "premiere-busy.json")))
BUSY_TTL = 1800.0                     # an older marker is ignored (Premiere restarted or long since free)
ENGINE_PROBE = "get_project_info"     # answered by Premiere's scripting engine, read-only and fast (≈3 s)
ENGINE_PROBE_SECS = 20.0
PANEL_ONLY = ("get_status",)          # answered by the panel/agent, not the engine: never gated, never marks busy
LONG_BLOCKING = {"refresh_media": 900.0}   # tools observed to block the engine for minutes: default deadline


def request_key(tool, arguments):
    import hashlib
    return hashlib.sha1((tool + json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()[:16]


def busy_marker():
    try:
        m = json.loads(BUSY_PATH.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(m, dict) or time.time() - float(m.get("since", 0)) > BUSY_TTL:
        return None
    return m


def mark_busy(tool, arguments, secs):
    try:
        BUSY_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = BUSY_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"tool": tool, "key": request_key(tool, arguments), "since": time.time(),
                                   "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "deadline_s": secs, "pid": os.getpid()}))
        os.replace(tmp, BUSY_PATH)
    except OSError:
        pass


def clear_busy():
    try:
        BUSY_PATH.unlink()
    except OSError:
        pass


class ClientError(Exception):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


class ExportObservation:
    """Observe the requested output while the single blocking export RPC is in flight."""

    def __init__(self, tool, output):
        self.tool = tool
        self.output = Path(output) if isinstance(output, str) and os.path.isabs(output) else None
        self.started = time.monotonic()
        self.next_sample = self.started + EXPORT_OBSERVE_INTERVAL
        self.last_change = None
        self.previous = self.signature()

    def signature(self):
        if self.output is None:
            return None
        try:
            info = self.output.lstat()
        except OSError:
            return None
        if stat.S_ISREG(info.st_mode):
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
        return None

    def evidence(self, now):
        current = self.signature()
        if current is not None and current != self.previous:
            self.last_change = now
        self.previous = current
        if current is not None and self.last_change is not None:
            return f"output {current[2]:,} bytes, last observed file change {now - self.last_change:.0f}s ago"
        return "output change unobserved (the encoder may buffer or use a temporary file)"

    def sample(self):
        now = time.monotonic()
        if now >= self.next_sample:
            self.next_sample = now + EXPORT_OBSERVE_INTERVAL
            print(f"{self.tool}: waiting for Premiere ({now - self.started:.0f}s elapsed), {self.evidence(now)}",
                  file=sys.stderr, flush=True)

    def unconfirmed(self, reason, code):
        return ClientError(f"{self.tool}: export outcome unconfirmed ({reason}). {self.evidence(time.monotonic())}. "
                           "Premiere may still be encoding or may have completed. Inspect the encoder and verify "
                           "the rendered file after it closes. Do not retry the export or restart Premiere on "
                           "connector evidence alone.", code)

    def check_connector_error(self, message):
        # prmcp's bridge can report its own timeout or an in-flight socket disconnect before our RPC deadline.
        msg = message.lower()
        if "premiere pro did not answer within " in msg:
            raise self.unconfirmed("Premiere bridge timed out", 4)
        if "premiere pro panel disconnected" in msg:
            raise self.unconfirmed("Premiere panel disconnected", 5)


def session_environment():
    import session
    return session.environment()


def is_storage_sensitive(tool):
    return tool == "save_project" or tool.startswith("export_")


def require_storage_ready(project, tool):
    if not project:
        raise ClientError(f"{tool} requires the production root (--project) for storage checks.", 2)
    try:
        paused = storage_pauses(project)
    except OSError as exc:
        raise ClientError(f"{tool} blocked because the storage pause could not be checked: {exc}", 2) from exc
    if paused:
        raise ClientError(f"{tool} blocked by a recorded storage pause. Verify the remount and Premiere "
                          "media state and use native_build.py --resume --storage-verified.", 2)



def connector_paths():
    """(node, server) or None. Environment variables win over FILM_EDITOR_HOME/connector.json."""
    try:
        data = data_home()   # at call time, not import
        cfg = json.loads((data / "connector.json").read_text())
    except (OSError, ValueError):
        cfg = {}
    node = os.environ.get("FILM_EDITOR_CONNECTOR_NODE") or cfg.get("node")
    server = os.environ.get("FILM_EDITOR_CONNECTOR_SERVER") or cfg.get("server")
    return (str(Path(node).expanduser()), str(Path(server).expanduser())) if node and server else None


def simulated_connector(client=None):
    """Recognize the test boundary and the fake connector even when selected by the local config or a symlink."""
    if os.environ.get("SPLICE87_APP_BOUNDARY") == "fake":
        return True
    paths = connector_paths()
    server = Path(os.environ.get("FILM_EDITOR_CONNECTOR_SERVER") or (paths[1] if paths else ""))
    if server.name.startswith("fake") or server.resolve().name.startswith("fake"):
        return True
    return client is not None and "fake" in str(client.server_info.get("version", "")).lower()


def _rules(path):
    """Deny patterns for this server in one settings file: tool names or globs; '*' denies every tool."""
    try:
        rules = json.loads(Path(path).read_text()).get("permissions", {}).get("deny", [])
    except (OSError, ValueError, AttributeError):
        return set()
    out = set()
    for r in rules:
        if not isinstance(r, str):
            continue
        if r in (f"mcp__{SERVER_NAME}", f"mcp__{SERVER_NAME}__"):
            out.add("*")                                  # the whole server denied
        elif r.startswith(PREFIX):
            out.add(r[len(PREFIX):] or "*")
    return out


def is_denied(tool, patterns):
    # The guarded deletion still performs the operation that legacy project rules may forbid.
    operations = (tool, "delete_sequence") if tool == "delete_inactive_sequence" else (tool,)
    return any(operation == pattern or fnmatch.fnmatchcase(operation, pattern)
               for operation in operations for pattern in patterns)


def default_denied():
    """The skill's canonical deny list. Missing or unreadable is an error: never run without it."""
    denied = _rules(SKILL / "assets" / "harness" / "claude-settings.json")
    if not denied:
        raise ClientError("the skill's canonical deny list (assets/harness/claude-settings.json) is missing or empty", 1)
    return denied


def denied_tools(project=None):
    """Canonical list plus the project's own premiere-connector deny rules: a project can only add."""
    denied = default_denied()
    if project:
        for name in ("settings.json", "settings.local.json"):
            denied |= _rules(Path(project) / ".claude" / name)
    return denied


class Client:
    """A stdio MCP client for one server process. Use as a context manager."""

    def __init__(self, node, server, denied, timeout=90.0, log=None, storage_check=None, project=None):
        self.cmd = [node, server]
        self.log = Path(log) if log else None          # optional JSONL audit of every tool call
        self.denied = set(denied)
        self.timeout = timeout
        # storage_check(level): raises when production storage went away (production_roots.MountedStorage.check).
        # Called with "send" before every tool call, "save" before save_project, and plainly while a reply is awaited.
        self.project = project
        self.storage_check = storage_check
        self.sent_calls = 0                            # tool calls written to the server (any = Premiere was in use)
        self.proc = None
        self.lines = queue.Queue()
        self.stderr = []
        self.next_id = 0

    def _storage(self, level=None):
        if self.storage_check:
            self.storage_check(level) if level else self.storage_check()

    def __enter__(self):
        self._storage()
        try:
            self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, bufsize=1)
        except OSError as e:
            raise ClientError(f"could not start the connector server ({e})", 5)
        threading.Thread(target=self._pump, args=(self.proc.stdout, self.lines), daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()
        try:
            init = self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                        "clientInfo": {"name": "film-editor", "version": "1"}},
                         timeout=INIT_TIMEOUT, label="initialize")
            self.server_info = init.get("serverInfo") or {}
            self.notify("notifications/initialized")
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc):
        self.close()

    @staticmethod
    def _pump(stream, q):
        for line in stream:
            q.put(line)
        q.put(None)

    def _drain(self):
        for line in self.proc.stderr:
            self.stderr.append(line.rstrip())
            del self.stderr[:-40]

    def close(self):
        if not self.proc:
            return
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def _send(self, msg):
        self._storage()
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise ClientError("the connector server exited" + self._tail(), 5)

    def _tail(self):
        tail = [l for l in self.stderr if l][-3:]
        return (": " + " | ".join(tail)) if tail else ""

    def notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})})

    def request(self, method, params=None, timeout=None, label=None):
        tool = (params or {}).get("name", "") if method == "tools/call" else ""
        thread = os.environ.get("CODEX_THREAD_ID")
        if thread and tool and not tool.startswith(("get_", "find_", "list_")):
            import session
            with session.locked(session.PREMIERE_LEASE):
                try:
                    lease = session.load_lease(session.PREMIERE_LEASE)
                    project = (lease or {}).get("project")
                    if session.retired_thread(project, thread) or session.retired_thread(self.project, thread):
                        raise ClientError("this thread was retired from the production. Continue in the receiving session.", 2)
                    if (not project or not self.project or Path(project).resolve() != Path(self.project).resolve()
                            or lease["holder"].get("thread_id") != thread):
                        raise ClientError("mutation needs the exact project and its Premiere lease for this thread", 2)
                    project_lease = session.load_lease(session.lease_path(project))
                    if (not project_lease or project_lease.get("project") != project
                            or not session.same_process(project_lease["holder"], lease["holder"])):
                        raise ClientError("mutation needs both production leases for the same thread", 2)
                except (OSError, ValueError) as exc:
                    raise ClientError("the production thread fence could not be verified", 2) from exc
                import adobe_scheduler    # the Adobe write boundary, as the fenced thread, under the lease lock
                refusal = adobe_scheduler.write_gate(lease["holder"], tool, self.project, release=False)
                if refusal:
                    raise ClientError(refusal, 2)
                return self._saved(tool, lease["holder"], self._request(method, params, timeout, label, tool))
        if tool and not tool.startswith(("get_", "find_", "list_")):
            import adobe_scheduler        # the Adobe write boundary: scheduler participation is not optional
            refusal = adobe_scheduler.write_gate(session_environment(), tool, self.project)
            if refusal:
                raise ClientError(refusal, 2)
            return self._saved(tool, None, self._request(method, params, timeout, label, tool))
        return self._request(method, params, timeout, label, tool)

    def _saved(self, tool, holder, reply):
        """After a successful save, a persistent checkpoint, written by the client rather than remembered by the
        agent, so a compaction or a lost process always finds the last saved state recorded."""
        if "save" in tool.lower() and self.project:
            try:
                import adobe_scheduler
                adobe_scheduler.saved_checkpoint(self.project, holder or session_environment(), tool)
            except Exception:
                pass
        return reply

    def _request(self, method, params, timeout, label, tool):
        self.next_id += 1
        rid = self.next_id
        secs = self.timeout if timeout is None else timeout
        if method == "tools/call" and timeout is None and tool in LONG_BLOCKING:
            secs = max(secs, LONG_BLOCKING[tool])
        if method == "tools/call" and tool not in PANEL_ONLY and not getattr(self, "_probing", False):
            self._gate_busy(tool, ((params or {}).get("arguments") or {}))
        export = None
        if method == "tools/call":
            if is_storage_sensitive(tool):
                require_storage_ready(self.project, tool)
            self._storage("save" if tool == "save_project" else "send")
            if tool in BLOCKING_EXPORTS:
                if not math.isfinite(secs) or secs <= 0:
                    raise ClientError("export connector deadline must be positive and finite", 1)
                export = ExportObservation(tool, ((params or {}).get("arguments") or {}).get("outputPath"))
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, **({"params": params} if params is not None else {})})
        if method == "tools/call":
            self.sent_calls += 1
        end = time.monotonic() + secs
        while True:
            self._storage()
            left = end - time.monotonic()
            if left <= 0:
                if export:
                    raise export.unconfirmed(f"no connector reply within {secs:g}s", 4)
                if method == "tools/call" and tool not in PANEL_ONLY and not getattr(self, "_probing", False):
                    mark_busy(tool, ((params or {}).get("arguments") or {}), secs)
                raise ClientError(TIMEOUT_DIAGNOSIS.format(tool=label or method, secs=secs)
                                  + " Do not resend it: run premiere_recover.py (bounded diagnosis and recovery).", 4)
            if export:
                export.sample()
            try:
                line = self.lines.get(timeout=min(left, 1.0))
            except queue.Empty:
                continue
            self._storage()
            if line is None:
                if export:
                    raise export.unconfirmed("connector server exited before replying", 5)
                raise ClientError("the connector server exited" + self._tail(), 5)
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") != rid:
                continue                     # server notifications and stale replies
            if "error" in msg:
                err = msg["error"]
                if export:
                    export.check_connector_error(str(err.get("message", "")))
                raise ClientError(f"{label or method}: server error {err.get('code')}: {err.get('message')}", 2)
            result = msg.get("result", {})
            if method == "tools/call" and tool not in PANEL_ONLY and BUSY_PATH.exists():
                clear_busy()                 # the engine answered: whatever held it has finished
            if export and result.get("isError"):
                for content in result.get("content", []):
                    if content.get("type") == "text":
                        export.check_connector_error(content.get("text", ""))
            return result

    def _gate_busy(self, tool, arguments):
        """Refuse to queue work behind a scripting engine that last timed out, unless one bounded probe shows it free."""
        if getattr(self, "_busy_ok", False):
            return
        m = busy_marker()
        if not m:
            self._busy_ok = True
            return
        age = int(time.time() - float(m["since"]))
        if m.get("key") == request_key(tool, arguments):
            raise ClientError(f"{tool} with these arguments timed out {age} s ago and may still be running in Premiere; "
                              "it is not resent. Run premiere_recover.py, then re-read the state before deciding.", 4)
        self._probing = True
        try:
            self._request("tools/call", {"name": ENGINE_PROBE, "arguments": {}}, ENGINE_PROBE_SECS, ENGINE_PROBE, ENGINE_PROBE)
        except ClientError as e:
            if e.code == 4:
                raise ClientError(f"Premiere's scripting engine is still busy with {m.get('tool')} (timed out {age} s ago): "
                                  f"{ENGINE_PROBE} got no answer in {ENGINE_PROBE_SECS:g} s, so {tool} was not queued "
                                  "behind it. Run premiere_recover.py.", 4) from e
            raise
        finally:
            self._probing = False
        clear_busy()
        self._busy_ok = True

    def list_tools(self):
        return [t["name"] for t in self.request("tools/list", label="tools/list").get("tools", [])]

    def _audit(self, tool, arguments, text, is_error):
        if not self.log:
            return
        self._storage()
        try:
            with self.log.open("a") as f:
                f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": tool, "args": arguments,
                                    "error": is_error, "out": text[:2000]}) + "\n")
        except OSError:
            pass                                     # the audit never stops an operation

    def call(self, tool, arguments=None, timeout=None):
        """{'tool', 'text', 'is_error'}; a denied tool raises before anything is sent."""
        if is_denied(tool, self.denied):
            self._audit(tool, arguments or {}, "refused by the deny list", True)
            raise ClientError(f"{tool} is denied for this project; it was not sent to Premiere. "
                              "Never work around a denied tool: say it is unavailable.", 2)
        result = self.request("tools/call", {"name": tool, "arguments": arguments or {}}, timeout=timeout, label=tool)
        text = "\n".join(c.get("text", f"[{c.get('type', '?')}]") for c in result.get("content", []))
        self._audit(tool, arguments or {}, text, bool(result.get("isError")))
        return {"tool": tool, "text": text, "is_error": bool(result.get("isError"))}

    def call_json(self, tool, _timeout=None, **arguments):
        """Call a tool and return its result as data. Raises ClientError (code 2) when the tool reports an error.
        `_timeout` overrides the client's per-call timeout for this call (a large import needs longer, and a
        status query after a timeout needs shorter).

        prmcp mutations can answer with two JSON text blocks: the result, then a change report. The first block
        that parses as JSON is the result; text that is not JSON is returned as a string."""
        if is_denied(tool, self.denied):
            self.call(tool)                       # raises the refusal
        result = self.request("tools/call", {"name": tool, "arguments": arguments}, timeout=_timeout, label=tool)
        blocks = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
        self._audit(tool, arguments, "\n".join(blocks), bool(result.get("isError")))
        if result.get("isError"):
            raise ClientError(f"{tool}({json.dumps(arguments)[:300]}): {' '.join(blocks)[:800]}", 2)
        for b in blocks:
            try:
                return json.loads(b)
            except ValueError:
                continue
        return "\n".join(blocks)

    def status(self, wait=15.0):
        """get_status, retried until the panel reports connected or `wait` runs out: (connected, text)."""
        end = time.monotonic() + wait
        while True:
            r = self.call("get_status")
            connected = is_connected(r["text"]) and not r["is_error"]
            if connected or time.monotonic() >= end:
                return connected, r["text"]
            time.sleep(1.0)


def is_connected(text):
    try:
        data = json.loads(text)
    except ValueError:
        return '"connected": true' in text or "connected: true" in text.lower()
    return isinstance(data, dict) and data.get("connected") is True


def status_project(text):
    """The active project's name from a get_status answer, or None when it names none."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    proj = data.get("project") if isinstance(data, dict) else None
    if isinstance(proj, dict):
        proj = proj.get("name")
    return proj if isinstance(proj, str) and proj.strip() else None


def open_client(project=None, timeout=None, log=None, storage_check=None):
    paths = connector_paths()
    if not paths:
        raise ClientError("premiere-connector is not configured on this machine: run "
                          "`session.py connector --node PATH --server PATH`", 3)
    missing = [p for p in paths if not Path(p).is_file()]
    if missing:
        raise ClientError(f"premiere-connector files missing: {', '.join(missing)}", 3)
    if timeout is None:
        timeout = float(os.environ.get("FILM_EDITOR_PRC_TIMEOUT", "90"))
    return Client(*paths, denied=denied_tools(project), timeout=timeout, log=log, storage_check=storage_check, project=project)


def probe(project=None, wait=15.0, timeout=None):
    """The live production-startup check. Returns a report dict; raises ClientError on failure.

    1. the server starts and answers initialize and tools/list;
    2. get_status reports the Premiere panel connected (retried for `wait` seconds);
    3. every denied tool is refused by this client without reaching the server;
    4. reports denied tools the server still offers (the client refuses them; the server should hide them).
    """
    report = {"connected": False, "status": "", "denied": [], "refused": [], "server_exposes_denied": []}
    with open_client(project, timeout=timeout) as c:
        tools = c.list_tools()
        if "get_status" not in tools:
            raise ClientError("the connector server does not offer get_status: wrong server or version", 5)
        report["denied"] = sorted(c.denied)
        report["server_exposes_denied"] = sorted(t for t in tools if is_denied(t, c.denied))
        # every named denied tool, plus every offered tool a pattern denies
        targets = sorted({p for p in c.denied if not any(ch in p for ch in "*?[")} | set(report["server_exposes_denied"]))
        report["checked"] = targets
        for tool in targets:
            sent_before = c.next_id
            try:
                c.call(tool)
            except ClientError as e:
                if e.code == 2 and c.next_id == sent_before:
                    report["refused"].append(tool)
                    continue
                raise
            raise ClientError(f"denied tool {tool} was sent to the server: the deny list is not enforced", 2)
        connected, text = c.status(wait=wait)
        report["connected"], report["status"] = connected, text
        report["project"] = status_project(text)
        if not connected:
            raise ClientError(NOT_CONNECTED + f" get_status said: {text.strip()[:300]}", 5)
    return report


def parse_calls(items):
    """['tool', '{json}', 'tool2'] -> [(tool, args)]."""
    calls, i = [], 0
    while i < len(items):
        tool, args = items[i], {}
        if i + 1 < len(items) and items[i + 1].lstrip().startswith("{"):
            try:
                args = json.loads(items[i + 1])
            except ValueError as e:
                raise ClientError(f"arguments for {tool} are not valid JSON: {e}", 1)
            i += 1
        calls.append((tool, args))
        i += 1
    return calls


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["list", "call", "probe"])
    p.add_argument("items", nargs="*", help="for call: TOOL ['{json args}'] ...")
    p.add_argument("--project", help="project root; its .claude/settings.json deny rules are added")
    p.add_argument("--timeout", type=float, help="seconds per call (default 90, env FILM_EDITOR_PRC_TIMEOUT)")
    p.add_argument("--wait", type=float, default=45.0, help="seconds to wait for the connector (probe, call); the auto-start agent reconnects to each new server within a few seconds")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    out = []
    try:
        if a.cmd == "probe":
            r = probe(a.project, wait=a.wait, timeout=a.timeout)
            out.append(r)
            if not a.json:
                print(f"premiere-connector live: get_status connected · {len(r['refused'])}/{len(r['checked'])} "
                      "denied tools refused by the client before reaching the server")
                if r["server_exposes_denied"]:
                    print("NOTE: the server still offers " + ", ".join(r["server_exposes_denied"])
                          + " (refused here; the harness deny rules must refuse them too)")
        elif a.cmd == "list":
            with open_client(a.project, a.timeout) as c:
                tools = c.list_tools()
                out = [{"tool": t, "denied": is_denied(t, c.denied)} for t in tools]
                if not a.json:
                    for t in tools:
                        print(t + ("  [DENIED]" if is_denied(t, c.denied) else ""))
        else:
            calls = parse_calls(a.items)
            if not calls:
                raise ClientError("call needs at least one TOOL", 1)
            rc = 0
            denied = denied_tools(a.project)
            refused = [t for t, _ in calls if is_denied(t, denied)]
            if refused:                       # refuse the whole sequence before anything is sent
                for tool in refused:
                    msg = (f"{tool} is denied for this project; nothing in this sequence was sent to Premiere. "
                           "Never work around a denied tool: say it is unavailable.")
                    out.append({"tool": tool, "refused": msg})
                    if not a.json:
                        print(f"== {tool} REFUSED\n{msg}")
                if a.json:
                    print(json.dumps(out, indent=2))
                return 2
            for tool, _ in calls:
                if is_storage_sensitive(tool):
                    require_storage_ready(a.project, tool)
            with open_client(a.project, a.timeout) as c:
                connected, text = c.status(wait=a.wait)
                if not connected:
                    raise ClientError(NOT_CONNECTED + f" get_status said: {text.strip()[:300]}", 5)
                for tool, args in calls:
                    if is_storage_sensitive(tool):
                        info = c.call_json("get_project_info")
                        path = info.get("path") if isinstance(info, dict) else None
                        active = Path(path).resolve() if path else None
                        if not active or not active.is_relative_to(Path(a.project).resolve()):
                            raise ClientError(f"{tool} refused: the open Premiere project is outside --project.", 2)
                        for directory in active.parents:
                            require_storage_ready(directory, tool)
                    r = c.call(tool, args)
                    out.append(r)
                    if not a.json:
                        print(f"== {tool}{' ERROR' if r['is_error'] else ''}\n{r['text']}")
                    if r["is_error"]:
                        rc = 2
                        break                 # stop at the first tool error: later calls may depend on it
            if a.json:
                print(json.dumps(out, indent=2))
            return rc
        if a.json:
            print(json.dumps(out[0] if a.cmd == "probe" else out, indent=2))
        return 0
    except ClientError as e:
        if a.json:
            print(json.dumps({"error": str(e), "code": e.code}))
        else:
            print(f"premiere-connector: {e}", file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
