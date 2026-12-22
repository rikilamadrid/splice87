"""HTTPS only, to a fixed list of official hosts. No redirects; headers, bodies and signed URLs are never logged."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import socket
import ssl
import urllib.parse as url
from pathlib import Path

from .core import Remote, Stop, Unreachable

HOSTS = {"www.googleapis.com", "youtube.googleapis.com", "youtubeanalytics.googleapis.com", "oauth2.googleapis.com",
         "graph.instagram.com", "graph.facebook.com"}


def request(endpoint, *, method="GET", token=None, data=None, form=None, file=None, headers=None, response_headers=False,
            limit=8 << 20, agent="Splice87Distribution/1.0"):
    dest = _checked(endpoint)
    if dest.hostname not in HOSTS:
        raise Stop("That host is not an official platform API")
    h = {"Accept": "application/json", "User-Agent": agent, **(headers or {})}
    if token:
        h["Authorization"] = "Bearer " + token
    body = None
    if data is not None:
        body, h["Content-Type"] = json.dumps(data).encode(), "application/json; charset=utf-8"
    if form is not None:
        body, h["Content-Type"] = url.urlencode(form).encode(), "application/x-www-form-urlencoded"
    stream = Path(file).open("rb") if file else None
    try:
        if stream:
            h["Content-Length"], body = str(os.fstat(stream.fileno()).st_size), stream
        reply, conn = _send(dest, method, body, h, 600 if file else 30)
        with conn:
            if not 200 <= reply.status <= 299:
                raise Remote(dest.hostname, meaning(reply.status, reply.read(1 << 16)))
            content = reply.read(limit + 1)
            if len(content) > limit:
                raise Stop("The platform's answer is too large")
            value = json.loads(content) if content else {}
            if not isinstance(value, dict):
                raise Unreachable(f"{dest.hostname}: unexpected answer")
            return (value, reply.headers) if response_headers else value
    except (OSError, ValueError, http.client.HTTPException):
        raise Unreachable(f"{dest.hostname}: no answer that can be trusted") from None
    finally:
        if stream:
            stream.close()


def meaning(status, body):
    """Meta answers 400 with code 190 when access was revoked or expired. Read as 401; the body itself is never kept."""
    try:
        return 401 if status == 400 and json.loads(body)["error"]["code"] == 190 else status
    except (ValueError, KeyError, TypeError):
        return status


def served(endpoint, sha256, size):
    """True when a public address serves exactly the approved bytes."""
    dest = _checked(endpoint)
    try:
        found = {r[4][0] for r in socket.getaddrinfo(dest.hostname, 443)}
        if not found or not all(ipaddress.ip_address(a).is_global for a in found):
            raise Stop("Media must be served from a public address")
        reply, conn = _send(dest, "GET", None, {"Accept": "*/*"}, 90)
        with conn:
            if reply.status != 200:
                return False
            total, check = 0, hashlib.sha256()
            while chunk := reply.read(1 << 17):
                total += len(chunk)
                if total > size:
                    return False
                check.update(chunk)
            return check.hexdigest() == sha256
    except (OSError, http.client.HTTPException):
        return False


def _checked(endpoint):
    dest = url.urlsplit(endpoint)
    if (dest.scheme != "https" or not dest.hostname or dest.port not in (None, 443) or dest.username is not None
            or dest.password is not None or dest.fragment or "\\" in endpoint):
        raise Stop("Only plain HTTPS addresses are allowed")
    return dest


class _Conn(http.client.HTTPSConnection):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _send(dest, method, body, headers, timeout):
    conn = _Conn(dest.hostname, timeout=timeout, context=ssl.create_default_context())
    try:
        conn.request(method, url.urlunsplit(("", "", dest.path or "/", dest.query, "")), body=body, headers=headers)
        return conn.getresponse(), conn
    except BaseException:
        conn.close()
        raise
