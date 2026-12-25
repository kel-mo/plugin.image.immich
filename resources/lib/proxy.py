# -*- coding: utf-8 -*-
"""Local media proxy: Kodi fetches from 127.0.0.1 and the proxy adds the API key, so the key stays out
of Kodi's logs and texture cache."""
import json
import os
import re
import socket
import ssl
import threading
import time
from collections import OrderedDict
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import xbmcgui

from . import api, backdrop, kodi

PORT = 52283                             # fixed so Kodi's texture cache keeps its addresses
TRIES = 10
PROPERTY = '{}.proxy'.format(kodi.ADDON_ID)   # Home window property holding the port
PHOTO = re.compile(r'/api/assets/([0-9a-f-]+)/thumbnail$')
TIMEOUT = 4                              # per socket wait: a relay under way ends inside Kodi's five-second wait at exit
CHUNK = 64 * 1024
PORTRAITS = 50                           # recent photos a person's fanart is picked from
FANART = re.compile(r'/fanart/(person/)?([0-9a-f-]+)$')     # a preview composed to 16:9, see backdrop.py
FULLSIZE = re.compile(r'[?&]size=fullsize(&|$)')
KEPT = 4                                 # photos kept: Kodi reads each again, on its main thread, as it comes up
KEPT_BYTES = 64 * 1024 * 1024
HOLD = 10                                # seconds to wait for Immich before a slide fails: Kodi's slideshow never retries one
RETRY = 1
AWAY = {429, 502, 503, 504}              # answers while Immich is busy, or down behind a reverse proxy
UNDECODABLE = {'image/avif'}             # originals LibreELEC's Kodi can't show over http
SNIFFED = {'image/jpeg', 'image/png', 'image/tiff', 'image/webp'}   # Kodi decodes these whatever the name says
RANGE = re.compile(r'bytes=(\d*)-(\d*)$')
WHOLE = re.compile(r'bytes 0-(\d+)/(\d+)$')    # a 206 that is the whole file: Kodi asks for bytes=0-
ALLOWED = re.compile(r'/api/(assets/[0-9a-f-]+/(thumbnail|video/playback)|people/[0-9a-f-]+/thumbnail)$')
REQUEST_HEADERS = ('Range', 'If-None-Match', 'If-Modified-Since')
RESPONSE_HEADERS = ('Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges', 'Cache-Control', 'ETag',
                    'Last-Modified')


def address():
    """The running proxy's base address, or None while the service isn't up."""
    port = xbmcgui.Window(10000).getProperty(PROPERTY)
    return 'http://127.0.0.1:{}'.format(port) if port else None


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != 'nt'   # on Windows it lets a second server share the port
    upstream = ('', '')                     # (base_url, api_key)

    def __init__(self, port):
        super().__init__(('127.0.0.1', port), Handler)
        self.hosts = {'127.0.0.1:{}'.format(port), 'localhost:{}'.format(port)}
        self.ssl_ctx = ssl.create_default_context()
        self.open = set()                       # connections under way, cut when Kodi quits
        self.open_lock = threading.Lock()
        self.photos = OrderedDict()             # request path -> (content type, bytes), the newest last
        self.photos_lock = threading.Lock()

    def keep(self, path, ctype, data):
        with self.photos_lock:
            self.photos[path] = (ctype, data)
            self.photos.move_to_end(path)
            while len(self.photos) > KEPT or \
                    len(self.photos) > 1 and sum(len(d) for _, d in self.photos.values()) > KEPT_BYTES:
                self.photos.popitem(last=False)

    def kept(self, path):
        with self.photos_lock:
            return self.photos.get(path)


class Handler(BaseHTTPRequestHandler):
    timeout = 5                              # a wait on Kodi's side this long means it has gone

    def setup(self):
        super().setup()
        with self.server.open_lock:
            self.server.open.add(self.connection)

    def finish(self):
        with self.server.open_lock:
            self.server.open.discard(self.connection)
        super().finish()

    def log_message(self, fmt, *args):
        kodi.log('proxy: ' + fmt % args)

    def do_HEAD(self):
        self.relay()

    def do_GET(self):
        self.relay()

    def relay(self):
        path, ask, query = self.path.partition('?')
        slide = path.endswith('.jpg') and bool(PHOTO.match(path[:-4]))     # a photo to show, see api.photo_url
        if slide:
            path = path[:-4]
        if self.headers.get('Host') not in self.server.hosts:   # DNS rebinding
            return self.send_error(403)
        base_url, api_key = self.server.upstream
        if FANART.match(path) and base_url:
            person, asset_id = FANART.match(path).groups()
            return self.fanart(asset_id, base_url, api_key, bool(person))
        if not ALLOWED.match(path) or not base_url:
            return self.send_error(404)
        kept = slide and self.server.kept(self.path)
        if kept:
            return self.send_bytes(*kept)
        headers = {k: self.headers[k] for k in REQUEST_HEADERS if self.headers.get(k)}
        headers['x-api-key'] = api_key
        until = time.monotonic() + HOLD if slide else 0
        try:
            if slide and FULLSIZE.search(self.path) and self.edited(base_url + path[:-len('/thumbnail')], api_key, until):
                query += '&edited=true'
            req = Request(base_url + path + ask + query, headers=headers, method=self.command)
            resp = self.fetch(req, until)
            ctype = resp.headers.get_content_type()
            if whole(resp) and PHOTO.match(path) and FULLSIZE.search(self.path) and \
                    (ctype in UNDECODABLE or slide and ctype not in SNIFFED):
                kodi.log('proxy: {} is {}, sending its preview'.format(path, ctype))
                resp.close()
                req = Request('{}{}?size=preview&edited=true'.format(base_url, path), headers=headers, method=self.command)
                resp = urlopen(req, timeout=TIMEOUT, context=self.server.ssl_ctx)
        except HTTPError as e:                  # 304 and 416 included
            resp = e
        except (URLError, socket.timeout, OSError) as e:
            kodi.log('proxy: {} failed: {}'.format(path, e))
            return self.send_error(502)
        length = int(resp.headers.get('Content-Length') or 0)
        keep = [] if slide and self.command == 'GET' and whole(resp) and 0 < length <= KEPT_BYTES else None
        with resp:
            self.send_response(resp.status)
            for k in RESPONSE_HEADERS:
                if resp.headers.get(k):
                    self.send_header(k, resp.headers[k])
            self.end_headers()
            if self.command == 'GET':
                try:
                    while True:
                        data = resp.read(CHUNK)
                        if not data or api.aborting():
                            break
                        self.wfile.write(data)
                        if keep is not None:
                            keep.append(data)
                except (IncompleteRead, OSError):
                    return                      # Kodi hangs up when it seeks, or the server drops out
                data = b''.join(keep or [])
                if data and len(data) == length:
                    self.server.keep(self.path, resp.headers.get('Content-Type') or 'image/jpeg', data)

    def edited(self, asset_url, api_key, until):
        """Whether the photo was edited in Immich, which then has a full size copy with the edits."""
        try:
            with self.fetch(Request(asset_url, headers={'x-api-key': api_key}), until) as resp:
                return bool(json.loads(resp.read()).get('isEdited'))
        except (HTTPError, IncompleteRead, ValueError, AttributeError):     # refused, cut short, not JSON, not an object
            return False

    def fetch(self, req, until):
        """Immich's answer, asking again until then while it can't be reached."""
        while True:
            try:
                return urlopen(req, timeout=TIMEOUT, context=self.server.ssl_ctx)
            except (URLError, socket.timeout, OSError) as e:
                if isinstance(e, HTTPError) and e.code not in AWAY or time.monotonic() >= until:
                    raise
                time.sleep(RETRY)
                if api.aborting():
                    raise

    def send_bytes(self, ctype, data):
        """data, or the range of it asked for."""
        start, end = 0, len(data) - 1
        asked = RANGE.match(self.headers.get('Range') or '')
        if asked and asked.group(1):
            start, end = int(asked.group(1)), min(int(asked.group(2) or end), end)
        elif asked and asked.group(2):                  # the last n bytes
            start = max(len(data) - int(asked.group(2)), 0)
        if start > end:
            self.send_response(416)
            self.send_header('Content-Range', 'bytes */{}'.format(len(data)))
            return self.end_headers()
        self.send_response(206 if asked else 200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(end - start + 1))
        self.send_header('Accept-Ranges', 'bytes')
        if asked:
            self.send_header('Content-Range', 'bytes {}-{}/{}'.format(start, end, len(data)))
        self.end_headers()
        if self.command == 'GET':
            try:
                self.wfile.write(data[start:end + 1])
            except OSError:
                pass

    def fanart(self, asset_id, base_url, api_key, person=False):
        """The asset's preview, or a photo of a person, composed to fit the screen."""
        try:
            if person:
                asset_id = self.portrait(asset_id, base_url, api_key)
            req = Request('{}/api/assets/{}/thumbnail?size=preview&edited=true'.format(base_url, asset_id),
                          headers={'x-api-key': api_key})
            with urlopen(req, timeout=TIMEOUT, context=self.server.ssl_ctx) as resp:
                data = resp.read()
        except (HTTPError, URLError, socket.timeout, OSError, ValueError, LookupError) as e:
            kodi.log('proxy: fanart {} failed: {}'.format(asset_id, e))
            return self.send_error(502)
        try:
            data = backdrop.compose(data)
        except (OSError, ValueError) as e:              # PIL raises OSError for unreadable images
            kodi.log('proxy: fanart {} not composed: {}'.format(asset_id, e))
        self.send_response(200)
        self.send_header('Content-Type', 'image/jpeg' if data[:2] == b'\xff\xd8' else 'image/png' if data[:4] == b'\x89PNG' else 'image/webp')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'private, max-age=86400')
        self.end_headers()
        if self.command == 'GET':
            try:
                self.wfile.write(data)
            except OSError:
                pass

    def portrait(self, person_id, base_url, api_key):
        """Of their recent photos, the newest with the fewest people, so a group shot doesn't stand in for all.
        Looked up only when Kodi shows the person's fanart: a lookup each in the listing is too slow."""
        body = {'personIds': [person_id], 'type': 'IMAGE', 'visibility': 'timeline', 'size': PORTRAITS,
                'withPeople': True}
        req = Request(base_url + '/api/search/metadata', data=json.dumps(body).encode(), method='POST',
                      headers={'x-api-key': api_key, 'Content-Type': 'application/json'})
        with urlopen(req, timeout=TIMEOUT, context=self.server.ssl_ctx) as resp:
            found = json.loads(resp.read())['assets']['items']
        return min(found, key=lambda a: len(a.get('people') or []))['id']


def whole(resp):
    """Whether Immich's answer carries the whole photo."""
    if resp.status == 200:
        return True
    found = resp.status == 206 and WHOLE.match(resp.headers.get('Content-Range') or '')
    return bool(found) and int(found.group(1)) + 1 == int(found.group(2))


def start():
    for port in range(PORT, PORT + TRIES):
        try:
            server = Server(port)
            break
        except OSError:
            continue
    else:
        kodi.log('proxy: no free port from {}'.format(PORT))
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    xbmcgui.Window(10000).setProperty(PROPERTY, str(port))
    kodi.log('proxy on port {}'.format(port))
    return server


def stop(server):
    """Right away: relays under way are cut, so no thread of ours outlives Kodi's wait."""
    xbmcgui.Window(10000).clearProperty(PROPERTY)
    server.shutdown()
    server.server_close()
    with server.open_lock:
        for conn in list(server.open):
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def forget_keyed_textures():
    """Drop cached images from before the proxy; their addresses carry the API key."""
    found = kodi.jsonrpc('Textures.GetTextures', properties=['url'],
                         filter={'and': [{'field': 'url', 'operator': 'contains', 'value': '/api/'},
                                         {'field': 'url', 'operator': 'contains', 'value': '|x-api-key='}]})
    textures = (found or {}).get('textures') or []
    for t in textures:
        kodi.jsonrpc('Textures.RemoveTexture', textureid=t['textureid'])
    if textures:
        kodi.log('proxy: forgot {} cached images with the API key'.format(len(textures)))
