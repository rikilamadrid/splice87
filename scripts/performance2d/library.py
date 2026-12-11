"""Performance libraries: named poses and timed actions for a rig, stored as JSON and applied to a character.

A library file::

    {"character": "name", "rig": "rig name", "neutral": {channel: value},
     "poses":   {"listen": {channel: value, ...}, ...},
     "actions": {"bow": {"description": "...", "keys": [
                    {"t": 0.0, "pose": "listen", "set": {channel: value}, "tempo": "settle", "anticipate": 0.2},
                    ...]}}}

Pose values are absolute channel values (numbers, or strings for drawing swaps such as a hand or mouth).
An action is a short piece of acting (a bow, an emerge-and-grasp, an eye smile) whose keys are relative to
the time it is played, so the same action can be dropped anywhere in a scene and scaled in time.
Standard library only.
"""
import json


def load(path):
    with open(path, encoding="utf-8") as fh:
        lib = json.load(fh)
    lib.setdefault("poses", {})
    lib.setdefault("actions", {})
    lib.setdefault("neutral", {})
    return lib


def save(lib, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(lib, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")


def pose_values(lib, name, extra=None):
    """Neutral, then the named pose, then any extra channels."""
    out = dict(lib.get("neutral", {}))
    if name:
        if name not in lib["poses"]:
            raise KeyError("pose %r not in library %r" % (name, lib.get("character")))
        out.update(lib["poses"][name])
    if extra:
        out.update(extra)
    return out


def action_keys(lib, name, t0=0.0, speed=1.0):
    """The keys of an action as absolute (time, values, tempo, anticipate) tuples."""
    act = lib["actions"][name]
    out = []
    for k in act["keys"]:
        vals = dict(lib["poses"].get(k["pose"], {})) if k.get("pose") else {}
        vals.update(k.get("set", {}))
        out.append((t0 + k.get("t", 0.0) / speed, vals, k.get("tempo", "settle"), k.get("anticipate", 0.0)))
    return out


def play(character, lib, name, t0, speed=1.0):
    """Key an action onto a scene Character (its key_pose) starting at t0. Returns the end time."""
    end = t0
    for t, vals, tempo, anticipate in action_keys(lib, name, t0, speed):
        character.key_pose(t, vals, tempo=tempo, anticipate=anticipate)
        end = max(end, t)
    return end


def duration(lib, name, speed=1.0):
    keys = lib["actions"][name]["keys"]
    return max(k.get("t", 0.0) for k in keys) / speed if keys else 0.0


def validate(lib, rig=None):
    """Problems as strings: unknown poses in actions, channels for parts the rig does not have."""
    problems = []
    for an, act in lib.get("actions", {}).items():
        for k in act.get("keys", []):
            if k.get("pose") and k["pose"] not in lib["poses"]:
                problems.append("action %s: unknown pose %s" % (an, k["pose"]))
    if rig is not None:
        parts = set(rig.parts) | {"root"}
        for pn, pose in list(lib.get("poses", {}).items()) + [("neutral", lib.get("neutral", {}))]:
            for ch in pose:
                part = ch.split("@", 1)[0].split(".", 1)[0]
                if part not in parts and not part.startswith("prop"):
                    problems.append("pose %s: no part %s" % (pn, part))
    return problems
