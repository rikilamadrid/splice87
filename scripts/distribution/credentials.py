"""Secrets live only in the macOS Keychain, one service per brand. They never pass through arguments, files or output."""
from __future__ import annotations

import ctypes as C
import json
import sys

from .core import Stop

# Stored account names. "entrega" is the name studios already in use gave their hosting record; keeping it avoids a new login.
ACCOUNTS = {"youtube": "youtube", "instagram": "instagram", "hosting": "entrega"}


class Keychain:
    def __init__(self, service):
        self.service = service.encode()

    def get(self, name):
        return self._access(name)

    def put(self, name, value):
        self._access(name, value)

    def remove(self, name):
        self._access(name, remove=True)

    def _access(self, name, put=None, remove=False):
        if name not in ACCOUNTS:
            raise Stop("Unknown credential name")
        if sys.platform != "darwin":
            if put is not None or remove:
                raise Stop("Credentials need the macOS Keychain")
            return None
        key = ACCOUNTS[name].encode()
        sec = C.CDLL("/System/Library/Frameworks/Security.framework/Security")
        cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        p, ui, s = C.c_void_p, C.c_uint32, C.c_char_p

        def function(lib, method, *args):
            f = getattr(lib, method)
            f.argtypes, f.restype = args, C.c_int32
            return f
        find = function(sec, "SecKeychainFindGenericPassword", p, ui, s, ui, s, p, p, p)
        length, data, item = ui(), p(), p()
        where = (None, len(self.service), self.service, len(key), key)
        status = find(*where, C.byref(length), C.byref(data), C.byref(item))
        try:
            if status not in (0, -25300):
                raise Stop("The Keychain is locked or refused access")
            if remove:
                if not status and function(sec, "SecKeychainItemDelete", p)(item):
                    raise Stop("The credential could not be removed")
                return None
            if put is None:
                return None if status else json.loads(C.string_at(data, length.value))
            blob = json.dumps(put).encode()
            code = (function(sec, "SecKeychainAddGenericPassword", p, ui, s, ui, s, ui, s, p)(*where, len(blob), blob, None) if status
                    else function(sec, "SecKeychainItemModifyAttributesAndData", p, p, ui, s)(item, None, len(blob), blob))
            if code:
                raise Stop("The credential could not be saved")
            return None
        finally:
            if data.value:
                function(sec, "SecKeychainItemFreeContent", p, p)(None, data)
            if item.value:
                release = cf.CFRelease
                release.argtypes, release.restype = (p,), None
                release(item)


class Memory:
    """For simulations and tests."""

    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, name):
        return self.values.get(name)

    def put(self, name, value):
        self.values[name] = value

    def remove(self, name):
        self.values.pop(name, None)


def linked(store):
    """Which records exist. Never returns a secret."""
    return {name: bool(store.get(name)) for name in ACCOUNTS}
