"""Offline regression tests against the fake server; never the real one or the real Kodi settings."""
import io
import os
import runpy
import shutil
import socket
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

from resources.lib import api, backdrop, kodi, plugin, proxy, screensaver, service, signin, tiles

try:
    import PIL                                          # in Kodi's flatpak Python, not always on the host
except ImportError:
    PIL = None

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
        self.assertEqual(api.ImmichClient().server_version(), (3, 2, 2))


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


class Refusals(unittest.TestCase):
    def test_403_is_a_permission(self):
        for path, text in (('/401', kodi.L(30615)), ('/403', kodi.L(30627))):
            with self.subTest(path=path):
                with self.assertRaises(api.AuthError) as e:
                    api.ImmichClient(BROKEN, 'k').get(path)
                self.assertEqual(str(e.exception), text)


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
        with self.assertRaises(HTTPError) as got:
            urlopen(f'{self.base}/fanart/person/0000', timeout=10)          # nobody, so no photo
        self.assertEqual(got.exception.code, 502)

    def upstream(self, url):
        settings = {'server_url': url, 'api_key': 'k'}
        with mock.patch.object(kodi, 'fresh_setting', side_effect=settings.get):
            self.monitor.onSettingsChanged()
        self.addCleanup(self.monitor.onSettingsChanged)

    def test_photo_read_again_comes_from_memory(self):
        url = f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=fullsize'
        self.server.photos.clear()
        with urlopen(Request(url, headers={'Range': 'bytes=0-'}), timeout=10) as resp:     # as Kodi asks
            photo = resp.read()
        self.upstream('http://127.0.0.1:1')
        for headers, status, want in (({'Range': 'bytes=0-'}, 206, photo), ({}, 200, photo),
                                      ({'Range': 'bytes=10-19'}, 206, photo[10:20]), ({'Range': 'bytes=-4'}, 206, photo[-4:])):
            with self.subTest(headers=headers), urlopen(Request(url, headers=headers), timeout=10) as resp:
                self.assertEqual((resp.status, resp.headers['Content-Type'], resp.read()), (status, 'image/png', want))
        with urlopen(Request(url, method='HEAD'), timeout=10) as resp:
            self.assertEqual((resp.headers['Content-Length'], resp.read()), (str(len(photo)), b''))
        with self.assertRaises(HTTPError) as got:
            urlopen(Request(url, headers={'Range': f'bytes={len(photo)}-'}), timeout=10)
        self.assertEqual(got.exception.code, 416)

    def test_only_whole_photos_kept(self):
        self.server.photos.clear()
        url = f'{self.base}/api/assets/{self.asset}/thumbnail'
        for name, headers in (('', {}), ('.jpg', {'Range': 'bytes=0-9'})):          # a list's, and part of a photo
            with urlopen(Request(f'{url}{name}?size=preview', headers=headers), timeout=10) as resp:
                resp.read()
        self.upstream(BROKEN)
        try:
            with urlopen(url + '.jpg?size=preview', timeout=10) as resp:
                resp.read()
        except IncompleteRead:
            pass
        time.sleep(0.2)
        self.assertEqual(list(self.server.photos), [])

    def test_photo_too_big_to_keep(self):
        self.server.photos.clear()
        url = f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=preview'
        with mock.patch.object(proxy, 'KEPT_BYTES', 10), urlopen(url, timeout=10) as resp:
            self.assertGreater(len(resp.read()), 10)
            time.sleep(0.2)
        self.assertEqual(list(self.server.photos), [])

    def test_newest_photos_kept_within_bounds(self):
        server = proxy.Server(0)
        self.addCleanup(server.server_close)
        for k in range(6):
            server.keep(f'/p{k}', 'image/jpeg', b'x')
        self.assertEqual(list(server.photos), ['/p2', '/p3', '/p4', '/p5'])
        with mock.patch.object(proxy, 'KEPT_BYTES', 10):
            server.keep('/big', 'image/jpeg', b'x' * 9)
        self.assertEqual(list(server.photos), ['/p5', '/big'])

    def test_photo_waits_for_immich(self):
        url = f'{self.base}/api/assets/{self.asset}/thumbnail.jpg?size=preview'
        with urlopen(url, timeout=10) as resp:
            photo = resp.read()
        self.server.photos.clear()
        answers, tried = [HTTPError('', 503, 'down', {}, None), OSError('no route')], []

        def away(req, **kwargs):
            tried.append(req.full_url)
            if answers:
                raise answers.pop(0)
            return urlopen(req, **kwargs)
        with mock.patch.object(proxy, 'urlopen', away), mock.patch.object(proxy, 'RETRY', 0):
            with urlopen(url, timeout=10) as resp:
                self.assertEqual((resp.status, resp.read(), len(tried)), (200, photo, 3))

    def test_photo_given_up_on(self):
        self.server.photos.clear()
        self.upstream('http://127.0.0.1:1')
        for name, hold in (('', 60), ('.jpg', 0.2)):                        # lists don't wait
            t = time.monotonic()
            with self.subTest(name=name), mock.patch.object(proxy, 'HOLD', hold), mock.patch.object(proxy, 'RETRY', 0.1), \
                    self.assertRaises(HTTPError) as got:
                urlopen(f'{self.base}/api/assets/{self.asset}/thumbnail{name}?size=preview', timeout=10)
            self.assertEqual(got.exception.code, 502)
            self.assertLess(time.monotonic() - t, 5)

    def test_missing_photo_fails_at_once(self):
        with mock.patch.object(proxy.time, 'sleep') as slept, self.assertRaises(HTTPError) as got:
            urlopen(f'{self.base}/api/assets/0000aaaa-0000-0000-0000-000000000000/thumbnail.jpg?size=preview', timeout=10)
        self.assertEqual((got.exception.code, slept.called), (404, False))

    def test_edits_made_in_immich_kept_at_full_size(self):
        whole, cut = (next(a for a in mock_immich.ASSETS if a['edited'] is e and a['n'] % 7 not in (3, 5)) for e in (False, True))
        for asset, want in ((whole, False), (cut, True)):
            url = f'{self.base}/api/assets/{asset["id"]}/thumbnail.jpg?size=fullsize'
            for headers in ({}, {'Range': 'bytes=0-'}):
                self.server.photos.clear()
                with self.subTest(edited=want, headers=headers), urlopen(Request(url, headers=headers), timeout=10) as resp:
                    self.assertEqual(resp.read(), mock_immich.png(asset, 1440, edited=want))

    def test_photo_shown_when_its_edits_cannot_be_looked_up(self):
        asset = next(a for a in mock_immich.ASSETS if a['edited'] and a['n'] % 7 not in (3, 5))
        cut_short = mock.MagicMock()
        cut_short.__enter__().read.side_effect = IncompleteRead(b'')
        for answer in (HTTPError('', 403, 'no asset.read', {}, None), HTTPError('', 503, 'down', {}, None), cut_short,
                       io.BytesIO(b'<html>'), io.BytesIO(b'[]')):
            self.server.photos.clear()

            def look_up(req, **kwargs):
                if not req.full_url.endswith(asset['id']):
                    return urlopen(req, **kwargs)
                if isinstance(answer, HTTPError):
                    raise answer
                return answer
            with self.subTest(answer=answer), mock.patch.object(proxy, 'urlopen', look_up), \
                    mock.patch.object(proxy, 'HOLD', 0.2), mock.patch.object(proxy, 'RETRY', 0.1), \
                    urlopen(f'{self.base}/api/assets/{asset["id"]}/thumbnail.jpg?size=fullsize', timeout=10) as resp:
                self.assertEqual((resp.status, resp.read()), (200, mock_immich.png(asset, 1440)))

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
        with urlopen(named, timeout=10) as resp:
            self.assertEqual((resp.status, resp.read()), (200, photo))
        with urlopen(Request(named, method='HEAD'), timeout=10) as resp:
            self.assertEqual((resp.status, resp.read()), (200, b''))
        with urlopen(Request(named, headers={'Range': 'bytes=10-19'}), timeout=10) as resp:   # as for a gain map
            self.assertEqual((resp.status, resp.headers['Content-Range'], resp.read()),
                             (206, f'bytes 10-19/{len(photo)}', photo[10:20]))
        for other in (f'/api/assets/{self.asset}/video/playback.jpg', f'/api/people/{mock_immich.PEOPLE[0]["id"]}/thumbnail.jpg'):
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
            self.assertEqual(resp.headers['Content-Type'], 'image/gif')       # unnamed, so as it is

    def test_upstream_cut_off(self):
        errors = []
        settings = {'server_url': BROKEN, 'api_key': 'k'}
        with mock.patch.object(kodi, 'fresh_setting', side_effect=settings.get):
            self.monitor.onSettingsChanged()
        self.addCleanup(self.monitor.onSettingsChanged)
        with mock.patch.object(self.server, 'handle_error', side_effect=lambda *a: errors.append(sys.exc_info()[1])):
            with urlopen(f'{self.base}/api/assets/{self.asset}/thumbnail', timeout=10) as resp:
                resp.read()
            time.sleep(0.2)
        self.assertEqual(errors, [])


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
        with open(tiles.stamp(), 'w') as f:
            f.write(date.today().isoformat())                # as 0.3.1 and 0.3.2 wrote it
        self.assertTrue(tiles.due())

    def test_service_draws_with_a_short_timeout_and_stops_the_proxy_on_exit(self):
        seen, order = [], []
        class Monitor:                                      # one check, then Kodi exits
            waits = iter([False, True])
            def __init__(self, server): pass
            def waitForAbort(self, t): return next(self.waits)
            def abortRequested(self): return False
        with mock.patch.object(proxy, 'start', lambda: object()), mock.patch.object(proxy, 'stop', lambda s: order.append('stop')), \
                mock.patch.object(proxy, 'forget_keyed_textures', lambda: None), \
                mock.patch.object(service, 'Monitor', Monitor), mock.patch.object(tiles, 'due', lambda: True), \
                mock.patch.object(tiles, 'refresh', lambda client, monitor: seen.append(client.timeout) or 1):
            service.run()
        self.assertEqual(seen, [service.TILE_TIMEOUT])
        self.assertEqual(order, ['stop'])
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


def slides(**source):
    """(path, label) of what Kodi's slideshow gets for a source."""
    del xbmcplugin.ITEMS[:]
    plugin.dispatch('slides', source)
    return [(url, li.label) for url, li, _ in xbmcplugin.ITEMS]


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
            listed = [url for url, li, _ in xbmcplugin.ITEMS if li.mime]
            with mock.patch.object(xbmc, 'getCondVisibility', lambda c: True):          # with videos
                self.assertEqual(listed, [url for url, _ in slides(source=action, **params)], action)

    def test_memories_newest_year_first(self):
        years = [y for y, _ in plugin.today_memories(self.client)]
        self.assertEqual(years, sorted(years, reverse=True))


class KodiViewer(NoProxy):
    def listed(self, hires=None, perms=('all',)):
        client = api.ImmichClient()
        del xbmcplugin.ITEMS[:]
        with mock.patch.dict(xbmcaddon.SETTINGS, {} if hires is None else {'full_resolution': hires}), \
                mock.patch.object(client, 'key_info', lambda: {'permissions': list(perms)}):
            plugin.album(client, {'album_id': 'album-1'})
        return [url for url, li, _ in xbmcplugin.ITEMS if '/thumbnail' in url]

    def test_full_resolution_follows_the_setting(self):
        self.assertTrue(self.listed())
        self.assertTrue(all('size=fullsize' in url for url in self.listed()))             # on by default
        self.assertTrue(all('size=preview' in url for url in self.listed(hires='false')))

    def test_photos_named_as_jpegs(self):
        for hires in ('true', 'false'):                 # or Kodi skips the gain map
            self.assertTrue(all('/thumbnail.jpg?' in url for url in self.listed(hires)))

    def test_thumbnails_are_previews(self):
        self.listed()
        art = [li.art[k] for url, li, _ in xbmcplugin.ITEMS if '/thumbnail' in url for k in ('thumb', 'fanart')]
        self.assertTrue(art and all('/thumbnail?size=preview' in url for url in art), art[:1])

    def test_needs_the_download_permission(self):
        self.assertTrue(all('size=preview' in url for url in self.listed(perms=['asset.read'])))


class Slideshow(NoProxy):
    def setUp(self):
        super().setUp()
        shows = mock.patch.object(xbmc, 'getCondVisibility', lambda c: c == 'System.GetBool(pictures.showvideos)')
        shows.start()
        self.addCleanup(shows.stop)
        xbmc.BUILTINS.clear()

    def play(self, **params):
        plugin.dispatch('play', dict(params, action='play'))
        return xbmc.BUILTINS.pop()

    def test_opens_kodis_slideshow(self):
        show = 'SlideShow(plugin://plugin.image.immich/?source=album&album_id=album-1&action=slides'
        self.assertEqual(self.play(source='album', album_id='album-1'), show + ')')       # Kodi's own shuffle setting
        self.assertEqual([do for _, do in plugin.slideshow_menu(source='album', album_id='album-1')],
                         [show + ',notrandom)', show + ',random)'])
        self.assertEqual(self.play(source='random'), 'SlideShow(plugin://plugin.image.immich/?source=random&action=slides,random)')

    def test_every_source_survives_the_builtin(self):
        for source in PhotoOrder.SOURCES + [{'source': 'search', 'query': 'cats, "dogs" & (birds)', 'upto': 1}]:
            path = self.play(**source)[len('SlideShow('):-1]
            self.assertNotRegex(path, r'[,"()\s]')
            self.assertEqual(dict(parse_qsl(path.partition('?')[2])),
                             {k: str(v) for k, v in dict(source, action='slides').items()})

    def test_labels_keep_the_order(self):
        labels = [label for _, label in slides(source='favourites')]
        self.assertGreater(len(labels), 1)
        self.assertEqual(labels, sorted(set(labels)))

    def test_videos_follow_kodis_setting(self):
        videos = [url for url, _ in slides(source='album', album_id='album-1') if 'action=video' in url]
        self.assertTrue(videos)
        with mock.patch.object(xbmc, 'getCondVisibility', lambda c: False):
            self.assertFalse([url for url, _ in slides(source='album', album_id='album-1') if 'action=video' in url])

    def test_says_when_there_is_nothing(self):
        del xbmcgui.LOG[:]
        with mock.patch.object(plugin, 'source_assets', return_value=[]):
            self.assertEqual(slides(source='favourites'), [])
        self.assertEqual(len(xbmcgui.LOG), 1)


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


class Screensaver(NoProxy):
    def test_addon_declares_screensaver(self):
        import xml.etree.ElementTree as ET
        points = {e.get('point'): e.get('library') for e in ET.parse(os.path.join(ROOT, 'addon.xml')).iter('extension')}
        self.assertEqual(points.get('xbmc.ui.screensaver'), 'screensaver.py')
        self.assertTrue(os.path.exists(os.path.join(ROOT, 'screensaver.py')))

    def test_screensaver_leaves_what_is_open(self):
        for on, starts in (('', 1), ('Player.HasVideo', 0), ('Window.IsActive(slideshow)', 0)):
            with self.subTest(on=on), mock.patch.object(xbmc, 'executebuiltin') as run, \
                    mock.patch.object(xbmc, 'getCondVisibility', lambda c, on=on: on in c.split(' | ')):
                runpy.run_path(os.path.join(ROOT, 'screensaver.py'), run_name='__main__')
                self.assertEqual(run.call_count, starts)

    def pick(self, source, found, query='', albums='', ordered=True, start=0):
        self.asked = []

        def source_assets(client, params):
            self.asked.append(params)
            if params['source'] == 'album' and params['album_id'] == 'gone':
                raise api.ApiError('album not found')
            return [{'id': i, 'image': i[0] != 'v'} for i in found.get(params.get('album_id') or params['source'], '').split()]
        with mock.patch.object(kodi, 'setting_int', lambda k: source if k == 'screensaver_source' else 0), \
                mock.patch.object(kodi, 'setting', lambda k, setting=kodi.setting: {'screensaver_query': query,
                                                                                    'screensaver_albums': albums}.get(k) or setting(k)), \
                mock.patch.object(kodi, 'setting_bool', lambda k, setting=kodi.setting_bool:
                                  not ordered if k == 'screensaver_shuffle' else setting(k)), \
                mock.patch.object(plugin, 'source_assets', source_assets), \
                mock.patch.object(screensaver.random, 'shuffle', list.reverse), \
                mock.patch.object(screensaver.random, 'randrange', lambda n: start % n):
            return ' '.join(a['id'] for a in screensaver.pick(api.ImmichClient()))

    def test_photos_only(self):
        self.assertEqual(self.pick(0, {'memories': 'p v'}), 'p')

    def test_falls_back_to_random(self):
        self.assertEqual(self.pick(0, {'random': 'r'}), 'r')

    def test_smart_search(self):
        self.assertEqual(self.pick(3, {'search': 's'}, query='beach at sunset'), 's')
        self.assertEqual(self.asked[0].get('query'), 'beach at sunset')
        self.assertEqual(self.pick(3, {'search': 's', 'random': 'r'}), 'r')       # blank

    def test_albums(self):
        self.assertEqual(self.pick(4, {'a1': 'x y', 'a2': 'y'}, albums='a1,gone,a2'), 'x y')
        self.assertEqual(self.pick(4, {'random': 'r'}), 'r')                      # none chosen

    def test_albums_in_order(self):
        found = {'album-1': 'h1 h2', 'album-2': 'g1 g2'}
        self.assertEqual(self.pick(4, found, albums='album-1,album-2'), 'g1 g2 h1 h2')          # Garden is the older album
        self.assertEqual(self.pick(4, found, albums='album-1,album-2', start=1), 'h1 h2 g1 g2')   # from a random one, then round
        self.assertEqual(self.pick(4, found, albums='album-1,album-2', ordered=False), 'g2 g1 h2 h1')     # shuffled (reversed here)
        with mock.patch.object(plugin, 'newest_first', return_value=True):
            self.assertEqual(self.pick(4, found, albums='album-1,album-2'), 'h1 h2 g1 g2')
        self.assertEqual(self.pick(2, {'favourites': 'a b'}), 'b a')               # in order is for albums only

    def test_random_albums(self):
        self.assertEqual(self.pick(5, {'album-1': 'h1 h2', 'album-2': 'g1 v'}), 'g1 h1 h2')
        self.assertEqual(self.pick(5, {'album-1': 'h1 h2', 'album-2': 'g1'}, ordered=False), 'g1 h2 h1')   # each mixed
        with mock.patch.object(screensaver, 'ENOUGH', 1):
            self.assertEqual(self.pick(5, {'album-1': 'h1 h2', 'album-2': 'g1'}), 'g1')
        self.assertEqual(self.pick(5, {'album-2': 'v', 'random': 'r'}), 'r')

    def test_nothing_opens_once_awake(self):
        for on in (True, False):
            del xbmcplugin.ITEMS[:]
            with mock.patch.object(xbmc, 'getCondVisibility', lambda c, on=on: on and c == 'System.ScreenSaverActive'), \
                    mock.patch.object(plugin, 'HANDLE', 1):
                plugin.dispatch('screensaver', {})
            self.assertEqual((bool(xbmcplugin.ITEMS), xbmcplugin.META['end']), (on, on))

    def test_shows_no_message(self):
        del xbmcgui.LOG[:]
        with mock.patch.object(screensaver, 'pick', side_effect=api.ApiError('no route')):
            plugin.dispatch('screensaver', {})
        with mock.patch.object(screensaver, 'pick', return_value=[]):
            plugin.dispatch('screensaver', {})
        with mock.patch.object(signin, 'is_signed_in', return_value=False), \
                mock.patch.object(api.ImmichClient, 'request', side_effect=api.ApiError('no address')):
            plugin.dispatch('screensaver', {})
        self.assertEqual(xbmcgui.LOG, [])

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
    def test_api_key_hidden(self):
        typed, answers = [], [MOCK, mock_immich.KEY]

        def answer(dialog, heading, default='', **kwargs):
            typed.append(kwargs)
            return answers.pop(0)

        with mock.patch.object(xbmcgui.Dialog, 'input', answer), \
                mock.patch.object(kodi, 'fresh_setting', return_value=''):
            self.assertTrue(signin.sign_in())
        self.assertEqual(typed[1].get('option'), xbmcgui.ALPHANUM_HIDE_INPUT)


if __name__ == '__main__':
    unittest.main()
