#!/usr/bin/env python3
"""Tiny fake Immich server for offline tests: python3 tests/mock_immich.py [port]

API key "test-key", or the email and password below. Images are generated PNGs, videos a test clip.
"""
import hashlib
import json
import os
import random
import re
import struct
import subprocess
import sys
import zlib
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

KEY = 'test-key'
EMAIL, PASSWORD = 'kodi@example.com', 'test password '
SIGN_INS = {'passwordLogin': {'enabled': True}, 'oauth': {'enabled': True, 'buttonText': 'Login with Example'}}
SESSIONS = set()
MADE = {}                                # the keys made with a session: secret -> what was asked for
RATIOS = [1.5, 0.75, 1.333, 1.0, 2.4, 0.5625]
VIDEO = os.path.join('/tmp', 'mock-immich-clip.mp4')


def make_assets():
    assets, start = [], datetime(2026, 9, 20, 18, 0)
    for n in range(160):
        taken = start - timedelta(days=n * 7, hours=n % 5)
        aid = hashlib.md5(str(n).encode()).hexdigest()
        aid = '{}-{}-{}-{}-{}'.format(aid[:8], aid[8:12], aid[12:16], aid[16:20], aid[20:32])
        assets.append({'id': aid, 'n': n, 'video': n % 9 == 4, 'edited': n % 9 == 2, 'ratio': RATIOS[n % len(RATIOS)],
                       'taken': taken, 'city': ['Perth', 'Kyoto', 'Hobart', None][n % 4],
                       'country': ['Australia', 'Japan', 'Australia', None][n % 4]})
    return assets


ASSETS = make_assets()
TRASHED = dict(ASSETS[0], id='dead0000-0000-4000-8000-000000000000')
ARCHIVED = [dict(ASSETS[1], id='a4c41fed-0000-4000-8000-000000000000')]
PARTNERS = [dict(a, id='fa47e400-0000-4000-8000-{:012d}'.format(a['n']), owner='u2', taken=a['taken'] - timedelta(days=1095))
            for a in ASSETS[:39]]                           # one of the same months as yours, and older ones
VERSION = {'major': 4, 'minor': 0, 'patch': 1}
UNSORTED = '/data/upload/11111111-2222-4333-8444-555555555555/ab/cd'
TAGS = [{'id': '7a600000-0000-4000-8000-000000000001', 'name': 'Trips', 'value': 'Trips', 'members': ASSETS[10:30]},
        {'id': '7a600000-0000-4000-8000-000000000002', 'name': 'Japan', 'value': 'Trips/Japan', 'members': ASSETS[10:16],
         'parentId': '7a600000-0000-4000-8000-000000000001'},
        {'id': '7a600000-0000-4000-8000-000000000003', 'name': 'birds', 'value': 'birds', 'members': ASSETS[50:52]}]


def folder_of(a):
    """As a storage template sorts them, by year and month, but for a few it hasn't moved."""
    return UNSORTED if a['n'] % 50 == 49 else '/data/library/admin/{:%Y/%m}'.format(a['taken'])
BY_ID = {a['id']: a for a in ASSETS + PARTNERS}
ALBUMS = [{'id': 'album-1', 'albumName': 'Holidays', 'members': ASSETS[0:40]},
          {'id': 'album-2', 'albumName': 'Garden', 'members': ASSETS[40:52]},
          {'id': 'album-3', 'albumName': 'Empty', 'members': []}]
PEOPLE = [{'id': 'feed0000-0000-4000-8000-00000000000{}'.format(i), 'name': name, 'isHidden': False, 'isFavorite': False,
           'members': [a for a in ASSETS if a['n'] % 5 == i]}
          for i, name in enumerate(['Alex', '', 'Sam', '', ''])]
FAVOURITES = [a for a in ASSETS if a['n'] % 5 == 0]


def filtered(body):
    """As Immich's search filter does: trashed photos come along unless left out."""
    if set(body) - {'filter', 'cursor', 'orderBy', 'size', 'withExif', 'withPeople', 'query'}:
        raise ValueError('deprecated search fields')
    want = {k: next(iter(v.values())) for k, v in body['filter'].items()}
    items = PARTNERS + ARCHIVED if want.get('visibility') == 'archive' else ASSETS if 'trashedAt' in want else [TRASHED] + ASSETS
    if 'tagIds' in want:
        items = next((t['members'] for t in TAGS if t['id'] == want['tagIds'][0]), [])
    if 'originalPath' in want:
        items = [a for a in items if (folder_of(a) + '/').lower().startswith(want['originalPath'].lower())]
    if 'albumIds' in want:
        items = next((al['members'] for al in ALBUMS if al['id'] == want['albumIds'][0]), [])
    if 'personIds' in want:
        items = next((p['members'] for p in PEOPLE if p['id'] == want['personIds'][0]), [])
    if 'city' in want:
        items = [a for a in items if a['city'] == want['city']]
    if 'type' in want:
        items = [a for a in items if a['video'] == (want['type'] == 'VIDEO')]
    if 'isFavorite' in want:
        items = PARTNERS + [a for a in items if a in FAVOURITES]
    return list(reversed(items)) if (body.get('orderBy') or {}).get('direction') == 'asc' else items


def paged(items, body):
    way = (body.get('orderBy') or {}).get('direction') or 'desc'
    start, made_for = (body.get('cursor') or '0 ' + way).split()
    if made_for != way:
        raise ValueError('Cursor is for ordering by fileCreatedAt {}, not {}'.format(made_for, way))
    start, size = int(start), int(body.get('size') or 250)
    chunk = items[start:start + size]
    nxt = '{} {}'.format(start + size, way) if start + size < len(items) else None
    dtos = [asset_dto(a) for a in chunk]
    if body.get('withPeople'):
        for dto, a in zip(dtos, chunk):
            dto['people'] = [{'id': p['id'], 'name': p['name']} for p in PEOPLE if a in p['members']]
    return {'assets': {'items': dtos, 'nextCursor': nxt, 'count': len(chunk)}}


def bucket_key(a):
    return a['taken'].strftime('%Y-%m-01')


def columnar(items):
    return {'id': [a['id'] for a in items], 'isImage': [not a['video'] for a in items],
            'ratio': [a['ratio'] for a in items],
            'fileCreatedAt': [(a['taken'] - timedelta(hours=8)).strftime('%Y-%m-%dT%H:%M:%S.000Z') for a in items],
            'localOffsetHours': [8 for _ in items],
            'duration': [5000 if a['video'] else None for a in items],
            'livePhotoVideoId': [None for _ in items], 'isFavorite': [a['n'] % 5 == 0 for a in items],
            'city': [a['city'] for a in items], 'country': [a['country'] for a in items]}


def asset_dto(a):
    w = 1440 if a['ratio'] >= 1 else int(1440 * a['ratio'])
    return {'id': a['id'], 'type': 'VIDEO' if a['video'] else 'IMAGE', 'isEdited': a['edited'],
            'localDateTime': a['taken'].strftime('%Y-%m-%dT%H:%M:%S.000Z'), 'duration': 5000 if a['video'] else None,
            'width': w, 'height': int(w / a['ratio']), 'isFavorite': a['n'] % 5 == 0,
            'exifInfo': {'city': a['city'], 'country': a['country'],
                         'state': {'Perth': 'Western Australia', 'Hobart': 'Tasmania'}.get(a['city'])},
            'originalPath': '{}/IMG_{:04d}.jpg'.format(folder_of(a), a['n']), 'thumbhash': None,
            'ownerId': a.get('owner', 'u1')}


def box(kind, *parts):
    body = b''.join(parts)
    return struct.pack('>I4s', 8 + len(body), kind) + body


def clip_mp4(handlers=(b'vide',), fragmented=False):
    """A tiny MP4 with the boxes the proxy retimes: 1.8 s, 1000 to the second for the movie, 15360 per track."""
    traks = [box(b'trak',
                 box(b'tkhd', bytes(4) + struct.pack('>IIIII', 0, 0, n + 1, 0, 1800) + bytes(60)),
                 box(b'edts', box(b'elst', bytes(4) + struct.pack('>IIiI', 1, 1800, 0, 0x10000))),
                 box(b'mdia', box(b'mdhd', bytes(4) + struct.pack('>IIII', 0, 0, 15360, 27648) + bytes(4)),
                     box(b'hdlr', bytes(8) + kind + bytes(13))))
             for n, kind in enumerate(handlers)]
    moov = box(b'moov', box(b'mvhd', bytes(4) + struct.pack('>IIII', 0, 0, 1000, 1800) + bytes(80)), *traks,
               *([box(b'mvex', box(b'trex', bytes(24)))] if fragmented else []))
    return box(b'ftyp', b'isom' + bytes(4)) + moov + box(b'mdat', bytes(64))


def png(a, long_side, edited=False):
    w, h = (long_side, int(long_side / a['ratio'])) if a['ratio'] >= 1 else (int(long_side * a['ratio']), long_side)
    if edited:                                                          # cropped to its left half
        w //= 2
    seed = hashlib.md5(a['id'].encode()).digest()
    c1, c2 = seed[:3], seed[3:6]
    rows = []
    for y in range(h):
        t = y / max(h - 1, 1)
        base = bytes(int(c1[i] * (1 - t) + c2[i] * t) for i in range(3))
        if (y * 10 // h) % 3 == 1:
            stripe = bytes(255 - v for v in base)
            block = max(w // 16, 1)
            row = ((base * block + stripe * block) * (w // (2 * block) + 1))[:w * 3]
        else:
            row = base * w
        rows.append(b'\0' + row)

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b''.join(rows), 6)) + chunk(b'IEND', b''))


PARTNER = {'id': 'u2', 'name': 'Partner', 'email': 'partner@example.com', 'inTimeline': False}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write('mock: ' + fmt % args + '\n')

    def send(self, code, body, ctype='application/json'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        asked = code == 200 and isinstance(body, bytes) and re.match(r'bytes=(\d+)-(\d*)$', self.headers.get('Range') or '')
        whole = len(data)
        if asked:                                       # as Immich sends files; Kodi asks for bytes=0-
            start, end = int(asked.group(1)), min(int(asked.group(2) or whole - 1), whole - 1)
            code, data = 206, data[start:end + 1]
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        if asked:
            self.send_header('Content-Range', 'bytes {}-{}/{}'.format(start, end, whole))
        self.end_headers()
        self.wfile.write(data)

    def authed(self):
        key = self.headers.get('x-api-key')
        return key == KEY or key in MADE or self.in_session()

    def in_session(self):
        return (self.headers.get('Authorization') or '').replace('Bearer ', '') in SESSIONS

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path
        if p == '/api/server/version':
            return self.send(200, VERSION)
        if p == '/api/public/config':
            return self.send(200, SIGN_INS)
        if not self.authed():
            return self.send(401, {'message': 'Authentication required'})
        items = ARCHIVED if q.get('visibility') == 'archive' else ASSETS
        if q.get('albumId'):
            items = next((al['members'] for al in ALBUMS if al['id'] == q['albumId']), [])
        if q.get('isFavorite') == 'true':
            items = [a for a in items if a['n'] % 5 == 0]
        if q.get('userId') == PARTNER['id']:
            items = PARTNERS
        elif q.get('userId'):
            return self.send(400, {'message': 'Not found or no timeline.read access'})
        if p == '/api/users/me':
            return self.send(200, {'id': 'u1', 'name': 'Kodi Tester', 'email': 'kodi@example.com'})
        if p == '/api/partners':
            return self.send(200, [PARTNER] if q.get('direction') == 'shared-with' else [])
        if p == '/api/api-keys/me':
            made = MADE.get(self.headers.get('x-api-key'))
            return self.send(200, dict(made, id='k2') if made else {'id': 'k1', 'name': 'test', 'permissions': ['all']})
        if p == '/api/timeline/buckets':
            counts = {}
            for a in items:
                counts[bucket_key(a)] = counts.get(bucket_key(a), 0) + 1
            return self.send(200, [{'timeBucket': k, 'count': v} for k, v in sorted(counts.items(), reverse=True)])
        if p == '/api/timeline/bucket':
            found = [a for a in items if bucket_key(a) == q.get('timeBucket')]
            return self.send(200, columnar(found[::-1] if q.get('order') == 'asc' else found))
        if p == '/api/albums':
            return self.send(200, [{'id': al['id'], 'albumName': al['albumName'], 'assetCount': len(al['members']),
                                    'albumThumbnailAssetId': al['members'][0]['id'] if al['members'] else None,
                                    'shared': False, 'description': '',
                                    'startDate': al['members'][-1]['taken'].isoformat() if al['members'] else None,
                                    'endDate': al['members'][0]['taken'].isoformat() if al['members'] else None}
                                   for al in ALBUMS])
        if p == '/api/people':
            return self.send(200, {'people': [{k: v for k, v in pe.items() if k != 'members'} for pe in PEOPLE],
                                   'total': len(PEOPLE), 'hidden': 0, 'hasNextPage': False})
        if p == '/api/tags':
            return self.send(200, [{k: v for k, v in t.items() if k != 'members'} for t in TAGS])
        if p == '/api/view/folder/unique-paths':
            return self.send(200, sorted({folder_of(a) for a in ASSETS}))
        if p == '/api/view/folder':
            return self.send(200, [asset_dto(a) for a in ASSETS[::-1] if folder_of(a) == q['path']])
        if p == '/api/search/cities':
            seen = {}
            for a in ASSETS:
                if a['city'] and a['city'] not in seen:
                    seen[a['city']] = asset_dto(a)
            return self.send(200, list(seen.values()))
        if p == '/api/memories':
            return self.send(200, [{'id': 'm{}'.format(y), 'type': 'on_this_day', 'data': {'year': y},
                                    'memoryAt': '{}-09-26T00:00:00.000Z'.format(y),
                                    'assets': [asset_dto(a) for a in ASSETS[k:k + 3]]}
                                   for k, y in ((3, 2025), (60, 2024))])
        parts = p.split('/')
        if len(parts) == 5 and parts[2] == 'people' and parts[4] == 'thumbnail':
            pe = next((x for x in PEOPLE if x['id'] == parts[3]), None)
            if pe:
                return self.send(200, png(pe['members'][0], 250), 'image/png')
        if len(parts) == 4 and parts[2] == 'assets' and parts[3] in BY_ID:
            a = BY_ID[parts[3]]
            dto = asset_dto(a)
            dto['originalMimeType'] = {3: 'image/avif', 5: 'image/gif'}.get(a['n'] % 7, 'image/jpeg')
            dto['originalFileName'] = 'IMG_{:04d}.jpg'.format(a['n'])
            dto['exifInfo'].update(make='Google', model='Pixel 9 Pro XL', fNumber=1.7, iso=100, exposureTime='1/120',
                                   lensModel='Pixel 9 Pro XL back camera 6.9mm f/1.68', focalLength=6.9)
            dto['people'] = [{'name': p['name']} for p in PEOPLE if a in p['members'] and p['name']]
            return self.send(200, dto)
        if len(parts) >= 5 and parts[2] == 'assets' and parts[3] in BY_ID:
            a = BY_ID[parts[3]]
            if parts[4] == 'thumbnail':
                if q.get('size') == 'fullsize' and a['n'] % 7 == 3:     # fullsize is the original, AVIF here
                    return self.send(200, b'\0\0\0\x1cftypavif', 'image/avif')
                if q.get('size') == 'fullsize' and a['n'] % 7 == 5:     # and a GIF here
                    return self.send(200, b'GIF89a\x01\0\x01\0\0\0\0;', 'image/gif')
                return self.send(200, png(a, 250 if q.get('size') == 'thumbnail' else 1440,
                                          a['edited'] and q.get('edited') == 'true'), 'image/png')
            if parts[4] == 'original':                  # as a moving photo's clip
                return self.send(200, clip_mp4(), 'video/mp4')
            if parts[4] == 'video':
                if not os.path.exists(VIDEO):
                    subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                                    'testsrc=duration=5:size=1280x720:rate=30', '-pix_fmt', 'yuv420p', VIDEO])
                with open(VIDEO, 'rb') as f:
                    return self.send(200, f.read(), 'video/mp4')
        return self.send(404, {'message': 'Not found'})

    def do_POST(self):
        u = urlparse(self.path)
        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
        if u.path == '/api/auth/login':
            if '@' not in body.get('email', ''):
                return self.send(400, {'message': ['[email] Invalid input']})
            if (body.get('email'), body.get('password')) != (EMAIL, PASSWORD):
                return self.send(401, {'message': 'Incorrect email or password'})
            SESSIONS.add('session-{}'.format(len(MADE)))
            return self.send(201, {'accessToken': 'session-{}'.format(len(MADE)), 'name': 'Kodi Tester'})
        if not self.authed():
            return self.send(401, {'message': 'Authentication required'})
        if u.path in ('/api/api-keys', '/api/auth/logout') and not self.in_session():
            return self.send(403, {'message': 'Missing required permission'})
        if u.path == '/api/api-keys':
            MADE['made-{}'.format(len(MADE))] = body
            return self.send(201, dict(body, id='k2', secret='made-{}'.format(len(MADE) - 1)))
        if u.path == '/api/auth/logout':
            SESSIONS.clear()
            return self.send(200, {'successful': True})
        if u.path == '/api/search/random':
            items = filtered(body)
            return self.send(200, [asset_dto(a) for a in random.sample(items, min(int(body.get('size') or 250),
                                                                                 len(items)))])
        if u.path == '/api/search/metadata':
            try:
                return self.send(200, paged(filtered(body), body))
            except ValueError as e:
                return self.send(400, {'message': str(e)})
        if u.path == '/api/search/smart':
            return self.send(200, paged([a for a in filtered(body) if not a['video']], body))
        return self.send(404, {'message': 'Not found'})


if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 2283
    print('mock Immich on http://127.0.0.1:{}'.format(port))
    ThreadingHTTPServer(('', port), Handler).serve_forever()
