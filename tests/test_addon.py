"""Offline regression tests against the fake server; never the real one or the real Kodi settings."""
import io
import os
import re
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from datetime import date
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qsl
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRATCH = tempfile.mkdtemp(prefix='immich-tests-')
tempfile.tempdir = SCRATCH                      # the stub profile goes in here
sys.dont_write_bytecode = True
sys.path[:0] = [os.path.join(ROOT, 'tests', 'stubs'), os.path.join(ROOT, 'tests'), ROOT]

import mock_immich


def serve(handler):
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f'http://127.0.0.1:{server.server_address[1]}'


class Quiet(mock_immich.Handler):
    def log_message(self, fmt, *args):
        pass

    def do_HEAD(self):
        """Headers only, as Immich answers the HEAD Kodi sends before an image."""
        self.send_response(200)
        self.send_header('Content-Type', 'image/png')
        self.send_header('Content-Length', '0')
        self.end_headers()


class Broken(BaseHTTPRequestHandler):
    """/api/401 and /api/403 refuse, /api/stall stops mid-body, anything else is cut off mid-chunk."""
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        path = self.path.split('?')[0]
        if path in ('/api/401', '/api/403'):
            body = b'{"message": "Missing required permission: album.read"}'
            self.send_response(int(path[-3:]))
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        if path == '/api/stall':
            self.send_header('Content-Length', '100')
            self.end_headers()
            self.wfile.write(b'{"a"')
            self.wfile.flush()
            time.sleep(1.5)
            return
        self.send_header('Content-Type', 'image/png')
        self.send_header('Transfer-Encoding', 'chunked')
        self.end_headers()
        self.wfile.write(b'10000\r\n' + b'x' * 5000)
        self.wfile.flush()
        self.connection.shutdown(socket.SHUT_RDWR)


MOCK_SERVER, MOCK = serve(Quiet)
BROKEN_SERVER, BROKEN = serve(Broken)
HOME = os.environ.get('HOME')
os.environ['HOME'] = SCRATCH                    # hides the real Kodi profile from the stub
os.environ['IMMICH_URL'] = MOCK
os.environ['IMMICH_KEY'] = mock_immich.KEY

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin

from resources.lib import api, backdrop, items, kodi, plugin, proxy, service, signin, tiles, viewer

try:
    import PIL                                          # in Kodi's flatpak Python, not always on the host
except ImportError:
    PIL = None

THUMBHASH = '1QcSHQRnh493V4dIh4eXh1h4kJUI'
SCHEMES = {'immich': 'http://immich', 'immich:2283': 'http://immich:2283', 'photos.local': 'http://photos.local',
           'nas.lan:2283': 'http://nas.lan:2283', '192.168.1.5:2283': 'http://192.168.1.5:2283',
           '127.0.0.1': 'http://127.0.0.1', '169.254.1.1': 'http://169.254.1.1',
           '[fe80::1]:2283': 'http://[fe80::1]:2283', 'fe80::1': 'http://fe80::1',
           '8.8.8.8': 'https://8.8.8.8', '8.8.8.8:2283': 'https://8.8.8.8:2283',
           '[2606:4700::1111]:2283': 'https://[2606:4700::1111]:2283',
           'photos.example.com': 'https://photos.example.com',
           'photos.example.com:2283': 'https://photos.example.com:2283',
           'http://8.8.8.8:2283/': 'http://8.8.8.8:2283', 'https://nas.lan/api': 'https://nas.lan'}


def tearDownModule():
    for server in (MOCK_SERVER, BROKEN_SERVER):
        server.shutdown()
        server.server_close()
    if HOME is not None:
        os.environ['HOME'] = HOME
    shutil.rmtree(SCRATCH, ignore_errors=True)


def png_alpha(path):
    """Rows of alpha values from an 8-bit RGBA PNG, without PIL."""
    import struct
    import zlib
    data = open(path, 'rb').read()
    pos, chunks, w = 8, b'', 0
    while pos < len(data):
        size, kind = struct.unpack('>I4s', data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + size]
        if kind == b'IHDR':
            w, _, depth, colour = struct.unpack('>IIBB', body[:10])
            assert (depth, colour) == (8, 6), 'expects 8-bit RGBA'
        elif kind == b'IDAT':
            chunks += body
        pos += 12 + size
    raw, stride, rows, prev = zlib.decompress(chunks), w * 4, [], bytearray(w * 4)
    for i in range(0, len(raw), stride + 1):
        kind, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        for x in range(stride):
            a = line[x - 4] if x >= 4 else 0
            b, c = prev[x], prev[x - 4] if x >= 4 else 0
            if kind == 1:
                line[x] = (line[x] + a) & 255
            elif kind == 2:
                line[x] = (line[x] + b) & 255
            elif kind == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif kind == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(line[3::4])
        prev = line
    return rows


def make_viewer(assets, **kwargs):
    return viewer.Viewer('script-immich-viewer.xml', ROOT, 'default', '1080i',
                         client=api.ImmichClient(), assets=assets, start=0, autoplay=True, **kwargs)


class Music(xbmc.Player):
    def isPlaying(self):
        return True


class Video(Music):
    def isPlayingVideo(self):
        return True


class Clip(Video):
    def __init__(self, position, length):
        self.position, self.length = position, length

    def getTime(self):
        return self.position

    def getTotalTime(self):
        return self.length


class CutOff:
    closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def read(self):
        raise IncompleteRead(b'')

    def close(self):
        self.closed = True


class NoProxy(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(api, 'proxy_address', return_value='http://127.0.0.1:1')
        patch.start()
        self.addCleanup(patch.stop)


class Harness(unittest.TestCase):
    def test_fake_server_only(self):
        self.assertTrue(xbmcaddon._S.startswith(SCRATCH))
        self.assertEqual((kodi.setting('server_url'), kodi.setting('api_key')), (MOCK, mock_immich.KEY))
        self.assertEqual(api.ImmichClient().server_version(), (4, 0, 1))


class ReadErrors(unittest.TestCase):
    def test_truncated_body(self):
        with self.assertRaises(api.ApiError):
            api.ImmichClient(BROKEN, 'k').get('/assets')

    def test_stalled_body(self):
        with self.assertRaises(api.ApiError):
            api.ImmichClient(BROKEN, 'k', timeout=0.5).get('/stall')

    def test_response_closed(self):
        resp = CutOff()
        with mock.patch.object(api, 'urlopen', return_value=resp), self.assertRaises(api.ApiError):
            api.ImmichClient(BROKEN, 'k').get('/assets')
        self.assertTrue(resp.closed)

    def test_callers_degrade(self):
        probe = plugin.Probe()
        self.assertIs(probe(api.ImmichClient(BROKEN, 'k').albums, True, False), False)
        self.assertTrue(probe.offline)
        window = make_viewer([])
        window.raws, window.quick = {}, api.ImmichClient(BROKEN, 'k')
        self.assertIsNone(window.raw({'id': 'c4ca4238-a0b9-2382-0dcc-509a6f75849b'}))


class Refusals(unittest.TestCase):
    def test_403_is_a_permission(self):
        for path, text in (('/401', kodi.L(30615)), ('/403', kodi.L(30627))):
            with self.subTest(path=path):
                with self.assertRaises(api.AuthError) as e:
                    api.ImmichClient(BROKEN, 'k').get(path)
                self.assertEqual(str(e.exception), text)


class ServerVersion(unittest.TestCase):
    def test_old_server_refused(self):
        with mock.patch.object(api.ImmichClient, 'server_version', lambda self: (3, 4, 3)), \
                self.assertRaisesRegex(api.ApiError, r'3\.4\.3 .* 4\.0\.1'):
            signin.verify(MOCK, mock_immich.KEY)

    def test_checked_again_once_the_minimum_moves(self):
        signin.store(MOCK, mock_immich.KEY, 'Kodi Tester')
        with mock.patch.object(signin, 'verify') as verify:
            self.assertFalse(signin.check())
            verify.assert_not_called()
            verify.return_value = (MOCK, mock_immich.KEY, 'Kodi Tester')
            with mock.patch.object(signin, 'MIN_SERVER', (4, 1, 0)):
                self.assertTrue(signin.check())
                self.assertFalse(signin.check())

    def test_every_way_in_refuses_an_old_server(self):
        signin.store(MOCK, mock_immich.KEY, 'Kodi Tester')
        self.addCleanup(signin.store, MOCK, mock_immich.KEY, 'Kodi Tester')
        kodi.set_setting('key_check', 'from an older version')
        asked, get = [], api.ImmichClient.request
        def request(client, method, path, **kw):
            asked.append(path)
            return get(client, method, path, **kw)
        ways = [lambda a=a: plugin.run(['', '1', '?action={}&source=random&id=x'.format(a)])
                for a in ('root', 'timeline', 'today', 'favourites', 'archive', 'search', 'play', 'video', 'screensaver_albums')]
        with mock.patch.dict(mock_immich.VERSION, major=3), mock.patch.object(api.ImmichClient, 'request', request), \
                mock.patch.object(kodi, 'error') as error, mock.patch.object(viewer, 'play') as play:
            for way in ways:
                way()
            self.assertEqual((asked, error.call_count), (['/server/version'] * len(ways), len(ways)))
            self.assertIn('3.0.1', error.call_args[0][0])
            from resources.lib import screensaver
            screensaver.run()
            self.assertEqual(asked[len(ways):], ['/server/version'])
            play.assert_not_called()
        self.assertFalse(signin.checked(MOCK, mock_immich.KEY))             # so the service draws no tiles


class CleanUrl(unittest.TestCase):
    def test_default_scheme(self):
        for typed, want in SCHEMES.items():
            with self.subTest(typed=typed):
                self.assertEqual(api.clean_url(typed), want)


class Proxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = proxy.start()
        cls.monitor = service.Monitor(cls.server)
        cls.base = proxy.address()
        cls.asset = api.ImmichClient().search_page(size=1)[0][0]['id']

    @classmethod
    def tearDownClass(cls):
        proxy.stop(cls.server)

    def test_settings_published_together(self):
        self.assertEqual(self.server.upstream, (MOCK, mock_immich.KEY))
        with urlopen(f'{self.base}/api/assets/{self.asset}/thumbnail', timeout=10) as resp:
            self.assertEqual((resp.status, resp.read(8)), (200, b'\x89PNG\r\n\x1a\n'))

    def test_stopping_cuts_a_relay_under_way(self):
        import http.client
        held, done = threading.Event(), threading.Event()

        def stuck(handler):                             # a relay sat waiting on a socket, as at Kodi's exit
            held.set()
            try:
                handler.connection.recv(1)
            except OSError:
                pass
            done.set()
        server = proxy.Server(52299)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with mock.patch.object(proxy.Handler, 'relay', stuck):
            conn = http.client.HTTPConnection('127.0.0.1', 52299, timeout=10)
            conn.request('GET', '/api/assets/{}/thumbnail'.format(self.asset), headers={'Host': '127.0.0.1:52299'})
            self.assertTrue(held.wait(5))
            t = time.time()
            proxy.stop(server)
            self.assertTrue(done.wait(2))                                     # cut at once, not after a timeout
            self.assertLess(time.time() - t, 2)
            with self.assertRaises((http.client.HTTPException, OSError)):
                conn.getresponse()

    @unittest.skipUnless(PIL, 'needs PIL')
    def test_fanart_composed_to_fit(self):
        from PIL import Image
        tall = next(a['id'] for a in mock_immich.ASSETS if a['ratio'] < 1)
        with urlopen(f'{self.base}/fanart/{tall}', timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            im = Image.open(io.BytesIO(resp.read()))
        self.assertAlmostEqual(im.width / im.height, 16 / 9, places=2)
        with urlopen(Request(f'{self.base}/fanart/{tall}', method='HEAD'), timeout=10) as resp:
            self.assertEqual((resp.status, resp.read()), (200, b''))
        with self.assertRaises(HTTPError) as got:
            urlopen(f'{self.base}/fanart/not-an-id', timeout=10)
        self.assertEqual(got.exception.code, 404)

    def test_person_fanart_passes_over_a_group_shot(self):
        person, group = mock_immich.PEOPLE[0], mock_immich.ASSETS[1]          # group: also person 1's
        alone = person['members'][0]
        with mock.patch.dict(person, members=[group] + person['members']):
            with urlopen(f'{self.base}/fanart/person/{person["id"]}', timeout=10) as resp:
                got = resp.read()
        with urlopen(f'{self.base}/fanart/{alone["id"]}', timeout=10) as resp:
            self.assertEqual(got, resp.read())
        with urlopen(f'{self.base}/fanart/tag/{mock_immich.TAGS[2]["id"]}', timeout=10) as resp:
            self.assertEqual(resp.status, 200)
        with self.assertRaises(HTTPError) as got:
            urlopen(f'{self.base}/fanart/person/0000', timeout=10)          # nobody, so no photo
        self.assertEqual(got.exception.code, 502)

    def test_clip_slowed_and_served_in_ranges(self):
        url = f'{self.base}/clip/{self.asset}'
        slowed = proxy.retime(mock_immich.clip_mp4(), proxy.CLIP_SPEED)
        with urlopen(url, timeout=10) as resp:
            self.assertEqual((resp.status, resp.headers['Content-Type'], resp.read()), (200, 'video/mp4', slowed))
        with urlopen(Request(url, headers={'Range': 'bytes=10-19'}), timeout=10) as resp:
            self.assertEqual((resp.status, resp.headers['Content-Range'], resp.read()),
                             (206, f'bytes 10-19/{len(slowed)}', slowed[10:20]))
        with urlopen(Request(url, headers={'Range': f'bytes={len(slowed) - 4}-'}), timeout=10) as resp:
            self.assertEqual(resp.read(), slowed[-4:])
        with urlopen(Request(url, method='HEAD'), timeout=10) as resp:
            self.assertEqual((resp.headers['Content-Length'], resp.read()), (str(len(slowed)), b''))
        with self.assertRaises(HTTPError) as got:
            urlopen(Request(url, headers={'Range': f'bytes={len(slowed)}-'}), timeout=10)
        self.assertEqual(got.exception.code, 416)

    def done(self, since):
        entries = [e.rpartition('@') for e in xbmcgui.Window(10000).getProperty(proxy.DONE).split()]
        return [name for name, _, at in entries if float(at) >= since]

    def test_finished_photo_announced(self):
        since = time.time()
        url = f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=fullsize'
        urlopen(Request(url, method='HEAD'), timeout=10).close()
        time.sleep(0.2)
        self.assertEqual(self.done(since), [])
        with urlopen(url, timeout=10) as resp:
            resp.read()
        time.sleep(0.2)
        self.assertEqual(self.done(since), [f'{self.asset}:fullsize'])

    def test_photo_on_its_way_until_sent(self):
        seen, relay = [], proxy.Handler.relay

        def watched(handler):
            if proxy.viewed(handler.path):
                seen.extend(proxy.sending())
            relay(handler)
        with mock.patch.object(proxy.Handler, 'relay', watched), \
                urlopen(f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=fullsize', timeout=10) as resp:
            resp.read()
        time.sleep(0.2)
        self.assertEqual((seen, proxy.sending()), ([f'{self.asset}:fullsize'], []))
        with urlopen(self.base + proxy.SENDING, timeout=10) as resp:
            self.assertEqual(resp.read(), b'\n')

    def test_no_window_call_before_a_photo_is_sent(self):       # Kodi's own viewer waits for the photo with its GUI locked
        with mock.patch.object(proxy, 'announce'), mock.patch.object(proxy.xbmcgui, 'Window', side_effect=AssertionError), \
                urlopen(f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=fullsize', timeout=10) as resp:
            self.assertTrue(resp.read())

    def failures(self, since):
        entries = [e.rpartition('@') for e in xbmcgui.Window(10000).getProperty(proxy.FAILED).split()]
        return [(name, rest.partition(':')[2]) for name, _, rest in entries if float(rest.partition(':')[0]) >= since]

    def upstream(self, url):
        settings = {'server_url': url, 'api_key': 'k'}
        with mock.patch.object(kodi, 'fresh_setting', side_effect=settings.get):
            self.monitor.onSettingsChanged()
        self.addCleanup(self.monitor.onSettingsChanged)

    def test_cut_off_photo_not_announced(self):
        self.upstream(BROKEN)
        since = time.time()
        with urlopen(f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=fullsize', timeout=10) as resp:
            try:
                resp.read()
            except IncompleteRead:
                pass
        time.sleep(0.2)
        self.assertEqual(self.done(since), [])
        self.assertEqual(self.failures(since), [(f'{self.asset}:fullsize', 'cut')])

    def test_missing_photo_reported_gone(self):
        gone = '0000aaaa-0000-0000-0000-000000000000'
        since = time.time()
        with self.assertRaises(HTTPError) as got:
            urlopen(f'{self.base}/api/assets/{gone}/thumbnail.jpg?size=preview', timeout=10)
        self.assertEqual(got.exception.code, 404)
        time.sleep(0.2)
        self.assertEqual(self.failures(since), [(f'{gone}:preview', 'gone')])

    def test_recent_photo_sent_again_while_immich_is_away(self):
        url = f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=preview&edited=true'
        with urlopen(url, timeout=10) as resp:
            photo = resp.read()
        time.sleep(0.2)
        self.upstream('http://127.0.0.1:1')
        since = time.time()
        with urlopen(url, timeout=10) as resp:
            self.assertEqual((resp.status, resp.read()), (200, photo))
        other = mock_immich.ASSETS[1]['id']
        with self.assertRaises(HTTPError) as got:
            urlopen(f'{self.base}/api/assets/{other}/thumbnail.jpg?size=preview&edited=true', timeout=10)
        self.assertEqual(got.exception.code, 502)
        time.sleep(0.2)
        self.assertEqual(self.done(since), [f'{self.asset}:preview'])
        self.assertEqual(self.failures(since), [(f'{other}:preview', 'away')])

    def test_photo_asked_for_in_a_range_is_kept(self):
        url = f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=fullsize'
        with urlopen(Request(url, headers={'Range': 'bytes=0-'}), timeout=10) as resp:     # as Kodi asks
            self.assertEqual(resp.status, 206)
            photo = resp.read()
        with urlopen(Request(url, headers={'Range': 'bytes=0-9'}), timeout=10) as resp:   # only part of it
            resp.read()
        time.sleep(0.2)
        self.upstream('http://127.0.0.1:1')
        with urlopen(Request(url, headers={'Range': 'bytes=0-'}), timeout=10) as resp:
            self.assertEqual((resp.status, resp.headers['Content-Range'], resp.read()),
                             (206, f'bytes 0-{len(photo) - 1}/{len(photo)}', photo))
        with urlopen(Request(url, headers={'Range': 'bytes=10-19'}), timeout=10) as resp:
            self.assertEqual(resp.read(), photo[10:20])

    def test_edits_made_in_immich_kept_at_full_size(self):
        whole, cut = (next(a for a in mock_immich.ASSETS if a['edited'] is e and a['n'] % 7 not in (3, 5)) for e in (False, True))
        for asset, want in ((whole, False), (cut, True)):
            url = f'{self.base}/api/assets/{asset["id"]}/thumbnail.jpg?size=fullsize'
            for headers in ({}, {'Range': 'bytes=0-'}):
                with self.subTest(edited=want, headers=headers), \
                        urlopen(Request(url, headers=headers), timeout=10) as resp:
                    self.assertEqual(resp.read(), mock_immich.png(asset, 1440, edited=want))

    def test_photo_shown_when_its_edits_cannot_be_looked_up(self):
        asset = next(a for a in mock_immich.ASSETS if a['edited'] and a['n'] % 7 not in (3, 5))
        cut_short = mock.MagicMock()
        cut_short.__enter__().read.side_effect = IncompleteRead(b'')
        for answer in (HTTPError('', 403, 'no asset.read', {}, None), HTTPError('', 503, 'down', {}, None), cut_short,
                       io.BytesIO(b'<html>'), io.BytesIO(b'[]')):
            def look_up(req, **kwargs):
                if not req.full_url.endswith(asset['id']):
                    return urlopen(req, **kwargs)
                if isinstance(answer, HTTPError):
                    raise answer
                return answer
            with self.subTest(answer=answer), mock.patch.object(proxy, 'urlopen', look_up), \
                    urlopen(f'{self.base}/api/assets/{asset["id"]}/thumbnail.jpg?size=fullsize', timeout=10) as resp:
                self.assertEqual((resp.status, resp.read()), (200, mock_immich.png(asset, 1440)))

    def test_unreachable_immich_asked_once(self):
        self.server.photos.clear()
        tried = []

        def away(req, **kwargs):
            tried.append(req.full_url)
            raise OSError('no route')
        with mock.patch.object(proxy, 'urlopen', away), self.assertRaises(HTTPError) as got:
            urlopen(f'{self.base}/api/assets/{mock_immich.ASSETS[2]["id"]}/thumbnail.jpg?size=fullsize', timeout=10)
        self.assertEqual((got.exception.code, len(tried)), (502, 1))        # Kodi waits five seconds for us at exit

    def test_photo_not_asked_for_once_kodi_closes(self):
        tried = []

        def look_up(req, **kwargs):
            tried.append(req.full_url)
            return io.BytesIO(b'{}')
        with mock.patch.object(proxy, 'urlopen', look_up), mock.patch.object(api, 'aborting', lambda: True), \
                self.assertRaises(OSError):
            urlopen(f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=fullsize', timeout=10)
        self.assertEqual(len(tried), 1)

    def test_avif_original_sent_as_its_preview(self):
        avif = next(a['id'] for a in mock_immich.ASSETS if a['n'] % 7 == 3)
        with urlopen(f'{self.base}/api/assets/{avif}/thumbnail?size=preview&edited=true', timeout=10) as resp:
            preview = resp.read()
        for method, headers in (('HEAD', {}), ('GET', {}), ('GET', {'Range': 'bytes=0-'})):     # the last as Kodi asks
            with urlopen(Request(f'{self.base}/api/assets/{avif}/thumbnail?size=fullsize', method=method, headers=headers),
                         timeout=10) as resp:
                self.assertEqual((resp.headers['Content-Type'], resp.read()), ('image/png', b'' if method == 'HEAD' else preview))

    def test_name_for_kodi_left_out_upstream(self):
        named = f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=fullsize'
        with urlopen(f'{self.base}/api/assets/{self.asset}/thumbnail?size=fullsize', timeout=10) as resp:
            photo = resp.read()
        since = time.time()
        with urlopen(named, timeout=10) as resp:
            self.assertEqual((resp.status, resp.read()), (200, photo))
        with urlopen(Request(named, method='HEAD'), timeout=10) as resp:
            self.assertEqual((resp.status, resp.read()), (200, b''))
        with urlopen(Request(named, headers={'Range': 'bytes=10-19'}), timeout=10) as resp:   # as for a gain map
            self.assertEqual((resp.status, resp.headers['Content-Range'], resp.read()),
                             (206, f'bytes 10-19/{len(photo)}', photo[10:20]))
        time.sleep(0.2)
        self.assertEqual(self.done(since), [f'{self.asset}:fullsize'])
        self.assertEqual(self.failures(since), [])
        self.assertEqual(self.server.photos[named[len(self.base):]][1], photo)
        for other in (f'/api/assets/{self.asset}/original.jpg', f'/api/people/{mock_immich.PEOPLE[0]["id"]}/thumbnail.jpg'):
            with self.subTest(other=other), self.assertRaises(HTTPError) as got:
                urlopen(f'{self.base}{other}', timeout=10)
            self.assertEqual(got.exception.code, 404)

    def test_named_photo_kodi_cannot_tell_sent_as_its_preview(self):
        for n in (3, 5):                                # AVIF, GIF
            asset = next(a['id'] for a in mock_immich.ASSETS if a['n'] % 7 == n)
            with urlopen(f'{self.base}/api/assets/{asset}/thumbnail?size=preview&edited=true', timeout=10) as resp:
                preview = resp.read()
            for method, headers in (('HEAD', {}), ('GET', {}), ('GET', {'Range': 'bytes=0-'})):
                with self.subTest(n=n, method=method, headers=headers), \
                        urlopen(Request(f'{self.base}/api/assets/{asset}/thumbnail.jpg?size=fullsize', method=method,
                                        headers=headers), timeout=10) as resp:
                    self.assertEqual((resp.headers['Content-Type'], resp.read()),
                                     ('image/png', b'' if method == 'HEAD' else preview))
        gif = next(a['id'] for a in mock_immich.ASSETS if a['n'] % 7 == 5)
        with urlopen(f'{self.base}/api/assets/{gif}/thumbnail?size=fullsize', timeout=10) as resp:
            self.assertEqual(resp.headers['Content-Type'], 'image/gif')       # unnamed, so left alone

    def test_list_photos_not_kept_or_announced(self):
        self.server.photos.clear()
        since = time.time()
        with urlopen(f'{self.base}/api/assets/{self.asset}/thumbnail?size=preview&edited=true', timeout=10) as resp:
            resp.read()
        time.sleep(0.2)
        self.assertFalse(self.server.photos)
        self.assertEqual(self.done(since), [])          # or the viewer takes the photo for loaded

    def test_failure_reasons(self):
        codes = (200, 304, 400, 401, 403, 404, 410, 429, 500, 501, 502, 503, 504)
        self.assertEqual([proxy.failure(c) for c in codes],
                         [None, None, 'gone', 'away', 'away', 'gone', 'gone', 'away', 'error', 'error', 'away', 'away',
                          'away'])

    def test_newest_photos_kept_within_bounds(self):
        server = proxy.Server(0)
        self.addCleanup(server.server_close)
        for k in range(6):
            server.keep(f'/p{k}', 'image/jpeg', b'x')
        self.assertEqual(list(server.photos), ['/p2', '/p3', '/p4', '/p5'])
        with mock.patch.object(proxy, 'PHOTOS_BYTES', 10):
            server.keep('/big', 'image/jpeg', b'x' * 9)
        self.assertEqual(list(server.photos), ['/p5', '/big'])

    def test_upstream_cut_off(self):
        errors = []
        settings = {'server_url': BROKEN, 'api_key': 'k'}
        with mock.patch.object(kodi, 'fresh_setting', side_effect=settings.get):
            self.monitor.onSettingsChanged()
        self.addCleanup(self.monitor.onSettingsChanged)
        with mock.patch.object(self.server, 'handle_error', side_effect=lambda *a: errors.append(sys.exc_info()[1])):
            with urlopen(f'{self.base}/api/assets/{self.asset}/original', timeout=10) as resp:
                resp.read()
            time.sleep(0.2)
        self.assertEqual(errors, [])


class Retime(unittest.TestCase):
    def field(self, data, kind, offset, nth=0):
        at = -1
        for _ in range(nth + 1):
            at = data.index(kind, at + 1)
        return struct.unpack_from('>I', data, at + 4 + offset)[0]

    def test_clocks_slowed_samples_kept(self):
        slowed = proxy.retime(mock_immich.clip_mp4(), 0.5)
        self.assertEqual(len(slowed), len(mock_immich.clip_mp4()))
        self.assertEqual([self.field(slowed, b'mvhd', 16), self.field(slowed, b'tkhd', 20),
                          self.field(slowed, b'elst', 8)], [3600, 3600, 3600])       # 1.8 s movie, now 3.6
        self.assertEqual((self.field(slowed, b'mdhd', 12), self.field(slowed, b'mdhd', 16)), (7680, 27648))

    def test_every_track_slowed(self):
        slowed = proxy.retime(mock_immich.clip_mp4((b'vide', b'meta')), 0.5)
        self.assertEqual([self.field(slowed, b'mdhd', 12, n) for n in (0, 1)], [7680, 7680])

    def test_left_alone_when_unsafe(self):
        for data in (mock_immich.clip_mp4((b'vide', b'soun')),      # sound would drift
                     mock_immich.clip_mp4(fragmented=True),
                     mock_immich.clip_mp4((b'meta',)),
                     mock_immich.clip_mp4()[:100],                   # cut off inside the moov
                     b'not an mp4'):
            with self.subTest(data=data[:24]):
                self.assertIsNone(proxy.retime(data, 0.5))


class Slideshow(NoProxy):
    def run_viewer(self, player):
        assets = api.ImmichClient().search_page(size=2)[0]
        window = make_viewer(assets)
        window.actions = [10]
        with mock.patch.object(xbmc, 'Player', player):
            window.run()
        return window

    def test_music_keeps_playing(self):
        xbmc.BUILTINS.clear()
        self.run_viewer(Music)
        self.assertNotIn(viewer.STOP, xbmc.BUILTINS)
        self.run_viewer(Video)
        self.assertIn(viewer.STOP, xbmc.BUILTINS)

    def test_one_monitor(self):
        api.aborting()
        made = []

        class Counted(xbmc.Monitor):
            def __init__(self):
                super().__init__()
                made.append(self)

        with mock.patch.object(xbmc, 'Monitor', Counted):
            self.run_viewer(xbmc.Player)
        self.assertEqual(len(made), 1)

    def test_backdrop_ignores_unsafe_id(self):
        window = make_viewer([])
        found = window.backdrop({'id': '../escaped', 'thumbhash': THUMBHASH})
        self.assertFalse(os.path.exists(os.path.join(kodi.PROFILE, 'escaped.png')))
        self.assertFalse(found.endswith('.png'))
        good = window.backdrop({'id': 'c4ca4238-a0b9-2382-0dcc-509a6f75849b', 'thumbhash': THUMBHASH})
        self.assertTrue(os.path.exists(good))


class Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *a, **k: self.calls.append((name,) + a)

    def zooms(self):
        """(start, end, center) of each zoom animation set, as the control sees them."""
        found = []
        for call in self.calls:
            if call[0] == 'setAnimations':
                for _, spec in call[1]:
                    if 'effect=zoom' in spec:
                        f = dict(p.split('=', 1) for p in spec.split() if '=' in p)
                        found.append((float(f['start']), float(f['end']), f['center']))
        return found

    def last(self):
        """The animations of the last setAnimations call, parsed."""
        call = [c for c in self.calls if c[0] == 'setAnimations'][-1]
        return [dict(p.split('=', 1) for p in spec.split() if '=' in p) for _, spec in call[1]]

    def net_zoom(self):
        """(start, end) of the last zooms set, chained legs combined, to 3 places then 2."""
        legs = [f for f in self.last() if f['effect'] == 'zoom']
        start, end = float(legs[0]['start']), float(legs[0]['end'])
        for f in legs[1:]:
            start, end = start * float(f['start']) / 100, end * float(f['end']) / 100
        return round(round(start, 3), 2), round(round(end, 3), 2)

    def net_slide(self):
        """((x, y) start, (x, y) end) of the last slides set, chained legs added, to 2 places."""
        legs = [[tuple(float(n) for n in f[k].split(',')) for k in ('start', 'end')]
                for f in self.last() if f['effect'] == 'slide']
        if not legs:
            return None
        (sx, sy), (ex, ey) = legs[0]
        for (ax, ay), (bx, by) in legs[1:]:
            sx, sy, ex, ey = sx + ax, sy + ay, ex + bx, ey + by
        return (round(sx, 2), round(sy, 2)), (round(ex, 2), round(ey, 2))

    def slides(self):
        """(start, end, tween, easing, time) of each slide animation set."""
        found = []
        for call in self.calls:
            if call[0] == 'setAnimations':
                for _, spec in call[1]:
                    if 'effect=slide' in spec:
                        f = dict(p.split('=', 1) for p in spec.split() if '=' in p)
                        pair = lambda v: tuple(float(n) for n in v.split(','))
                        found.append((pair(f['start']), pair(f['end']), f.get('tween'), f.get('easing'), f['time']))
        return found


OUT = 1.1 * viewer.SUPERSAMPLE                        # photo controls over the screen, at 110%


def net(percent):
    """An on-screen zoom as net_zoom() sees it: shrunk to 3 places, then 2."""
    return round(round(percent / OUT, 3), 2)


class KenBurns(NoProxy):
    def viewer(self, kenburns=True, playing=True, height='1080', ratio=16 / 9, zoom=110, size=None, hires=False,
               smooth=True):
        assets = api.ImmichClient().search_page(size=2)[0]
        assets[0]['ratio'] = ratio
        assets[0]['width'], assets[0]['height'] = size or (None, None)
        window = make_viewer(assets)
        self.window = window
        window.playing = playing
        controls = {}
        with mock.patch.object(window, 'getControl', lambda i: controls.setdefault(i, Recorder())), \
                mock.patch.object(xbmc, 'getInfoLabel', lambda s: height if s == 'System.ScreenHeight' else ''), \
                mock.patch.object(kodi, 'setting_bool', lambda k: {'kenburns': kenburns, 'full_resolution': hires, 'smooth_zoom': smooth}.get(k, False)), \
                mock.patch.object(window.client, 'key_info', lambda: {'permissions': ['all']}), \
                mock.patch.object(kodi, 'setting_int', lambda k: {'slide_time': 5, 'zoom': zoom}.get(k, 0)):
            window.setup()
            window.display(0)
        main = window.layers[0][2] if window.prepared.get(0, (0, True))[1] else window.layers[0][3]
        return window.main or main

    def test_photo_decoded_at_largest_frame(self):
        main = self.viewer()
        names = [c[0] for c in main.calls]
        self.assertIn(('setWidth', round(1920 * OUT)), main.calls)
        self.assertIn(('setHeight', round(1080 * OUT)), main.calls)
        loaded = [i for i, c in enumerate(main.calls) if c[0] == 'setImage' and c[1]]
        self.assertTrue(loaded and names.index('setWidth') < loaded[0])

    def test_zoom_only_shrinks(self):
        main = self.viewer()
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])
        cx, cy = (int(v) for v in main.last()[0]['center'].split(','))
        self.assertIn(('setPosition', round(cx * (1 - OUT)), round(cy * (1 - OUT))), main.calls)

    def test_still_photo_fills_screen(self):
        main = self.viewer(playing=False)
        self.assertEqual(main.zooms()[-1:], [(round(100 / OUT, 3), round(100 / OUT, 3), '960,540')])
        self.assertIn(('setPosition', round(960 * (1 - OUT)), round(540 * (1 - OUT))), main.calls)

    def test_4k_interface_outsizes_too(self):
        main = self.viewer(height='2160')
        self.assertIn(('setWidth', round(1920 * OUT)), main.calls)
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])

    def test_smooth_zoom_off_decodes_at_zoom_size(self):
        main = self.viewer(smooth=False)
        self.assertIn(('setWidth', 2112), main.calls)
        self.assertEqual(sorted(main.net_zoom()), [round(100 / 1.1, 2), 100.0])

    def test_off_leaves_controls_alone(self):
        main = self.viewer(kenburns=False)
        self.assertFalse([c for c in main.calls if c[0] in ('setWidth', 'setHeight', 'setPosition')])
        self.assertEqual(main.zooms(), [])

    def test_portrait_fits_over_backdrop(self):
        main = self.viewer(ratio=0.75)
        back = self.window.layers[0][1]
        self.assertIs(main, self.window.layers[0][3])
        self.assertTrue([c for c in back.calls if c[0] == 'setImage' and c[1]])
        self.assertIsNone(main.net_slide())
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])

    def test_three_two_fits_over_backdrop(self):
        main = self.viewer(ratio=1.5)
        self.assertIs(main, self.window.layers[0][3])

    def test_short_panorama_fits(self):
        main = self.viewer(height='2160', ratio=3.92, size=(4000, 1020), hires=True)
        self.assertIs(main, self.window.layers[0][3])
        self.assertIsNone(main.net_slide())

    def test_panorama_pans_sideways(self):
        main = self.viewer(ratio=3.92)
        self.assertIn(('setWidth', round(1080 * 3.92 * OUT)), main.calls)
        (x0, y0), (_, y1) = main.net_slide()
        self.assertEqual((abs(x0), y0, y1), (round(0.015 * 1920 * 9.6 / 2, 2), 0.0, 0.0))

    def test_four_three_keeps_zooming(self):
        main = self.viewer(ratio=4 / 3)
        self.assertEqual(main.slides(), [])
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])

    def test_paused_pan_photo_shows_centre(self):
        main = self.viewer(ratio=3.92, playing=False)
        self.assertEqual(main.slides(), [])
        self.assertEqual(main.zooms()[-1:], [(round(100 / OUT, 3), round(100 / OUT, 3), '960,540')])

    def test_pause_eases_back_to_rest(self):
        for ratio in (16 / 9, 3.92):                        # zoom, then pan
            main = self.viewer(ratio=ratio)
            kb = self.window.kb
            now = time.time()
            kb['t0'] = now - kb['time'] / 2000.0            # half way through
            mid = self.window.state(viewer.ease(0.5, 'skew'))
            with mock.patch.object(viewer.time, 'time', return_value=now):
                self.window.settle()
            legs = main.last()
            self.assertEqual({(f['tween'], f['easing'], f['time']) for f in legs}, {('sine', 'out', '1500')})
            zoom = next(f for f in legs if f['effect'] == 'zoom')
            self.assertEqual((float(zoom['start']), float(zoom['end'])), (mid[0], round(100 / OUT, 3)))
            slide = [f['end'] for f in legs if f['effect'] == 'slide']
            self.assertEqual(slide, ['0,0'] if ratio > 3 else [])
            self.assertIsNone(self.window.kb)

    def test_resume_starts_gently_from_rest(self):
        for ratio in (16 / 9, 3.92):
            main = self.viewer(ratio=ratio)
            self.window.settle()
            self.window.stay = 3
            self.window.thaw()
            legs = [f for f in main.last() if f['effect'] in ('zoom', 'slide')]
            self.assertEqual({(f['tween'], f['easing']) for f in legs}, {('sine', 'inout')})
            self.assertFalse([f for f in legs if 'delay' in f])
            self.assertEqual(main.net_zoom()[0], net(100))
            if ratio > 3:
                self.assertEqual(main.net_slide()[0], (0.0, 0.0))
            else:
                self.assertEqual(int(legs[0]['time']), int((3000 + self.window.fade) * 1.1))

    def still(self, **kw):
        self.viewer(playing=False, **kw)
        window = self.window
        with mock.patch.object(window.monitor, 'waitForAbort', lambda s: False):
            window.sharpen()
        return window

    def test_paused_photo_gets_a_sharp_still(self):
        window = self.still()
        cover = window.stills[1]
        self.assertIs(window.still['ctrl'], cover)
        self.assertEqual([c for c in cover.calls if c[0] in ('setPosition', 'setWidth', 'setHeight')],
                         [('setPosition', 0, 0), ('setWidth', 1920), ('setHeight', 1080)])
        self.assertTrue([c for c in cover.calls if c[0] == 'setImage' and c[1]])
        self.assertIsNotNone(window.preload_at)             # the next photo still loads behind

    def test_paused_panorama_still_spans(self):
        window = self.still(ratio=3.92)
        fit = window.stills[2]
        self.assertIs(window.still['ctrl'], fit)
        self.assertIn(('setWidth', round(1080 * 3.92)), fit.calls)

    def test_resume_gives_a_whole_slide(self):
        self.viewer()
        window = self.window
        window.next_at = time.time() + 0.5                  # nearly over when paused
        window.handle(12)
        window.handle(12)
        self.assertAlmostEqual(window.next_at - time.time(), window.stay, delta=0.1)
        window.handle(12)
        window.still = {'ctrl': window.stills[1], 'name': '', 'since': 0, 'arrived': None, 'shown': True}
        window.handle(12)                                   # waits for the still to fade first
        self.assertAlmostEqual(window.next_at - time.time(), window.stay + viewer.SWAP, delta=0.1)

    def test_paused_slide_schedules_the_still(self):
        self.viewer(playing=False)
        self.assertEqual(self.window.still_at, self.window.preload_at)
        self.viewer(playing=False, smooth=False)
        self.assertIsNotNone(self.window.still_at)          # still outsized by the zoom
        self.viewer(playing=False, kenburns=False)
        self.assertIsNone(self.window.still_at)

    def test_still_fades_over_the_moving_photo(self):
        window = self.still()
        window.show_still()
        (fade,) = window.stills[0].last()
        self.assertEqual((fade['start'], fade['end'], fade['time']), ('0', '100', '600'))
        layers = [len(layer[0].calls) for layer in window.layers]
        moves = len(window.main.calls)
        window.stay = 3
        window.thaw()
        legs = [f for f in window.main.last() if f['effect'] == 'zoom']
        self.assertEqual({(f['delay'], f['center']) for f in legs}, {('600', '960,540')})   # after the still, in place
        self.assertFalse([c for c in window.main.calls[moves:] if c[0] == 'setPosition'])
        (fade,) = window.stills[0].last()
        self.assertEqual((fade['start'], fade['end'], fade['time']), ('100', '0', '600'))
        self.assertEqual([len(layer[0].calls) for layer in window.layers], layers)   # photo layers untouched
        self.assertIsNone(window.still)
        self.assertIs(window.unstill[0], window.stills[1])  # texture let go once faded
        self.assertEqual(window.main.net_zoom()[0], net(100))

    def test_next_photo_fades_the_still_with_it(self):
        window = self.still()
        window.show_still()
        with mock.patch.object(window.monitor, 'waitForAbort', lambda s: False):
            window.display(1, 500)
        (fade,) = window.stills[0].last()
        self.assertEqual((fade['start'], fade['end'], fade['time']), ('100', '0', '500'))

    def test_motion_rises_fast_and_settles_slowly(self):
        for ratio in (16 / 9, 3.92):                        # zoom, then pan
            main = self.viewer(ratio=ratio)
            legs = [f for f in main.last() if f['effect'] == 'zoom']
            ms = self.window.kb['time']
            self.assertEqual([(f.get('tween'), f.get('easing')) for f in legs], [('sine', 'in'), ('sine', 'out')])
            self.assertEqual((int(legs[0]['time']), int(legs[1]['delay']), int(legs[1]['time'])),
                             (round(ms * 0.3), round(ms * 0.3), ms - round(ms * 0.3)))
            z0, z1 = float(legs[0]['start']), float(legs[0]['end']) * float(legs[1]['end']) / 100
            self.assertAlmostEqual((float(legs[0]['end']) - z0) / (z1 - z0), 0.3, delta=0.01)

    def test_zoom_setting_capped(self):
        self.viewer(zoom=125)
        self.assertEqual(self.window.zoom, 110)

    def test_screen_sized_photo_zooms(self):
        main = self.viewer(height='2160', size=(3840, 2160), hires=True)    # one to one on a 4K screen
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])
        main = self.viewer(height='2160', size=(4000, 2250), hires=True)
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])

    def test_panorama_zooms_as_it_pans(self):
        main = self.viewer(height='2160', ratio=3.92, size=(12672, 2200), hires=True)
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])
        self.assertTrue(main.net_slide())

    def test_enlarged_preview_still_zooms(self):
        main = self.viewer(height='2160', ratio=4 / 3, size=(4080, 3060))
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])   # a 1440 preview is already past one to one
        main = self.viewer(height='2160', ratio=0.75, size=(3060, 4080))    # a rotated phone portrait
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])

    def test_unknown_size_uses_setting(self):
        main = self.viewer(height='2160')
        self.assertEqual(sorted(main.net_zoom()), [net(100), net(110)])

    def test_delay_follows_skin_speed(self):
        with mock.patch.object(viewer, 'skin_slowdown', lambda: 0.5):
            spec = viewer.anim('zoom', start=100, end=110, time=1000, delay=300)[1]
        f = dict(p.split('=', 1) for p in spec.split() if '=' in p)
        self.assertEqual((f['time'], f['delay']), ('2000', '600'))


class Tiles(NoProxy):
    def setUp(self):
        super().setUp()
        shutil.rmtree(tiles.tile_dir(), ignore_errors=True)
        self.addCleanup(shutil.rmtree, tiles.tile_dir(), True)
        self.client = api.ImmichClient()

    def ids(self, assets):
        return {a['id'] for a in assets}

    def test_on_this_day_prefers_a_memory(self):
        memories = self.ids(a for _, assets in self.client.memories(date.today()) for a in assets)
        self.assertIn(tiles.pick(self.client, 'memories', '2026-10-02')['id'], memories)

    def test_on_this_day_falls_back_to_any_photo(self):
        with mock.patch.object(self.client, 'memories', lambda day: []):
            picked = tiles.pick(self.client, 'memories', '2026-10-02')
        self.assertIn(picked['id'], self.ids(mock_immich.ASSETS))

    def test_albums_use_the_newest_cover(self):
        self.assertEqual(tiles.pick(self.client, 'albums', '2026-10-02')['id'], mock_immich.ASSETS[0]['id'])

    def test_tiles_show_different_photos(self):
        memories = [a['id'] for _, assets in self.client.memories(date.today()) for a in assets]
        days = tiles.pick(self.client, 'memories', '2026-10-02')['id']
        other = tiles.pick(self.client, 'memories', '2026-10-02', {days})['id']
        self.assertIn(other, memories)
        self.assertNotEqual(other, days)
        only = {a['id'] for a in mock_immich.ASSETS}           # nothing new left: share rather than show nothing
        self.assertIn(tiles.pick(self.client, 'memories', '2026-10-02', only)['id'], memories)

    def test_timeline_shows_the_newest_day(self):
        self.assertEqual(tiles.pick(self.client, 'timeline', '2026-10-02')['id'], mock_immich.ASSETS[0]['id'])

    def test_same_photo_all_day(self):
        days = [tiles.pick(self.client, 'memories', day)['id'] for day in ('2026-10-02', '2026-10-02')]
        self.assertEqual(days[0], days[1])

    def test_offline_gives_no_photo(self):
        self.assertIsNone(tiles.pick(api.ImmichClient(BROKEN, 'k', timeout=0.5), 'memories', '2026-10-02'))

    def test_without_pil_the_photo_is_used(self):
        dest = os.path.join(kodi.ensure_dir(tiles.tile_dir()), 'x.jpg')
        with mock.patch.dict(sys.modules, {'PIL': None}):
            tiles.render(b'photo', 'Immich', dest)
        with open(dest, 'rb') as f:
            self.assertEqual(f.read(), b'photo')
        self.assertFalse(os.path.exists(dest + '.tmp'))

    @unittest.skipUnless(PIL, 'needs PIL')
    def test_tile_is_square_dark_and_labelled(self):
        from PIL import Image
        dest = os.path.join(kodi.ensure_dir(tiles.tile_dir()), 'x.jpg')
        photo = self.client.image(mock_immich.ASSETS[0]['id'])
        with mock.patch.object(tiles, 'font_file', lambda: (None, False)):
            tiles.render(photo, 'Immich', dest)
        im = Image.open(dest).convert('L')
        self.assertEqual(im.size, (tiles.SIZE, tiles.SIZE))
        centre = im.crop((128, 216, 384, 296)).getextrema()
        self.assertEqual(centre[1], 255)                    # white text in the middle
        self.assertLess(im.crop((0, 0, 64, 64)).getextrema()[1], 160)   # darkened photo at the corner
        row = [im.getpixel((x, tiles.SIZE // 2)) for x in range(tiles.SIZE)]
        first = next(x for x, v in enumerate(row) if v > 240)
        with mock.patch.object(tiles, 'font_file', lambda: (None, False)), mock.patch.object(tiles, 'SHADOW', 0):
            tiles.render(photo, 'Immich', dest)
        plain = Image.open(dest).convert('L')
        darkest = lambda i: min(i.getpixel((x, tiles.SIZE // 2)) for x in range(first - 20, first))
        self.assertLess(darkest(im), darkest(plain) * 0.6)                                   # the halo beside the text

    @unittest.skipUnless(PIL, 'needs PIL')
    def test_tile_keeps_the_colour_profile(self):
        from PIL import Image
        dest = os.path.join(kodi.ensure_dir(tiles.tile_dir()), 'x.jpg')
        out = io.BytesIO(); Image.new('RGB', (600, 400), (200, 100, 100)).save(out, 'PNG', icc_profile=b'a P3 profile')
        with mock.patch.object(tiles, 'font_file', lambda: (None, False)):
            tiles.render(out.getvalue(), 'Immich', dest)
        self.assertEqual(Image.open(dest).info.get('icc_profile'), b'a P3 profile')

    @unittest.skipUnless(PIL, 'needs PIL')
    def test_one_text_size_fits_every_name(self):
        from PIL import Image, ImageDraw
        names = ['Places', 'On this day and more']
        with mock.patch.object(tiles, 'font_file', lambda: (None, False)):
            size = tiles.text_size(names)
            face, stroke = tiles.font(size)
        draw = ImageDraw.Draw(Image.new('L', (1, 1)))
        for name in names:
            for line in tiles.lines(draw, name, face, stroke, tiles.fit(size)).split('\n'):
                self.assertLessEqual(draw.textbbox((0, 0), line, font=face, stroke_width=stroke)[2], tiles.fit(size))

    @unittest.skipUnless(PIL, 'needs PIL')
    def test_long_names_wrap_rather_than_shrink(self):
        from PIL import Image, ImageDraw
        with mock.patch.object(tiles, 'font_file', lambda: (None, False)):
            self.assertEqual(tiles.text_size(['Search', 'Smart collections']), tiles.text_size(['collections']))
            self.assertLess(tiles.text_size(['Search', 'Supercalifragilistic']), tiles.text_size(['Search']))
            size = tiles.text_size(['Search', 'Smart collections'])
            face, stroke = tiles.font(size)
            draw = ImageDraw.Draw(Image.new('L', (1, 1)))
            self.assertEqual(tiles.lines(draw, 'Smart collections', face, stroke, tiles.fit(size)), 'Smart\ncollections')
            self.assertEqual(tiles.lines(draw, 'Search', face, stroke, tiles.fit(size)), 'Search')

    @unittest.skipUnless(PIL, 'needs PIL')
    def test_halo_sits_on_wrapped_lines(self):
        from PIL import Image, ImageDraw
        with mock.patch.object(tiles, 'font_file', lambda: (None, False)):
            size = tiles.text_size(['Favourites', 'On this day and more'])
            face, stroke = tiles.font(size)
        draw = ImageDraw.Draw(Image.new('L', (1, 1)))
        text = tiles.lines(draw, 'On this day and more', face, stroke, tiles.fit(size))
        self.assertIn('\n', text)
        mask = tiles.text_mask(text, face, stroke, size)
        glyphs = mask.getbbox()
        halo = tiles.halo(mask, size).point(lambda v: 255 if v > 40 else 0).getbbox()
        top, bottom = glyphs[1] - halo[1], halo[3] - glyphs[3]
        self.assertLessEqual(abs(top - bottom), 3)           # as far past the last line as the first

    @unittest.skipUnless(PIL, 'needs PIL')
    def test_names_drawn_past_the_fonts_hinting(self):
        with mock.patch.object(tiles, 'font_file', lambda: (None, False)):
            for size in (40, 72, 81, 102):
                face, stroke = tiles.font(size)
                self.assertGreater(face.size, 200, size)          # Estuary's Noto Sans is misdrawn up to 200 px
                self.assertEqual(face.size, size * tiles.scale(size))

    def test_a_refresh_past_midnight_keeps_its_day(self):
        with mock.patch.object(tiles, 'render', lambda data, label, dest, size: open(dest, 'wb').close()), \
                mock.patch.object(kodi, 'jsonrpc', lambda *a, **k: {}), \
                mock.patch.object(tiles, 'drawing', lambda day=None: (day or 'tomorrow') + ' v'):
            tiles.refresh(self.client, xbmc.Monitor())
        with open(tiles.stamp()) as f:
            self.assertEqual(f.read(), date.today().isoformat() + ' v')

    def test_skin_bold_font_first(self):
        skin = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, skin)
        os.makedirs(os.path.join(skin, 'xml'))
        os.makedirs(os.path.join(skin, 'fonts'))
        with open(os.path.join(skin, 'xml', 'Font.xml'), 'w') as f:
            f.write('<fonts><fontset id="Default"><font><name>font13</name><filename>Sans-Regular.ttf</filename></font>'
                    '<font><name>font_bold</name><filename>Sans-Bold.ttf</filename></font></fontset></fonts>')
        for name in ('Sans-Regular.ttf', 'Sans-Bold.ttf'):
            open(os.path.join(skin, 'fonts', name), 'w').close()
        where = lambda p: p.replace('special://skin', skin)
        with mock.patch.object(tiles.xbmcvfs, 'translatePath', where):
            self.assertEqual(tiles.font_file(), (os.path.join(skin, 'fonts', 'Sans-Bold.ttf'), True))
            os.remove(os.path.join(skin, 'fonts', 'Sans-Bold.ttf'))
            self.assertEqual(tiles.font_file(), (os.path.join(skin, 'fonts', 'Sans-Regular.ttf'), False))

    def test_refresh_draws_each_tile_once_a_day(self):
        calls = []
        def rpc(method, **params):
            calls.append(method)
            return {'textures': [{'textureid': 7}]} if method == 'Textures.GetTextures' else {}
        with mock.patch.object(tiles, 'render', lambda data, label, dest, size: open(dest, 'wb').close()), \
                mock.patch.object(kodi, 'jsonrpc', rpc):
            self.assertTrue(tiles.due())
            self.assertEqual(tiles.refresh(self.client, xbmc.Monitor()), len(tiles.FOLDERS))
            self.assertFalse(tiles.due())
        for key in tiles.FOLDERS:
            self.assertEqual(len(tiles.drawn(key)), 1, key)
        self.assertEqual(calls, ['Textures.GetTextures', 'Textures.RemoveTexture'])

    def test_missing_names_wait_for_a_restart(self):
        names = lambda i, *a: '' if i == 30026 else kodi.ADDON.getLocalizedString(i)
        with mock.patch.object(kodi, 'L', names), mock.patch.object(self.client, 'image', lambda *a: self.fail('fetched')):
            self.assertEqual(tiles.refresh(self.client, xbmc.Monitor()), 0)
        self.assertTrue(tiles.due())                         # tried again later
        self.assertEqual(tiles.drawn('shuffle'), [])

    def test_an_update_redraws_the_same_day(self):
        kodi.ensure_dir(tiles.tile_dir())
        with open(tiles.stamp(), 'w') as f:
            f.write(tiles.drawing())
        self.assertFalse(tiles.due())
        with mock.patch.object(kodi, 'ADDON_VERSION', '9.9.9'):
            self.assertTrue(tiles.due())

    def test_service_draws_with_a_short_timeout_and_stops_the_proxy_on_exit(self):
        seen, order = [], []
        class Monitor:                                      # one check, then Kodi exits
            waits = iter([False, True])
            def __init__(self, server): pass
            def waitForAbort(self, t): return next(self.waits)
            def abortRequested(self): return False
        with mock.patch.object(proxy, 'start', lambda: object()), mock.patch.object(proxy, 'stop', lambda s: order.append('stop')), \
                mock.patch.object(proxy, 'forget_cached_photos', lambda: None), \
                mock.patch.object(service, 'Monitor', Monitor), mock.patch.object(tiles, 'due', lambda: True), \
                mock.patch.object(tiles, 'refresh', lambda client, monitor: seen.append(client.timeout) or 1):
            with mock.patch.object(signin, 'checked', lambda *a: False):    # a server too old, or not looked at yet
                service.run()
            self.assertEqual(seen, [])
            Monitor.waits = iter([False, True])
            with mock.patch.object(signin, 'checked', lambda *a: True):
                service.run()
        self.assertEqual(seen, [service.TILE_TIMEOUT])
        self.assertEqual(order, ['stop', 'stop'])
        self.assertLessEqual(service.TILE_TIMEOUT, 4)                 # Kodi kills a service still running after five

    def test_off_draws_nothing(self):
        with mock.patch.dict(xbmcaddon.SETTINGS, {'tiles': 'false'}):
            self.assertFalse(tiles.due())

    def draw(self, *names):
        kodi.ensure_dir(tiles.tile_dir())
        for name in names:
            open(os.path.join(tiles.tile_dir(), name), 'w').close()
        return [os.path.join(tiles.tile_dir(), n) for n in names]

    def test_newest_drawing_wins(self):
        old, new = self.draw('timeline-100.jpg', 'timeline-200.jpg')
        self.assertEqual(tiles.current('timeline'), new)
        self.assertIsNone(tiles.current('places'))

    def test_old_drawings_go(self):
        gone, newest, other, stray = self.draw('memories-100.jpg', 'memories-200.jpg', 'timeline-100.jpg', 'immich-100.jpg')
        with mock.patch.object(kodi, 'jsonrpc', lambda *a, **k: {}):
            tiles.tidy()
        self.assertEqual([os.path.exists(p) for p in (gone, newest, other, stray)], [False, True, True, False])

    def test_menu_shows_tiles(self):
        tile, shuffle = self.draw('timeline-100.jpg', 'shuffle-100.jpg')
        del xbmcplugin.ITEMS[:]
        with mock.patch.object(signin, 'is_signed_in', lambda: True), mock.patch.object(signin, 'check', lambda: True):
            plugin.root()
        art = {url.split('action=')[-1]: li.art.get('thumb') for url, li, _ in xbmcplugin.ITEMS}
        self.assertEqual(art['timeline'], tile)
        self.assertEqual(art['play'], shuffle)              # Shuffle everything
        self.assertEqual(art['places'], kodi.ICON)          # no tile drawn yet
        with mock.patch.dict(xbmcaddon.SETTINGS, {'tiles': 'false'}):
            self.assertEqual(tiles.art('timeline'), kodi.ICON)


class Covers(NoProxy):
    """Years, months and countries show a photo, as cities do."""

    def setUp(self):
        super().setUp()
        self.client = api.ImmichClient()
        self.path = os.path.join(kodi.PROFILE, 'covers.json')
        if os.path.exists(self.path):
            os.remove(self.path)

    def listing(self, call):
        del xbmcplugin.ITEMS[:]
        call()
        return {li.label: li.art for _, li, _ in xbmcplugin.ITEMS}

    def test_years_and_months_show_their_newest_photo(self):
        buckets = self.client.timeline_buckets()
        years = self.listing(lambda: plugin.timeline(self.client))
        newest = {b['timeBucket'][:4]: b['timeBucket'] for b in sorted(buckets, key=lambda b: b['timeBucket'])}
        for y, art in years.items():
            first = next(a['id'] for a in self.client.timeline_bucket(newest[y]) if a['image'])
            self.assertIn('/assets/{}/thumbnail'.format(first), art['thumb'], y)
            self.assertIn('/fanart/{}'.format(first), art['fanart'])
        year = max(years)
        months = self.listing(lambda: plugin.timeline(self.client, year))
        self.assertTrue(months)
        for name, art in months.items():
            self.assertIn('/assets/', art['thumb'], name)

    def test_covers_are_kept_until_a_bucket_changes(self):
        calls = []
        real = self.client.timeline_bucket
        with mock.patch.object(self.client, 'timeline_bucket', lambda key: calls.append(key) or real(key)):
            buckets = self.client.timeline_buckets()
            plugin.timeline(self.client)
            fetched = len(calls)
            plugin.timeline(self.client)                                     # from the cache
            self.assertEqual(len(calls), fetched)
            kept = kodi.read_json(self.path)
            self.assertEqual(sorted(kept), sorted(set(b['timeBucket'] for b in buckets) & set(kept)))
            kept[calls[0]][0] += 1                                           # a photo arrived
            kodi.write_json(self.path, kept)
            plugin.timeline(self.client)
            self.assertEqual(calls[fetched:], [calls[0]])
        gone = dict(kept, **{'1999-01-01T00:00:00.000Z': [1, 'x']})          # a bucket no longer in the timeline
        kodi.write_json(self.path, gone)
        with mock.patch.object(self.client, 'timeline_buckets', lambda: buckets[:1]):
            plugin.timeline(self.client)
        self.assertNotIn('1999-01-01T00:00:00.000Z', kodi.read_json(self.path))

    def test_albums_fit_their_cover_to_the_screen(self):
        albums = self.listing(lambda: plugin.albums(self.client))
        self.assertTrue(albums)
        for name, art in albums.items():
            self.assertIn('/fanart/', art['fanart'], name)

    def test_countries_show_a_city_photo(self):
        countries = self.listing(lambda: plugin.places(self.client))
        self.assertGreater(len(countries), 1)
        for name, art in countries.items():
            self.assertIn('/assets/', art['thumb'], name)
        cities = self.listing(lambda: plugin.places(self.client, 'Australia'))
        self.assertIn(countries['Australia']['thumb'], [a['thumb'] for a in cities.values()])


def close(a, b):
    """Pixels equal but for JPEG rounding."""
    return max(abs(x - y) for x, y in zip(a, b)) <= 3


class NewSearch(unittest.TestCase):
    def ask(self, term, shown=kodi.ADDON_ID, window=None):
        xbmcgui.ANSWERS['input'] = [term]
        xbmc.BUILTINS.clear()
        with mock.patch.object(xbmc, 'getInfoLabel', return_value=shown), \
                mock.patch.object(kodi, 'read_json', return_value=[]), mock.patch.object(kodi, 'write_json'):
            plugin.new_search(window)
        return xbmc.BUILTINS

    def test_item_updates_the_window(self):
        self.assertEqual([b.split('(')[0] for b in self.ask('beach')], ['Container.Update'])
        self.assertIn('query=beach', xbmc.BUILTINS[0])

    def test_favourite_opens_the_window(self):
        self.assertEqual([b.split('(')[0] for b in self.ask('beach', '')], ['RunPlugin'])
        self.assertIn('window=pictures', xbmc.BUILTINS[0])
        self.assertEqual([b.split(',')[0] for b in self.ask('beach', '', 'pictures')], ['ActivateWindow(pictures'])

    def test_cancel_does_nothing(self):
        self.assertEqual(self.ask(''), [])


class Partners(NoProxy):
    """People who share their library: their own timeline, apart from yours."""

    def setUp(self):
        super().setUp()
        self.client = api.ImmichClient()

    def listing(self, call):
        del xbmcplugin.ITEMS[:]
        call()
        return [(li.label, url) for url, li, _ in xbmcplugin.ITEMS]

    def test_menu_offers_partners_when_someone_shares(self):
        with mock.patch.object(signin, 'is_signed_in', lambda: True), mock.patch.object(signin, 'check', lambda: True):
            urls = [u for _, u in self.listing(plugin.root)]
        self.assertTrue(any(u.endswith('action=partners') for u in urls))

    def test_no_partners_entry_without_one(self):
        with mock.patch.object(signin, 'is_signed_in', lambda: True), mock.patch.object(signin, 'check', lambda: True), \
                mock.patch.object(api.ImmichClient, 'partners', lambda self: []):
            urls = [u for _, u in self.listing(plugin.root)]
        self.assertFalse(any(u.endswith('action=partners') for u in urls))

    def test_partner_opens_their_timeline(self):
        found = self.listing(lambda: plugin.partners(self.client))
        self.assertEqual([label for label, _ in found], [mock_immich.PARTNER['name']])
        self.assertIn('user_id=' + mock_immich.PARTNER['id'], found[0][1])

    def follow(self, url):
        """Open a link as Kodi does: its (label, link, list item) rows."""
        params = dict(parse_qsl(url.split('?', 1)[1]))
        del xbmcplugin.ITEMS[:]
        plugin.browse(params['action'], params)
        return [(li.label, u, li) for u, li, _ in xbmcplugin.ITEMS]

    def assertTheirs(self, ids):
        self.assertTrue(ids)
        self.assertLessEqual(set(ids), {a['id'] for a in mock_immich.PARTNERS})

    def assertPlaysTheirs(self, *commands):
        for command in commands:
            params = dict(parse_qsl(command.split('?', 1)[1].rstrip(')')))
            self.assertTheirs([a['id'] for a in plugin.source_assets(self.client, params)])

    def test_everything_behind_a_partner_is_theirs(self):
        self.follow('?action=timeline')                                 # your own covers are there first
        years = self.follow(self.follow('?action=partners')[0][1])
        self.assertEqual([label for label, _, _ in years], ['2023', '2022'])
        months = self.follow(years[0][1])
        for _, _, li in years + months:
            self.assertTheirs([li.art['thumb'].split('/assets/')[1].split('/')[0]])
            self.assertPlaysTheirs(*(command for _, command in li.ctx))
        with mock.patch.object(plugin, 'page_size', lambda: 2):
            first = self.follow(months[0][1])
            second = self.follow(first[-1][1])
        self.assertEqual(first[-1][0], kodi.L(30011))                   # Next page
        for rows in (first[:-1], second):
            self.assertPlaysTheirs(rows[0][1])                          # Play slideshow
            self.assertTheirs([li.props['immich.id'] for _, _, li in rows if li.props.get('immich.id')])

    def test_covers_kept_apart_per_user(self):
        uid = mock_immich.PARTNER['id']
        plugin.timeline(self.client)
        plugin.timeline(self.client, user_id=uid)
        self.assertTrue(os.path.exists(os.path.join(kodi.PROFILE, 'covers-{}.json'.format(uid))))

    def test_the_readme_names_what_a_key_needs(self):
        with open(os.path.join(ROOT, 'README.md'), encoding='utf-8') as f:
            self.assertEqual(set(re.findall(r'`([a-z]+\.(?:read|view|download))`', f.read())), set(api.SCOPES))


class PhotoOrder(NoProxy):
    """Photos run oldest first unless the setting says newest first; search stays best match first."""

    SOURCES = [{'source': 'album', 'album_id': 'album-1'}, {'source': 'person', 'person_id': mock_immich.PEOPLE[0]['id']},
               {'source': 'favourites'}, {'source': 'place', 'city': 'Perth'}, {'source': 'memories', 'year': '2025'}]

    def setUp(self):
        super().setUp()
        self.client = api.ImmichClient()
        year = max(b['timeBucket'][:4] for b in self.client.timeline_buckets())
        self.month = next(b['timeBucket'] for b in self.client.timeline_buckets() if b['timeBucket'].startswith(year))
        self.sources = self.SOURCES + [{'source': 'year', 'year': year}, {'source': 'bucket', 'bucket': self.month}]

    def taken(self, params):
        return [a['taken'] for a in plugin.source_assets(self.client, params)]

    def months(self, year):
        del xbmcplugin.ITEMS[:]
        plugin.timeline(self.client, year)
        return [dict(parse_qsl(url.split('?')[1]))['bucket'] for url, _, _ in xbmcplugin.ITEMS]

    def test_oldest_first(self):
        for params in self.sources:
            found = self.taken(params)
            self.assertGreater(len(found), 1, params)
            self.assertEqual(found, sorted(found), params)
        months = self.months(self.month[:4])
        self.assertEqual(months, sorted(months))

    def test_newest_first(self):
        with mock.patch.dict(xbmcaddon.SETTINGS, {'photo_order': '1'}):
            for params in self.sources:
                found = self.taken(params)
                self.assertEqual(found, sorted(found, reverse=True), params)
            months = self.months(self.month[:4])
            self.assertEqual(months, sorted(months, reverse=True))

    def test_listings_match_slideshows(self):
        for action, params in (('bucket', {'bucket': self.month}), ('album', {'album_id': 'album-1'})):
            del xbmcplugin.ITEMS[:]
            getattr(plugin, action)(self.client, params)
            listed = [dict(parse_qsl(li.ctx[0][1].split('?')[1].rstrip(')')))['start'] for _, li, _ in xbmcplugin.ITEMS
                      if li.ctx and 'start=' in li.ctx[0][1]]
            played = [a['id'] for a in plugin.source_assets(self.client, dict(params, source=action))]
            self.assertEqual(listed, played, action)

    def test_memories_newest_year_first(self):
        years = [y for y, _ in plugin.today_memories(self.client)]
        self.assertEqual(years, sorted(years, reverse=True))


class Shape(unittest.TestCase):
    def test_size_as_shown_not_as_stored(self):
        turned = {'exifImageWidth': 4080, 'exifImageHeight': 3072, 'orientation': '6'}
        a = api.from_asset({'id': 'a', 'width': 3072, 'height': 4080, 'exifInfo': turned})
        self.assertEqual((a['width'], a['height'], a['ratio']), (3072, 4080, 3072 / 4080))


class Search(NoProxy):
    def setUp(self):
        super().setUp()
        self.client = api.ImmichClient()

    def test_trashed_photos_left_out(self):
        gone = mock_immich.TRASHED['id']
        for found in (self.client.search(), self.client.random(1000), self.client.smart_page('beach', size=1000)[0]):
            self.assertTrue(found)
            self.assertNotIn(gone, [a['id'] for a in found])

    def test_every_page_once_in_order(self):
        with mock.patch.object(api.ImmichClient.search_page, '__defaults__', (None, 50, 'desc', False)):
            found = [a['id'] for a in self.client.search()]
        self.assertEqual(found, [a['id'] for a in mock_immich.ASSETS])

    def test_slideshow_reaches_the_search_page_a_photo_was_on(self):
        with mock.patch.object(plugin, 'SEARCH_PAGE', 20):
            del xbmcplugin.ITEMS[:]
            plugin.search(self.client, {'action': 'search', 'query': 'beach'})
            for _ in range(2):                                              # Next page, twice
                more = dict(parse_qsl(xbmcplugin.ITEMS[-1][0].split('?')[1]))
                del xbmcplugin.ITEMS[:]
                plugin.search(self.client, more)
            picked = next(li.props['immich.id'] for _, li, _ in xbmcplugin.ITEMS if li.props.get('immich.id'))
            source = dict(parse_qsl(xbmcplugin.ITEMS[0][0].split('?')[1]))  # Play slideshow
            self.assertEqual(source['upto'], '3')
            self.assertIn(picked, [a['id'] for a in plugin.source_assets(self.client, source)])


class Browse(NoProxy):
    """Videos, tags, folders and the archive."""

    def setUp(self):
        super().setUp()
        self.client = api.ImmichClient()

    def listing(self, call, **params):
        """(label, parameters) of the folders, ids of the photos, whether a slideshow is offered."""
        del xbmcplugin.ITEMS[:]
        call(self.client, params)
        rows = [(li, dict(parse_qsl(url.partition('?')[2])), is_folder) for url, li, is_folder in xbmcplugin.ITEMS]
        return ([(li.label, p) for li, p, is_folder in rows if is_folder],
                [li.props['immich.id'] for li, _, _ in rows if li.props.get('immich.id')],
                any(li.label == kodi.L(30004) for li, _, _ in rows))

    def menu(self, tags=api.ImmichClient.tags, **refused):
        del xbmcplugin.ITEMS[:]
        with mock.patch.object(signin, 'is_signed_in', lambda: True), mock.patch.object(signin, 'check', lambda: True), \
                mock.patch.multiple(api.ImmichClient, tags=tags, **refused):
            plugin.root()
        return [li.label for _, li, _ in xbmcplugin.ITEMS]

    def test_menu_has_them_when_there_is_something(self):
        found = self.menu()
        self.assertEqual(found[found.index('Albums') + 1:found.index('Search')], ['Partners', 'Videos', 'Tags', 'Folders', 'Archive'])

    def test_menu_leaves_out_what_the_key_may_not_read(self):
        def refuse(client):
            raise api.AuthError('Missing required permission', 403)
        found = self.menu(tags=refuse, folder_paths=refuse, partners=refuse)
        self.assertNotIn('Partners', found)
        self.assertNotIn('Tags', found)
        self.assertNotIn('Folders', found)
        self.assertIn('Archive', found)

    def test_videos_play_as_a_slideshow_only_with_videos_on(self):
        call = lambda client, params: plugin.searched(client, params, {'source': 'videos'}, type='VIDEO', visibility='timeline')
        videos = [a['id'] for a in mock_immich.ASSETS[::-1] if a['video']]
        self.assertEqual(self.listing(call), ([], videos, True))
        self.assertTrue(all(li.ctx for _, li, _ in xbmcplugin.ITEMS if li.props.get('immich.id')))
        with mock.patch.dict(xbmcaddon.SETTINGS, {'videos': 'false'}):
            self.assertEqual(self.listing(call), ([], videos, False))
            self.assertFalse(any(li.ctx for _, li, _ in xbmcplugin.ITEMS))

    def test_tags_nest(self):
        trips, japan, birds = mock_immich.TAGS
        folders, photos, _ = self.listing(plugin.tags)
        self.assertEqual(([label for label, _ in folders], photos), (['birds', 'Trips'], []))
        folders, photos, slideshow = self.listing(plugin.tags, **folders[1][1])
        self.assertEqual(([label for label, _ in folders], slideshow), (['Japan'], True))
        self.assertEqual(photos, [a['id'] for a in trips['members'][::-1]])
        with mock.patch.dict(xbmcaddon.SETTINGS, {'page_size': '100'}), \
                mock.patch.dict(trips, members=mock_immich.ASSETS[:130]):
            folders, photos, _ = self.listing(plugin.tags, action='tags', tag_id=trips['id'])
            self.assertEqual([label for label, _ in folders], ['Japan', 'Next page'])
            folders, photos, _ = self.listing(plugin.tags, **folders[1][1])
            self.assertEqual((folders, len(photos)), ([], 30))              # the tags inside aren't listed again

    def test_folders_skip_to_where_they_branch(self):
        folders, photos, _ = self.listing(plugin.folders)
        years = sorted({a['taken'].strftime('%Y') for a in mock_immich.ASSETS})
        self.assertEqual(([label for label, _ in folders], photos), (years, []))    # not data, library, admin, nor upload
        folders, photos, _ = self.listing(plugin.folders, **folders[-1][1])
        self.assertEqual((folders[-1][0], photos), ('09', []))
        folders, photos, slideshow = self.listing(plugin.folders, **folders[-1][1])
        self.assertEqual((folders, slideshow), ([], True))
        self.assertEqual(photos, [a['id'] for a in mock_immich.ASSETS[::-1]
                                  if mock_immich.folder_of(a) == '/data/library/admin/2026/09'])

    def test_a_chain_of_folders_is_one_step(self):
        paths = ['/mnt/nas/photos/2024', '/mnt/nas/photos/2025', '/data/library/admin/2026', 'upload/old']
        with mock.patch.object(self.client, 'folder_paths', lambda: paths):
            self.assertEqual([label for label, _ in self.listing(plugin.folders)[0]], ['data/library/admin/2026', 'mnt/nas/photos'])
        with mock.patch.object(self.client, 'folder_paths', lambda: []):
            self.assertEqual(self.listing(plugin.folders), ([], [], False))

    def test_folder_slideshow_takes_the_folders_inside_but_no_lookalikes(self):
        made = [{'id': i, 'type': 'IMAGE', 'originalPath': '/data/{}/a.jpg'.format(p)}
                for i, p in (('1', 'Trips/2024'), ('2', 'trips/2024'), ('3', 'Trips'))]
        with mock.patch.object(self.client, 'post', lambda path, body: {'assets': {'items': made, 'nextCursor': None}}):
            found = plugin.source_assets(self.client, {'source': 'folder', 'path': '/data/Trips'})
        self.assertEqual([a['id'] for a in found], ['1', '3'])

    def test_archive_only_in_its_own_menu(self):
        archived = [a['id'] for a in mock_immich.ARCHIVED]
        self.assertEqual([a['id'] for a in plugin.source_assets(self.client, {'source': 'archive'})], archived)
        for kind in ('favourites', 'random', 'videos'):
            self.assertFalse(set(archived) & {a['id'] for a in plugin.source_assets(self.client, {'source': kind})}, kind)

    def test_partners_keep_their_archive_and_favourites(self):
        partners = {a['id'] for a in mock_immich.PARTNERS}
        for kind, mine in (('archive', mock_immich.ARCHIVED), ('favourites', mock_immich.FAVOURITES)):
            call = lambda client, params: plugin.browse(kind, params)
            with mock.patch.object(plugin, 'page_size', lambda: 2), mock.patch.object(plugin, 'newest_first', lambda: True):
                seen, folders = [], [(None, {'action': kind})]
                while folders:
                    folders, photos, slideshow = self.listing(call, **folders[0][1])
                    self.assertTrue(photos and slideshow, kind)
                    seen += photos
            self.assertEqual(seen, [a['id'] for a in mine], kind)
            self.assertEqual([a['id'] for a in plugin.source_assets(self.client, {'source': kind})], seen[::-1])
            self.assertFalse(partners & set(seen))
        with mock.patch.object(mock_immich, 'ARCHIVED', []):
            self.assertNotIn('Archive', self.menu())

    def test_next_page_keeps_the_order_it_was_made_for(self):
        call = lambda client, params: plugin.browse('videos', params)
        with mock.patch.object(plugin, 'page_size', lambda: 5):
            first, photos, _ = self.listing(call, action='videos')
            with mock.patch.object(plugin, 'newest_first', lambda: True):
                self.assertEqual(self.listing(call, **first[0][1])[1],
                                 [a['id'] for a in mock_immich.ASSETS[::-1] if a['video']][5:10])

    def test_every_menu_opens(self):
        for action in ('videos', 'tags', 'folders', 'archive'):
            del xbmcplugin.ITEMS[:]
            xbmcplugin.META.clear()
            with mock.patch.object(plugin, 'HANDLE', 1):
                plugin.dispatch(action, {'action': action})
            self.assertTrue(xbmcplugin.ITEMS and xbmcplugin.META['end'], action)


class KodiViewer(NoProxy):
    def listed(self, viewer='false', hires=None, perms=('all',)):
        client = api.ImmichClient()
        del xbmcplugin.ITEMS[:]
        with mock.patch.dict(xbmcaddon.SETTINGS, {'viewer': viewer, **({} if hires is None else {'full_resolution': hires})}), \
                mock.patch.object(client, 'key_info', lambda: {'permissions': list(perms)}):
            plugin.album(client, {'album_id': 'album-1'})
        return [url for url, li, _ in xbmcplugin.ITEMS if '/thumbnail' in url]

    def test_full_resolution_follows_the_setting(self):
        self.assertTrue(self.listed())
        self.assertTrue(all('size=fullsize' in url for url in self.listed()))             # on by default
        self.assertTrue(all('size=preview' in url for url in self.listed(hires='false')))

    def test_photos_named_as_jpegs(self):
        for hires in ('true', 'false'):                 # or Kodi skips the gain map
            self.assertTrue(all('/thumbnail.jpg?' in url for url in self.listed(hires=hires)))

    def test_thumbnails_are_previews(self):
        for viewer in ('false', 'true'):
            self.listed(viewer=viewer)
            art = [li.art for _, li, _ in xbmcplugin.ITEMS if li.props.get('immich.id')]
            with self.subTest(viewer=viewer):
                self.assertTrue(art and all('/thumbnail?size=preview' in a['thumb'] for a in art), art[:1])

    def test_backdrops_are_previews(self):
        self.listed()                                   # or skins load each original
        art = [li.art for url, li, _ in xbmcplugin.ITEMS if '/thumbnail' in url]
        self.assertTrue(art and all('/thumbnail?size=preview' in a['fanart'] for a in art), art[:1])

    def test_needs_the_download_permission(self):
        self.assertTrue(all('size=preview' in url for url in self.listed(perms=['asset.read'])))

    def test_own_viewer_opens_through_the_addon(self):
        self.assertEqual(self.listed(viewer='true'), [])


@unittest.skipUnless(PIL, 'needs PIL')
class Backdrop(unittest.TestCase):
    def photo(self, w, h, mode='RGB', icc=None):
        from PIL import Image
        im = Image.new(mode, (w, h), (200, 60, 60) if mode == 'RGB' else 128)
        im.paste((20, 220, 20) if mode == 'RGB' else 0, (0, 0, w // 2, h // 2))   # a sharp corner to find again
        out = io.BytesIO(); im.save(out, 'PNG', icc_profile=icc)
        return im, out.getvalue()

    def test_tall_photo_sits_whole_on_a_blurred_copy(self):
        from PIL import Image
        im, data = self.photo(600, 900)
        out = Image.open(io.BytesIO(backdrop.compose(data)))
        self.assertEqual(out.size, (1600, 900))                            # 16:9 at the photo's own height
        self.assertEqual(close(out.getpixel((500 + 10, 10)), (20, 220, 20)), True)   # the photo, as it was, centred
        self.assertEqual(close(out.getpixel((500 + 590, 890)), (200, 60, 60)), True)
        edge = out.crop((0, 0, 400, 900)).convert('L')
        self.assertLess(sum(edge.tobytes()) / (400 * 900), 100)           # the copy beside it is dimmed
        self.assertGreater(edge.getextrema()[0], 0)                       # and is a picture, not black

    def test_wide_panorama_gets_a_taller_canvas(self):
        from PIL import Image
        im, data = self.photo(1200, 300)
        out = Image.open(io.BytesIO(backdrop.compose(data)))
        self.assertEqual(out.size, (1200, 675))
        self.assertEqual(close(out.getpixel((10, 187 + 10)), (20, 220, 20)), True)

    def test_colour_profile_is_kept_for_kodi(self):
        from PIL import Image
        _, data = self.photo(600, 900, icc=b'a P3 profile')
        self.assertEqual(Image.open(io.BytesIO(backdrop.compose(data))).info.get('icc_profile'), b'a P3 profile')
        _, data = self.photo(600, 900, 'L', icc=b'a gray profile')       # wrong for the RGB fanart
        self.assertNotIn('icc_profile', Image.open(io.BytesIO(backdrop.compose(data))).info)

    def test_a_screen_shaped_photo_is_left_alone(self):
        _, data = self.photo(1440, 810)
        self.assertIs(backdrop.compose(data), data)
        _, data = self.photo(1440, 1080)                                   # 4:3: too far from 16:9
        self.assertIsNot(backdrop.compose(data), data)

    def test_without_pil_the_photo_is_used(self):
        _, data = self.photo(600, 900)
        with mock.patch.dict(sys.modules, {'PIL': None}):
            self.assertIs(backdrop.compose(data), data)


class Loading(NoProxy):
    def setUp(self):
        super().setUp()
        xbmcgui.Window(10000).clearProperty(proxy.FAILED)

    def viewer(self):
        window = make_viewer(api.ImmichClient().search_page(size=5)[0])
        window.getControl = lambda i: Recorder()
        with mock.patch.object(kodi, 'setting_bool', lambda k: k == 'full_resolution'), \
                mock.patch.object(window.client, 'key_info', lambda: {'permissions': ['all']}):
            window.setup()
        return window

    def announce(self, token, at):
        xbmcgui.Window(10000).setProperty(proxy.DONE, f'{token}@{at}')

    def test_next_photo_waited_for(self):
        window = self.viewer()
        self.announce('', 0)
        window.prepare(1, 1)
        token = f"{window.assets[1]['id']}:fullsize"
        now = time.time()
        self.assertFalse(window.ready(1, now))
        self.announce(token, now)
        self.assertFalse(window.ready(1, now))      # Kodi may still be decoding it
        self.assertTrue(window.ready(1, now + viewer.DECODE_WAIT))

    def test_old_announcement_ignored(self):
        window = self.viewer()
        token = f"{window.assets[1]['id']}:fullsize"
        self.announce(token, time.time() - 60)
        window.prepare(1, 1)
        self.assertFalse(window.ready(1, time.time()))

    def test_gives_up_waiting(self):
        window = self.viewer()
        self.announce('', 0)
        window.prepare(1, 1)
        self.assertTrue(window.ready(1, time.time() + viewer.LOAD_WAIT + 1))

    def test_a_slow_photo_is_waited_for(self):
        window = self.viewer()
        self.announce('', 0)
        window.prepare(1, 1)
        name = f"{window.assets[1]['id']}:fullsize"
        with mock.patch.object(proxy, 'sending', return_value=[name]):
            self.assertFalse(window.ready(1, time.time() + 600))

    def test_the_screensaver_has_its_own_time(self):
        for screensaver, stay in ((False, 5), (True, 15)):
            window = make_viewer(api.ImmichClient().search_page(size=5)[0], screensaver=screensaver)
            window.getControl = lambda i: Recorder()
            with mock.patch.object(kodi, 'setting_int', {'slide_time': 5, 'screensaver_time': 15, 'zoom': 105}.get):
                window.setup()
            self.assertEqual(window.stay, stay)

    def test_slideshow_holds_until_loaded(self):
        window = self.viewer()
        self.announce('', 0)
        shown = []
        window.display = lambda index, fade=None: (shown.append(index), setattr(window, 'shown', 0),
                                                   setattr(window, 'next_at', 1), setattr(window, 'preload_at', None))
        ticks = []

        class Ticking(xbmc.Monitor):
            def waitForAbort(self, t=0):
                ticks.append(t)
                if len(ticks) == 5:
                    window.actions.append(10)       # close
                return False

        window.monitor = Ticking()
        window.prepared[1] = (1, True)
        window.waiting[1] = (f"{window.assets[1]['id']}:fullsize", time.time())
        with mock.patch.object(window, 'setup', lambda: None), mock.patch.object(window, 'prepare', lambda *a: None):
            window.run()
        self.assertEqual(shown, [0])                # the first photo only: the next never arrived

    def fail(self, name, why):
        xbmcgui.Window(10000).setProperty(proxy.FAILED, f'{name}@{time.time()}:{why}')

    def failing(self, window, index, why, now=None):
        window.prepare(index, 1)
        self.fail(window.waiting[1][0], why)
        window.check_failed(now or time.time())

    def test_tried_again_while_immich_is_away(self):
        window = self.viewer()
        self.announce('', 0)
        window.shown = 0
        now = time.time()
        self.failing(window, 1, 'away', now)
        self.assertEqual((window.resume, window.preload_at, window.prepared, window.tries),
                         (1, now + viewer.RETRY, {}, {}))
        self.assertEqual(window.upcoming(), 1)

    def test_left_behind_by_why_it_failed(self):
        for why, tries in viewer.TRIES.items():
            with self.subTest(why=why):
                window = self.viewer()
                window.shown = 0
                for k in range(tries):
                    self.assertNotEqual(window.resume, 2)
                    self.failing(window, 1, why)
                self.assertEqual(window.resume, 2)

    def test_leaving_many_behind_is_paced(self):
        window = self.viewer()
        window.shown = 0
        now = time.time()
        self.failing(window, 1, 'gone', now)
        self.assertEqual((window.resume, window.preload_at), (2, now))
        self.failing(window, 2, 'gone', now)
        self.assertEqual((window.resume, window.preload_at), (3, now + viewer.RETRY))

    def test_kept_photos_take_turns(self):
        window = self.viewer()
        ids = [a['id'] for a in window.assets]
        xbmcgui.Window(10000).setProperty(proxy.DONE, ' '.join(f'{ids[k]}:fullsize@{k}' for k in range(4)) +
                                          f' {ids[4]}:thumbnail@9')
        window.index = 3
        shown = []
        window.display = lambda index, fade=None: shown.append(index)
        window.show_kept()
        self.assertEqual(shown, [0])                # the one shown longest ago, not the one on screen
        self.announce('', 0)
        window.show_kept()
        self.assertEqual(shown, [0])                # nothing kept: the photo on screen stays
        self.assertGreater(window.next_at, time.time())

    def test_says_so_once_immich_is_away_a_minute(self):
        window = self.viewer()
        window.shown = 0
        del xbmcgui.LOG[:]
        now = time.time()
        for t in (0, viewer.AWAY_NOTICE - 1, viewer.AWAY_NOTICE, viewer.AWAY_NOTICE + viewer.RETRY):
            self.failing(window, 1, 'away', now + t)
        self.assertEqual([e for e in xbmcgui.LOG if e[0] == 'notify'], [('notify', kodi.L(30703))])

    def test_slideshow_steps_back_while_the_next_fails(self):
        window = self.viewer()
        self.announce('', 0)
        shown = []
        window.display = lambda index, fade=None: (shown.append(index), setattr(window, 'shown', 0),
                                                   setattr(window, 'next_at', 1), setattr(window, 'preload_at', None))
        window.show_kept = lambda: (shown.append('kept'), setattr(window, 'next_at', None))
        ticks = []

        class Ticking(xbmc.Monitor):
            def waitForAbort(self, t=0):
                ticks.append(t)
                if len(ticks) == 5:
                    window.actions.append(10)       # close
                return False

        window.monitor = Ticking()
        name = f"{window.assets[1]['id']}:fullsize"
        window.prepared[1] = (1, True)
        window.waiting[1] = (name, time.time())
        self.fail(name, 'away')
        with mock.patch.object(window, 'setup', lambda: None), mock.patch.object(window, 'prepare', lambda *a: None):
            window.run()
        self.assertEqual((shown, window.resume), ([0, 'kept'], 1))

    def test_details_fetched_ahead(self):
        window = self.viewer()
        for a in window.assets:
            a['mime'] = None                        # as memories and timeline months come
        window.display(0)
        if window.ahead:
            window.ahead.join(10)
        self.assertEqual({a['id'] for a in window.assets[1:4]} - set(window.raws), set())

    def test_only_avif_originals_fall_back(self):
        window = self.viewer()
        jpeg = dict(window.assets[1], image=True, mime='image/jpeg')     # rotated ones too: Kodi turns them upright
        avif = dict(window.assets[2], image=True, mime='image/avif')
        self.assertEqual((window.photo_size(jpeg), window.photo_size(avif)), ('fullsize', 'preview'))


class MovingPhotos(NoProxy):
    """A photo stepped to by hand plays its Immich clip once; a running slideshow shows stills."""
    def viewer(self, playing=False, motion=True):
        assets = api.ImmichClient().search_page(size=2)[0]
        for a in assets:
            a['image'] = True
        assets[0]['live'] = 'clip-0'
        window = make_viewer(assets)
        window.playing = playing
        window.getControl = lambda i: Recorder()
        with mock.patch.object(kodi, 'setting_bool', lambda k: motion and k == 'motion'):
            window.setup()
            window.display(0)
        return window

    def test_stepped_to_photo_plays_its_clip(self):
        window = self.viewer()
        self.assertEqual((window.video['id'], window.video['at']), ('clip-0', window.preload_at))
        window.display(1)
        self.assertIsNone(window.video)                     # a still photo stays still

    def test_slideshow_shows_stills(self):
        self.assertIsNone(self.viewer(playing=True).video)

    def test_clips_off_shows_stills(self):
        self.assertIsNone(self.viewer(motion=False).video)

    def test_clips_are_off_by_default(self):
        self.assertEqual(xbmcaddon.SETTINGS['motion'], 'false')

    def test_clip_plays_slowed_through_the_proxy(self):
        window = self.viewer()
        played = []
        window.player.play = lambda url, li: played.append(url)
        window.play_video()
        self.assertEqual(played, [items.video_path('clip-0', 'clip')])

    def test_clip_shows_once_a_frame_is_up_then_leaves_the_photo(self):
        window = self.viewer()
        shown = []
        window.display = lambda *a, **k: shown.append(a)
        window.play_video()
        window.player = Clip(0.0, 3.0)                      # opened, no frame yet
        window.poll_video()
        self.assertEqual((window.getProperty('immich.video'), window.video_window.calls[-1][0]), ('', 'setHeight'))
        window.player = Clip(0.04, 3.0)
        window.poll_video()
        self.assertEqual(window.getProperty('immich.video'), 'true')
        (fade,) = window.video_window.last()
        self.assertEqual((fade['effect'], fade['start'], fade['end']), ('fade', '0', '100'))
        window.player = xbmc.Player()                       # the clip has ended
        window.poll_video()
        self.assertEqual((window.video, shown, window.getProperty('immich.status')), (None, [], kodi.L(30700)))

    def test_clip_fades_back_to_the_photo_before_it_ends(self):
        window = self.viewer()
        window.play_video()
        window.player = Clip(0.5, 3.0)
        window.poll_video()
        window.player = Clip(2.7, 3.0)
        window.poll_video()
        (fade,) = window.video_window.last()
        self.assertEqual((fade['start'], fade['end']), ('100', '0'))

    def test_clip_sits_over_its_photo(self):
        window = self.viewer()
        window.assets[0]['ratio'] = 0.75                    # a portrait photo, fitted on its backdrop
        window.main = window.layers[window.shown][3]
        window.play_video()
        self.assertEqual(window.video_window.calls[-3:], [('setPosition', 555, 0), ('setWidth', 810), ('setHeight', 1080)])

    def test_play_stops_the_clip_and_resumes(self):
        window = self.viewer()
        window.video['at'] = None                           # started
        window.player = Video()
        xbmc.BUILTINS.clear()
        window.handle(12)
        self.assertEqual((window.video, window.playing, xbmc.BUILTINS), (None, True, [viewer.STOP]))


class TextureCache(NoProxy):
    """Photos load with setImage(url, False), so Kodi keeps no cached copy to drop."""
    def fake(self, textures):
        calls = []

        def jsonrpc(method, **params):
            calls.append((method, params))
            if method == 'Textures.GetTextures':
                want = params['filter']
                return {'textures': [t for t in textures if want['operator'] == 'is' and t['url'] == want['value']
                                     or want['operator'] == 'contains' and want['value'] in t['url']]}
            return 'OK'
        return calls, jsonrpc

    def test_preview_without_the_download_permission(self):
        window = make_viewer(api.ImmichClient().search_page(size=2)[0])
        window.getControl = lambda i: Recorder()
        for perms, size in ((['asset.read'], 'preview'), (['all'], 'fullsize')):
            del xbmcgui.LOG[:]
            with self.subTest(perms=perms), mock.patch.object(window.client, 'key_info', lambda: {'permissions': perms}):
                window.setup()
                self.assertEqual((window.size, xbmcgui.LOG), (size, []))        # nothing said: nobody asked for it

    def test_photo_skips_the_cache(self):
        window = make_viewer(api.ImmichClient().search_page(size=2)[0])
        log = []

        class Logged(Recorder):
            def __getattr__(self, name):
                return lambda *a, **k: log.append((name,) + a)

        window.getControl = lambda i: Logged()
        with mock.patch.object(kodi, 'setting_bool', lambda k: False):
            window.setup()
        url = window.client.photo_url(window.assets[0]['id'], 'preview')
        calls, jsonrpc = self.fake([{'textureid': 7, 'url': url}])
        with mock.patch.object(kodi, 'jsonrpc', side_effect=jsonrpc):
            window.prepare(0, 0)
        self.assertIn(('setImage', url, False), log)
        self.assertEqual(calls, [])

    def test_service_start_drops_cached_originals(self):
        base = 'http://127.0.0.1:52283/api/assets/{}/thumbnail?size={}'
        textures = [{'textureid': 1, 'url': base.format('a', 'fullsize')},
                    {'textureid': 2, 'url': base.format('b', 'preview')},
                    {'textureid': 3, 'url': base.format('c', 'thumbnail')},
                    {'textureid': 4, 'url': 'http://elsewhere/api/assets/d/thumbnail?size=fullsize'}]
        calls, jsonrpc = self.fake(textures)
        with mock.patch.object(kodi, 'jsonrpc', side_effect=jsonrpc), \
                mock.patch.object(proxy, 'address', lambda: 'http://127.0.0.1:52283'):
            proxy.forget_cached_photos()
        self.assertEqual([p['textureid'] for m, p in calls if m == 'Textures.RemoveTexture'], [1])


class Skin(unittest.TestCase):
    def test_photos_keep_subpixel_positions(self):
        import xml.etree.ElementTree as ET
        root = ET.parse(os.path.join(ROOT, 'resources', 'skins', 'default', '1080i', 'script-immich-viewer.xml'))
        photos = {c.get('id'): c.find('texture') for c in root.iter('control') if c.get('id') in ('102', '103', '202', '203')}
        self.assertEqual({i: t is not None and t.get('subpixel') for i, t in photos.items()},
                         {'102': 'true', '103': 'true', '202': 'true', '203': 'true'})

    def test_photo_edges_feathered(self):
        import xml.etree.ElementTree as ET
        skin = os.path.join(ROOT, 'resources', 'skins', 'default')
        root = ET.parse(os.path.join(skin, '1080i', 'script-immich-viewer.xml'))
        masks = {c.get('id'): c.find('texture').get('diffuse') for c in root.iter('control')
                 if c.get('id') in ('102', '103', '202', '203') and c.find('texture') is not None}
        self.assertEqual(masks, dict.fromkeys(('102', '103', '202', '203'), 'edge.png'))
        alpha = png_alpha(os.path.join(skin, 'media', 'edge.png'))
        n = len(alpha)
        self.assertEqual([alpha[y][x] for x, y in ((0, 0), (n // 2, 0), (n - 1, n // 2), (1, 1), (n // 2, n // 2))],
                         [0, 0, 0, 255, 255])


class Screensaver(NoProxy):
    def test_addon_declares_screensaver(self):
        import xml.etree.ElementTree as ET
        points = {e.get('point'): e.get('library') for e in ET.parse(os.path.join(ROOT, 'addon.xml')).iter('extension')}
        self.assertEqual(points.get('xbmc.ui.screensaver'), 'screensaver.py')
        self.assertTrue(os.path.exists(os.path.join(ROOT, 'screensaver.py')))

    def run_screensaver(self, source, found, query='', albums='', ordered=True, start=0, refills=0):
        from resources.lib import screensaver
        shown, self.asked = [], []

        def play(client, assets, **kw):             # and the batches the viewer asks for as it runs low
            shown.append((assets, kw))
            shown.extend((kw['more'](), kw) for _ in range(refills))

        def source_assets(client, params):
            self.asked.append(params)
            if params['source'] == 'album' and params['album_id'] == 'gone':
                raise api.ApiError('album not found')
            return found.get(params.get('album_id') or params['source'], [])
        with mock.patch.object(kodi, 'setting_int', lambda k: source if k == 'screensaver_source' else 0), \
                mock.patch.object(kodi, 'setting', lambda k, setting=kodi.setting: {'screensaver_query': query,
                                                                                    'screensaver_albums': albums}.get(k) or setting(k)), \
                mock.patch.object(kodi, 'setting_bool', lambda k, setting=kodi.setting_bool:
                                  not ordered if k == 'screensaver_shuffle' else setting(k)), \
                mock.patch.object(plugin, 'source_assets', source_assets), \
                mock.patch.object(screensaver.random, 'shuffle', list.reverse), \
                mock.patch.object(screensaver.random, 'randrange', lambda n: start % n), \
                mock.patch.object(viewer, 'play', play):
            screensaver.run()
        return shown

    def test_shows_photos_only_as_a_screensaver(self):
        found = {'memories': [{'id': 'p', 'image': True}, {'id': 'v', 'image': False}]}
        shown = self.run_screensaver(0, found)
        (assets, kw), = shown
        self.assertEqual(([a['id'] for a in assets], kw.get('screensaver')), (['p'], True))

    def test_falls_back_to_random(self):
        shown = self.run_screensaver(0, {'random': [{'id': 'r', 'image': True}]})
        (assets, kw), = shown
        self.assertEqual([a['id'] for a in assets], ['r'])
        self.assertIsNotNone(kw.get('more'))

    def test_smart_search(self):
        shown = self.run_screensaver(3, {'search': [{'id': 's', 'image': True}]}, query='beach at sunset')
        (assets, kw), = shown
        self.assertEqual(([a['id'] for a in assets], self.asked[0].get('query')), (['s'], 'beach at sunset'))
        self.assertIsNone(kw.get('more'))

    def test_blank_search_falls_back_to_random(self):
        shown = self.run_screensaver(3, {'search': [{'id': 's', 'image': True}], 'random': [{'id': 'r', 'image': True}]})
        (assets, _), = shown
        self.assertEqual([a['id'] for a in assets], ['r'])

    def test_albums(self):
        found = {'a1': [{'id': 'x', 'image': True}, {'id': 'y', 'image': True}], 'a2': [{'id': 'y', 'image': True}]}
        shown = self.run_screensaver(4, found, albums='a1,gone,a2')
        (assets, kw), = shown
        self.assertEqual(sorted(a['id'] for a in assets), ['x', 'y'])
        self.assertIsNone(kw.get('more'))

    def test_albums_in_order(self):
        found = {'album-1': [{'id': 'h1', 'image': True}, {'id': 'h2', 'image': True}],
                 'album-2': [{'id': 'g1', 'image': True}, {'id': 'g2', 'image': True}]}
        (assets, _), = self.run_screensaver(4, found, albums='album-1,album-2')
        self.assertEqual([a['id'] for a in assets], ['g1', 'g2', 'h1', 'h2'])     # Garden is the older album
        with mock.patch.object(plugin, 'newest_first', return_value=True):
            (assets, _), = self.run_screensaver(4, found, albums='album-1,album-2')
        self.assertEqual([a['id'] for a in assets], ['h1', 'h2', 'g1', 'g2'])
        (assets, _), = self.run_screensaver(4, found, albums='album-1,album-2', ordered=False)
        self.assertEqual([a['id'] for a in assets], ['g2', 'g1', 'h2', 'h1'])     # shuffled (reversed here)

    def test_albums_in_order_start_from_a_random_one(self):
        found = {'album-1': [{'id': 'h1', 'image': True}, {'id': 'h2', 'image': True}],
                 'album-2': [{'id': 'g1', 'image': True}, {'id': 'g2', 'image': True}]}
        (assets, _), = self.run_screensaver(4, found, albums='album-1,album-2', start=1)
        self.assertEqual([a['id'] for a in assets], ['h1', 'h2', 'g1', 'g2'])     # the newer album, then round

    def test_in_order_is_for_albums_only(self):
        found = {'favourites': [{'id': 'a', 'image': True}, {'id': 'b', 'image': True}]}
        (assets, _), = self.run_screensaver(2, found)
        self.assertEqual([a['id'] for a in assets], ['b', 'a'])

    def test_no_albums_falls_back_to_random(self):
        shown = self.run_screensaver(4, {'random': [{'id': 'r', 'image': True}]})
        (assets, _), = shown
        self.assertEqual([a['id'] for a in assets], ['r'])

    def test_random_album(self):
        found = {'album-1': [{'id': 'h', 'image': True}], 'album-2': [{'id': 'v', 'image': False}]}
        for _ in range(4):
            shown = self.run_screensaver(5, found)
            (assets, _), = shown
            self.assertEqual([a['id'] for a in assets], ['h'])     # skips videos-only and empty albums

    def test_random_album_moves_on_to_another(self):
        found = {'album-1': [{'id': 'h1', 'image': True}, {'id': 'h2', 'image': True}],
                 'album-2': [{'id': 'g1', 'image': True}]}
        shown = self.run_screensaver(5, found, refills=3)
        self.assertEqual([[a['id'] for a in assets] for assets, _ in shown], [['g1'], ['h1', 'h2'], ['g1'], ['h1', 'h2']])
        found['album-2'] = [{'id': 'v', 'image': False}]                      # no other album with photos
        shown = self.run_screensaver(5, found, refills=1)
        self.assertEqual([[a['id'] for a in assets] for assets, _ in shown], [['h1', 'h2'], []])

    def test_choose_albums(self):
        xbmcgui.ANSWERS['multiselect'][:] = [[0, 1]]
        with mock.patch.dict(xbmcaddon.SETTINGS, {'screensaver_albums': 'album-2'}):
            plugin.screensaver_albums(api.ImmichClient())
            _, _, rows, preselect = xbmcgui.LOG[-1]
            self.assertEqual(([li.label for li in rows], preselect), (['Garden', 'Holidays'], [0]))
            self.assertEqual((kodi.setting('screensaver_albums'), kodi.setting('screensaver_album_names')),
                             ('album-2,album-1', 'Garden, Holidays'))
            plugin.screensaver_albums(api.ImmichClient())   # cancelled
            self.assertEqual(kodi.setting('screensaver_albums'), 'album-2,album-1')

    def test_viewer_as_screensaver(self):
        window = make_viewer([])
        window.screensaver = True
        window.getControl = lambda i: Recorder()
        for on in ('kenburns', 'screensaver_kenburns'):     # pan and zoom has its own setting
            with mock.patch.object(kodi, 'setting_bool', lambda k: k == on):
                window.setup()
            self.assertEqual(window.kenburns, on == 'screensaver_kenburns')
        window.handle(2)                                    # any key wakes it
        self.assertTrue(window.closed)
        window.closed = False
        window.monitor.onScreensaverDeactivated()
        self.assertTrue(window.closed)

    def test_screensaver_text_wanders(self):
        assets = api.ImmichClient().search_page(size=3)[0]
        for screensaver in (False, True):
            window = make_viewer(assets)
            window.screensaver = screensaver
            controls = {}
            window.getControl = lambda i: controls.setdefault(i, Recorder())
            window.info, window.more = 1, None
            counters = []
            for i in range(len(assets) * 4):
                window.index = i % len(assets)
                window.caption(assets[window.index])
                counters.append(window.getProperty('immich.position'))
            spots = {g: [c[1:] for c in controls.get(g, Recorder()).calls if c[0] == 'setPosition'] for g in (310, 320)}
            if not screensaver:
                self.assertEqual((spots, counters[0]), ({310: [], 320: []}, '1 / 3'))
                continue
            self.assertEqual(set(counters), {''})                   # no counter
            for found in spots.values():
                self.assertEqual(len(found), len(counters))
                self.assertGreater(len(set(found)), 1)
                self.assertTrue(all(abs(x) <= viewer.DRIFT[0] and abs(y) <= viewer.DRIFT[1] for x, y in found))

    def test_screensaver_text_changes_corners(self):
        assets = api.ImmichClient().search_page(size=3)[0]
        window = make_viewer(assets)
        window.screensaver, window.info, window.more = True, 1, None
        window.getControl = lambda i: Recorder()
        now, corners = [viewer.CORNER_TIME * 1000 + 1], []
        with mock.patch.object(viewer.time, 'time', lambda: now[0]):
            for n in range(24):
                window.caption(assets[n % len(assets)])
                corners.append((window.getProperty('immich.edge'), window.getProperty('immich.side')))
                now[0] += viewer.CORNER_TIME / 6
        self.assertEqual(corners, [viewer.CORNERS[n // 6 % 4] for n in range(24)])   # 6 photos to a corner, in turn

    def test_skin_lets_the_text_wander(self):
        import xml.etree.ElementTree as ET
        root = ET.parse(os.path.join(ROOT, 'resources', 'skins', 'default', '1080i', 'script-immich-viewer.xml'))
        groups = {c.get('id'): ' '.join(l.text or '' for l in c.iter('label')) for c in root.iter('control') if c.get('id') in ('310', '320')}
        self.assertIn('immich.date', groups.get('310', ''))
        self.assertIn('System.Time', groups.get('320', ''))
        top, right = 'Window.Property(immich.edge),top', 'Window.Property(immich.side),right'
        for gid in ('310', '320'):                          # moves to the other edge
            group = next(c for c in root.iter('control') if c.get('id') == gid)
            self.assertTrue(any(top in (a.get('condition') or '') for a in group.findall('animation')))
        for label in ('immich.date', 'System.Time'):        # one copy for each side
            sides = [c.findtext('visible') for c in root.iter('control')
                     if label in (c.findtext('label') or '') and c.findtext('textcolor') == 'DDFFFFFF']
            self.assertTrue(all(right in v for v in sides))
            self.assertEqual(sorted('!String.IsEqual({})'.format(right) in v for v in sides), [False, True])

    def test_skin_outlines_the_text(self):
        import xml.etree.ElementTree as ET
        root = ET.parse(os.path.join(ROOT, 'resources', 'skins', 'default', '1080i', 'script-immich-viewer.xml'))
        groups = [root.find('controls')] + [c for c in root.iter('control') if c.get('type') == 'group']
        outlined = []
        for group in groups:
            labels = [c for c in group if c.get('type') == 'label']
            texts = [c for c in labels if c.findtext('textcolor') == 'DDFFFFFF']
            outlined += [c.findtext('label') for c in texts]
            for text in texts:
                copies = labels[labels.index(text) - 24:labels.index(text)]    # halo 3 px out and ring 1 px out, drawn first
                self.assertEqual({c.findtext('textcolor') for c in copies}, {'34000000', 'C0000000'})
                for c in copies:
                    for tag in ('label', 'visible', 'font', 'align', 'width', 'height'):
                        self.assertEqual(c.findtext(tag), text.findtext(tag))
                    self.assertEqual([a.attrib for a in c.findall('animation')], [a.attrib for a in text.findall('animation')])
                    for tag in ('left', 'right', 'top'):
                        if text.find(tag) is not None:
                            self.assertLessEqual(abs(int(c.findtext(tag)) - int(text.findtext(tag))), 3)
                self.assertIsNone(text.find('shadowcolor'))
        for prop in ('immich.date', 'immich.place', 'immich.position', 'System.Time', 'immich.status'):
            self.assertTrue(any(prop in label for label in outlined), prop)

    def test_viewer_window_is_freed(self):
        import gc
        import weakref
        refs = []

        def run(window):
            window.getControl = lambda i: Recorder()
            with mock.patch.object(kodi, 'setting_bool', lambda k: False):
                window.setup()
            refs.append(weakref.ref(window))
        gc.disable()                                        # Kodi checks for leftovers before any collection
        try:
            with mock.patch.object(viewer.Viewer, 'run', run):
                for screensaver in (False, True):
                    viewer.play(api.ImmichClient(), [{'id': 'p', 'image': True}], screensaver=screensaver)
        finally:
            gc.enable()
        self.assertEqual([r() for r in refs], [None, None])

    def test_screensaver_leaves_the_player_alone(self):
        xbmc.BUILTINS.clear()
        assets = api.ImmichClient().search_page(size=2)[0]
        window = make_viewer(assets)
        window.screensaver = True
        window.actions = [10]
        with mock.patch.object(xbmc, 'Player', Video):
            window.run()
        self.assertNotIn(viewer.STOP, xbmc.BUILTINS)

    def test_settings_offer_the_sources(self):
        import xml.etree.ElementTree as ET
        setting = next(s for s in ET.parse(os.path.join(ROOT, 'resources', 'settings.xml')).iter('setting')
                       if s.get('id') == 'screensaver_source')
        labels = [o.get('label') for o in setting.iter('option')]
        with open(os.path.join(ROOT, 'resources', 'language', 'resource.language.en_gb', 'strings.po')) as f:
            po = f.read()
        query = next(s for s in ET.parse(os.path.join(ROOT, 'resources', 'settings.xml')).iter('setting')
                     if s.get('id') == 'screensaver_query')
        pick = [s.get('label') for s in ET.parse(os.path.join(ROOT, 'resources', 'settings.xml')).iter('setting')
                if s.get('id') in ('screensaver_pick_albums', 'screensaver_album_names', 'screensaver_shuffle')]
        self.assertEqual((len(labels), len(pick)), (6, 3))
        self.assertTrue(all(f'msgctxt "#{n}"' in po for n in labels + pick + [setting.get('label'), query.get('label')]))


class SignIn(unittest.TestCase):
    def setUp(self):
        mock_immich.MADE.clear()
        for key in ('server_url', 'api_key', 'username', 'key_check'):
            self.addCleanup(kodi.set_setting, key, kodi.setting(key))

    def sign_in(self, answers, pick=None, device='Kodi (lounge)', server=MOCK, **allowed):
        """(signed in, what was asked and with which options, the choices offered, errors shown)"""
        asked, offered, errors, answers = [], [], [], [server] + answers

        def typed(dialog, heading, default='', **kwargs):
            asked.append((heading, default, kwargs.get('option')))
            return answers.pop(0)

        def select(dialog, heading, rows, **kwargs):
            offered.extend((li.label, li.label2) for li in rows)
            return pick

        with mock.patch.object(xbmcgui.Dialog, 'input', typed), mock.patch.object(xbmcgui.Dialog, 'select', select), \
                mock.patch.object(kodi, 'error', errors.append), mock.patch.object(xbmc, 'getInfoLabel', lambda label: device), \
                mock.patch.dict(mock_immich.SIGN_INS, {k: {'enabled': v, 'buttonText': 'Login with Example'} for k, v in allowed.items()}):
            done = signin.sign_in()
        self.assertEqual(answers, [])
        return done, asked, offered, errors

    def test_password_makes_a_key_that_only_reads(self):
        logged = []
        with mock.patch.object(xbmc, 'log', lambda text, level=0: logged.append(text)):
            done, asked, _, errors = self.sign_in([mock_immich.EMAIL, mock_immich.PASSWORD], pick=0)
        self.assertEqual((done, errors), (True, []))
        self.assertEqual(asked[2][2], xbmcgui.ALPHANUM_HIDE_INPUT)
        (secret, made), = mock_immich.MADE.items()
        self.assertEqual((kodi.setting('api_key'), kodi.setting('username')), (secret, 'Kodi Tester'))
        self.assertEqual((made['name'], tuple(made['permissions'])), ('Kodi (lounge)', api.SCOPES))
        self.assertTrue(signin.REQUIRED <= set(api.SCOPES))
        self.assertEqual([p for p in api.SCOPES if not p.endswith(('.read', '.view', '.download'))], [])
        self.assertFalse(mock_immich.SESSIONS)                              # signed out of the session again
        kept = ' '.join(map(str, list(xbmcaddon.SETTINGS.values()) + logged))
        self.assertNotIn(mock_immich.PASSWORD.strip(), kept)
        self.assertNotIn('session-', kept)

    def test_wrong_password_asks_again_with_the_email_kept(self):
        done, asked, _, errors = self.sign_in([mock_immich.EMAIL, 'wrong', mock_immich.EMAIL, mock_immich.PASSWORD], pick=0)
        self.assertEqual((done, errors), (True, [kodi.L(30636)]))
        self.assertEqual(asked[3][:2], (kodi.L(30634), mock_immich.EMAIL))

    def test_backing_out_changes_nothing(self):
        before = dict(xbmcaddon.SETTINGS)
        for answers, pick in (([], -1), ([''], 0), ([mock_immich.EMAIL, ''], 0), ([''], 1)):
            with self.subTest(answers=answers, pick=pick):
                self.assertEqual(self.sign_in(answers, pick)[0], False)
        self.assertEqual((xbmcaddon.SETTINGS, mock_immich.MADE), (before, {}))

    def test_offers_what_the_server_allows(self):
        key, password = [mock_immich.KEY], kodi.L(30630)
        _, _, offered, _ = self.sign_in(key, 1)
        self.assertEqual([name for name, _ in offered], [password, kodi.L(30105)])
        self.assertIn('Login with Example', offered[1][1])
        _, _, offered, _ = self.sign_in(key, 1, oauth=False)
        self.assertEqual(offered[1][1], kodi.L(30633))
        _, _, offered, _ = self.sign_in(key, 0, passwordLogin=False)
        self.assertEqual([name for name, _ in offered], [kodi.L(30105)])
        done, asked, offered, _ = self.sign_in(key, passwordLogin=False, oauth=False)
        self.assertEqual((done, offered, asked[1][2]), (True, [], xbmcgui.ALPHANUM_HIDE_INPUT))

    def test_a_session_ends_even_when_no_key_is_made(self):
        refused = mock.patch.object(api.ImmichClient, 'post', autospec=True, side_effect=lambda client, path, body=None, post=api.ImmichClient.post:
                                    self.broken(path) or post(client, path, body))
        with refused:
            done, _, _, errors = self.sign_in([mock_immich.EMAIL, mock_immich.PASSWORD], pick=0)
        self.assertEqual((done, errors, mock_immich.SESSIONS), (False, ['no key'], set()))

    @staticmethod
    def broken(path):
        if path == '/api-keys':
            raise api.ApiError('no key', 500)

    def test_something_else_wrong_is_not_a_wrong_password(self):
        for path, status in (('/auth/login', 403), ('/auth/login', None), ('/api-keys', 401)):
            def post(client, p, body=None, post=api.ImmichClient.post):
                if p == path:
                    raise (api.AuthError if status else api.ApiError)('refused', status)
                return post(client, p, body)
            with self.subTest(path=path, status=status), mock.patch.object(api.ImmichClient, 'post', post):
                done, _, _, errors = self.sign_in([mock_immich.EMAIL, mock_immich.PASSWORD], pick=0)
                self.assertEqual((done, errors), (False, ['refused']))

    def test_not_an_email_address_asks_again(self):
        done, _, _, errors = self.sign_in(['kodi', 'x', mock_immich.EMAIL, mock_immich.PASSWORD], pick=0)
        self.assertEqual((done, errors), (True, [kodi.L(30636)]))

    def test_a_key_works_when_the_sign_ins_are_unknown(self):
        with mock.patch.object(api.ImmichClient, 'sign_ins', side_effect=api.ApiError('gone', 404)):
            done, _, offered, errors = self.sign_in([mock_immich.KEY])
        self.assertEqual((done, offered, errors), (True, [], []))

    def test_takes_the_address_it_is_sent_on_to(self):
        seen = []

        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def do_GET(self):
                seen.append((self.command, self.path))
                self.send_response(301)
                self.send_header('Location', MOCK + self.path)
                self.send_header('Content-Length', '0')
                self.end_headers()
            do_POST = do_GET

        server = ThreadingHTTPServer(('127.0.0.1', 0), Redirect)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        done, _, _, errors = self.sign_in([mock_immich.EMAIL, mock_immich.PASSWORD], pick=0,
                                          server='http://127.0.0.1:{}'.format(server.server_port))
        self.assertEqual((done, errors, kodi.setting('server_url')), (True, [], MOCK))
        self.assertEqual(seen, [('GET', '/api/server/version')])            # the password never goes to the first address

    def test_key_name(self):
        for device, name in (('Kodi (lounge)', 'Kodi (lounge)'), ('Lounge', 'Kodi (Lounge)'), ('', 'Kodi')):
            with mock.patch.object(xbmc, 'getInfoLabel', lambda label: device):
                self.assertEqual(signin.key_name(), name)


if __name__ == '__main__':
    unittest.main()
