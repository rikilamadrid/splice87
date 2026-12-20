#!/usr/bin/env python3
"""Source for the studio's local-v1 review library. Use an existing viewer first.

No installed state, pre-registered cases, service management, browser launch or polling.
The optional foreground command is only for a host without a viewer.
"""
import argparse
import html
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

ADDRESS = ('127.0.0.1', 8787)
HOST = '%s:%d' % ADDRESS
ORIGIN = 'http://' + HOST
NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,80}')
CSP = ("default-src 'none'; script-src 'none'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; font-src 'self' data:; media-src 'self' data:; "
       "base-uri 'none'; object-src 'none'; form-action 'none'; frame-ancestors 'none'")


def read_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > 4 * 1024 * 1024:
            raise ValueError('Require a small, regular review file')
        data = f.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            raise ValueError('Review file is too large')
        return data.decode('utf-8-sig')


def read_page(path):
    if path.suffix.lower() not in ('.html', '.htm'):
        raise ValueError('Select an HTML review page')
    source = read_file(path)
    if not re.search(r'<(?:!doctype\s+html|html|head|body|main|article|section|h1)\b', source, re.I):
        raise ValueError('This file needs rendered HTML content')
    return source


class Library:
    def __init__(self, path, create=False):
        root = path.expanduser().absolute()
        if Path(__file__).resolve().parents[1] in (root.resolve(), *root.resolve().parents):
            raise ValueError('Keep viewer state outside the checkout')
        if create:
            root.mkdir(mode=0o700, exist_ok=True)
        for directory in (root, root / 'refs'):
            if create and directory != root:
                directory.mkdir(mode=0o700, exist_ok=True)
            meta = directory.lstat()
            if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
                raise ValueError('Require an owner-only private directory')
        self.refs = root / 'refs'
        route = root / 'route'
        if create and not route.exists():
            with route.open('x', encoding='ascii') as f:
                f.write(secrets.token_urlsafe(18))
        self.route = '/' + read_file(route).strip() + '/'
        if not re.fullmatch(r'/[A-Za-z0-9_-]{20,36}/', self.route):
            raise ValueError('Missing or incorrect private review path')

    def reference(self, name):
        if not NAME.fullmatch(name):
            raise ValueError('Invalid review slug')
        return self.refs / (name + '.json')

    def read_ref(self, name):
        record = json.loads(read_file(self.reference(name)))
        path = Path(record['path'])
        if not path.is_absolute() or not isinstance(record['title'], str):
            raise ValueError('Expected an absolute local path and title')
        return record['title'], path

    def add(self, name, path, title):
        record = self.reference(name)
        path = path.expanduser().absolute()
        if path.is_symlink() or path.name.startswith('.'):
            raise ValueError('Select the actual HTML review')
        path = path.resolve(strict=True)
        read_page(path)
        if record.exists():
            if self.read_ref(name)[1] != path:
                raise ValueError('That link already identifies another file. Choose a versioned slug.')
            return
        with record.open('x', encoding='utf-8') as f:
            json.dump({'title': title or name, 'path': str(path)}, f, ensure_ascii=False)

    def page(self, name):
        if name:
            return read_page(self.read_ref(name)[1])
        rows = []
        for record in sorted(self.refs.glob('*.json')):
            try:
                title, _ = self.read_ref(record.stem)
                rows.append(f'<li><a href="{record.stem}">{html.escape(title)}</a></li>')
            except (OSError, ValueError, TypeError, KeyError):
                continue
        return ('<!doctype html><html lang="en"><meta charset="utf-8"><title>SPLICE87</title>'
                '<main><h1>Private reviews</h1><ul>' + ''.join(rows) + '</ul></main></html>')


class Review(BaseHTTPRequestHandler):
    server_version = 'SPLICE87'
    sys_version = ''

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.respond(405 if code == 501 else code, b'')

    def respond(self, code, data):
        self.send_response(code)
        self.send_header('X-SPLICE87-Review', 'local-v1')
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', CSP)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('X-DNS-Prefetch-Control', 'off')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Connection', 'close')
        self.end_headers()
        if self.command == 'GET':
            self.wfile.write(data)

    def do_GET(self):
        if (self.client_address[0] != ADDRESS[0] or self.headers.get_all('Host') != [HOST]
                or (self.headers.get_all('Origin') or [ORIGIN]) != [ORIGIN]):
            return self.respond(403, b'')
        route = self.server.library.route
        if not self.path.startswith(route):
            return self.respond(404, b'')
        name = self.path[len(route):]
        if name and not NAME.fullmatch(name):
            return self.respond(404, b'')
        try:
            body = self.server.library.page(name).encode()
        except (OSError, ValueError, KeyError, TypeError):
            return self.respond(404, b'')
        self.respond(200, body)

    do_HEAD = do_GET


class LocalServer(ThreadingHTTPServer):
    def get_request(self):
        sock, client = super().get_request()
        sock.settimeout(4)
        return sock, client

    def handle_error(self, request, client_address):
        pass


def probe(path):
    client = http.client.HTTPConnection(*ADDRESS, timeout=2)
    try:
        client.request('HEAD', path)
        response = client.getresponse()
        if response.getheader('X-SPLICE87-Review') != 'local-v1':
            raise SystemExit('Port is occupied by a different service. Left it untouched.')
        return response.status
    finally:
        client.close()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True, help='Private local-v1 directory')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('serve', help='Run one foreground viewer on a host without one')
    p = sub.add_parser('add', help='Register one self-contained HTML page on the existing viewer')
    p.add_argument('name')
    p.add_argument('path', type=Path)
    p.add_argument('--title')
    args = parser.parse_args()
    if args.command == 'serve':
        # Bind before writing state. An existing listener wins.
        with LocalServer(ADDRESS, Review) as server:
            server.library = Library(args.state, create=True)
            print(ORIGIN + server.library.route, flush=True)
            while True:
                server.handle_request()
    library = Library(args.state)
    record = library.reference(args.name)
    target = library.route + args.name
    if probe(library.route) != 200:
        raise SystemExit('Viewer and state directory do not match')
    if not record.exists() and probe(target) != 404:
        raise SystemExit('This link is already in use')
    library.add(args.name, args.path, args.title)
    if probe(target) != 200:
        raise SystemExit('The selected review could not be served')
    print(ORIGIN + target)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, http.client.HTTPException) as exc:
        sys.exit(str(exc))
