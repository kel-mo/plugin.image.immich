# -*- coding: utf-8 -*-
"""Minimal Immich REST client built on urllib (no external dependencies)."""
import ipaddress
import json
import socket
import ssl
from datetime import datetime, timedelta
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import xbmc

from . import kodi, proxy

MIN_SERVER = (4, 0, 1)                   # the oldest release Immich still fixes: raise it with each of ours
TIMEOUT = 30
PAGE = 1000
SCOPES = ('asset.read', 'asset.view', 'asset.download', 'album.read', 'user.read', 'person.read', 'memory.read',
          'partner.read', 'tag.read', 'folder.read')                      # for the keys we make: reading only


class ApiError(Exception):
    def __init__(self, message, status=None, detail=None):
        super().__init__(message)
        self.status = status
        self.detail = detail


class AuthError(ApiError):
    pass


def parse_version(data):
    return tuple(int(data.get(k) or 0) for k in ('major', 'minor', 'patch'))


def clean_url(url):
    url = (url or '').strip().rstrip('/')
    if url.endswith('/api'):
        url = url[:-4]
    if url and not url.startswith(('http://', 'https://')):
        host = url.split('/')[0].lower()
        if host.startswith('['):
            host = host[1:].split(']')[0]
        elif host.count(':') == 1:
            host = host.split(':')[0]
        # LAN IPs, single-label names and LAN domains are usually plain http
        try:
            plain = not ipaddress.ip_address(host).is_global
        except ValueError:
            plain = '.' not in host or host.endswith(('.local', '.lan', '.home.arpa', '.internal'))
        url = ('http://' if plain else 'https://') + url
    return url


def proxy_address():
    """Waits a moment for the service when Kodi has just started."""
    monitor = xbmc.Monitor()
    for _ in range(30):
        base = proxy.address()
        if base or monitor.waitForAbort(0.1):
            break
    if not base:
        raise ApiError(kodi.L(30626))
    return base


_monitor = None


def aborting():
    """True once Kodi is shutting down; every request checks it so no call outlives teardown."""
    global _monitor
    if _monitor is None:
        _monitor = xbmc.Monitor()
    return _monitor.abortRequested()


class ImmichClient:
    def __init__(self, base_url=None, api_key=None, timeout=TIMEOUT):
        self.base_url = clean_url(base_url if base_url is not None else kodi.setting('server_url'))
        self.api_key = api_key if api_key is not None else kodi.setting('api_key')
        self.session = self.answered = None
        self.timeout = timeout
        self.ssl_ctx = ssl.create_default_context()

    # ------------------------------------------------------------------ core
    def url(self, path, **params):
        clean = {k: v for k, v in params.items() if v is not None and v != ''}
        query = urlencode(clean, doseq=True)
        return '{}/api{}{}'.format(self.base_url, path, '?' + query if query else '')

    def headers(self, extra=None):
        h = {'Accept': 'application/json',
             'User-Agent': '{}/{}'.format(kodi.ADDON_ID, kodi.ADDON_VERSION)}
        if self.session:
            h['Authorization'] = 'Bearer ' + self.session
        elif self.api_key:
            h['x-api-key'] = self.api_key
        if extra:
            h.update(extra)
        return h

    def request(self, method, path, params=None, body=None, timeout=None, raw=False):
        if not self.base_url:
            raise ApiError(kodi.L(30601))
        if aborting():
            raise ApiError('cancelled')
        url = self.url(path, **(params or {}))
        data = None
        extra = {'Accept': '*/*'} if raw else {}
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            extra['Content-Type'] = 'application/json'
        req = Request(url, data=data, headers=self.headers(extra), method=method)
        kodi.log('{} {}'.format(method, url))
        try:
            with urlopen(req, timeout=timeout or self.timeout, context=self.ssl_ctx) as resp:
                payload = resp.read()
                self.answered = resp.url
        except HTTPError as e:
            detail = None
            try:
                detail = json.loads(e.read().decode('utf-8', 'replace')).get('message')
            except (ValueError, AttributeError):
                pass
            if isinstance(detail, list):
                detail = '; '.join(map(str, detail))
            if e.code in (401, 403):
                raise AuthError(kodi.L(30615 if e.code == 401 else 30627), e.code, detail)
            raise ApiError('HTTP {} for {}: {}'.format(e.code, path, detail or e.reason), e.code, detail)
        except (URLError, socket.timeout, OSError, HTTPException) as e:
            raise ApiError('{}: {}'.format(kodi.L(30614), e))
        if raw:
            return payload
        if not payload:
            return None
        try:
            return json.loads(payload.decode('utf-8'))
        except ValueError:
            raise ApiError('{}: non-JSON response for {}'.format(kodi.L(30614), path))

    def get(self, path, **params):
        return self.request('GET', path, params=params)

    def post(self, path, body=None, **params):
        return self.request('POST', path, params=params, body=body if body is not None else {})

    # ---------------------------------------------------------------- server
    def server_version(self):
        """Also takes the address the server redirects to, as from http to https: a redirect drops what a POST sends."""
        version = parse_version(self.get('/server/version') or {})
        base, api, rest = self.answered.rpartition('/api/')
        if rest == 'server/version':
            self.base_url = base
        return version

    def me(self):
        return self.get('/users/me')

    def key_info(self):
        return self.get('/api-keys/me')

    def sign_ins(self):
        """The sign-ins the server allows: (by password, the name of its OIDC button or None)."""
        config = self.get('/public/config') or {}
        oauth = config.get('oauth') or {}
        return (config.get('passwordLogin') or {}).get('enabled'), (oauth.get('buttonText') or 'OAuth') if oauth.get('enabled') else None

    def log_in(self, email, password):
        self.session = self.post('/auth/login', {'email': email, 'password': password})['accessToken']

    def make_key(self, name):
        """An API key that can only read, in exchange for the session."""
        try:
            return self.post('/api-keys', {'name': name, 'permissions': SCOPES})['secret']
        finally:
            try:
                self.post('/auth/logout')
            except ApiError as e:
                kodi.log('signing out of the session failed: {}'.format(e))
            self.session = None

    def can_download(self):
        """Whether the key may fetch originals, which fullsize redirects to."""
        try:
            perms = set((self.key_info() or {}).get('permissions') or [])
        except ApiError:
            return False
        return bool(perms & {'all', 'asset.download'})

    # ---------------------------------------------------------------- library
    def timeline_buckets(self, **filters):
        return self.get('/timeline/buckets', **_filters(filters))

    def timeline_bucket(self, time_bucket, **filters):
        cols = self.get('/timeline/bucket', timeBucket=time_bucket, **_filters(filters)) or {}
        return [from_bucket(row) for row in _rows(cols)]

    def albums(self):
        return self.get('/albums') or []

    def partners(self):
        """People who share their library with this account."""
        return self.get('/partners', direction='shared-with') or []

    def has_people(self):
        res = self.get('/people', page=1, size=1, withHidden='false') or {}
        return bool(res.get('people') or res.get('total'))

    def people(self):
        """Visible people and pets, all pages."""
        out, page = [], 1
        while True:
            res = self.get('/people', page=page, size=500, withHidden='false') or {}
            out += res.get('people') or []
            if not res.get('hasNextPage'):
                return out
            page += 1

    def asset_raw(self, asset_id):
        return self.get('/assets/{}'.format(quote(asset_id))) or {}

    def cities(self):
        """One asset per city, carrying the city, state and country."""
        return self.get('/search/cities') or []

    def tags(self):
        return self.get('/tags') or []

    def folder_paths(self):
        """Every folder on the server holding the user's timeline photos."""
        return self.get('/view/folder/unique-paths') or []

    def folder(self, path):
        """The photos right in a folder."""
        return [from_asset(a) for a in self.get('/view/folder?' + urlencode({'path': path})) or []]

    def below(self, path, order='desc'):
        """The photos in a folder and the folders in it."""
        found = self.search(order, originalPath=path + '/', visibility='timeline')      # ignores case and accents
        return [a for a in found if a['path'].startswith(path + '/')]

    def memories(self, day):
        """Immich's "on this day" memories for a date: [(year, assets)], newest first."""
        found = self.get('/memories', **{'for': day.isoformat(), 'type': 'on_this_day'}) or []
        out = [((m.get('data') or {}).get('year'), [from_asset(a) for a in m.get('assets') or []]) for m in found]
        return sorted((m for m in out if m[0] and m[1]), key=lambda m: -m[0])

    def _page(self, path, body, cursor):
        if cursor:
            body['cursor'] = cursor
        res = (self.post(path, body) or {}).get('assets') or {}
        return [from_asset(a) for a in res.get('items') or []], res.get('nextCursor')

    def search_page(self, cursor=None, size=PAGE, order='desc', own=False, **filters):
        """One page of /search/metadata results: (assets, the next page's cursor). It covers partners' photos too;
        own leaves them out, so a page can come up short."""
        found, cursor = self._page('/search/metadata', {'filter': search_filter(**filters), 'size': size, 'withExif': True,
                                                        'orderBy': {'field': 'fileCreatedAt', 'direction': order}}, cursor)
        if own:
            me = self.me()['id']
            found = [a for a in found if a['owner'] == me]
        return found, cursor

    def smart_page(self, query, cursor=None, size=100):
        """Immich's AI search by description, best matches first: (assets, the next page's cursor)."""
        return self._page('/search/smart', {'filter': search_filter(visibility='timeline'), 'size': size, 'withExif': True,
                                            'query': query}, cursor)

    def search(self, order='desc', **filters):
        """All assets matching /search/metadata filters."""
        out, cursor = self.search_page(order=order, **filters)
        while cursor:
            found, cursor = self.search_page(cursor, order=order, **filters)
            out += found
        return out

    def random(self, size=250, **filters):
        body = {'filter': search_filter(visibility='timeline', **filters), 'size': size, 'withExif': True}   # skips live-photo clips, archive
        return [from_asset(a) for a in self.post('/search/random', body) or []]

    # ------------------------------------------------------------------ media
    def media_url(self, path, **params):
        """Kodi fetches these through the local proxy, which adds the API key."""
        return proxy_address() + self.url(path, **params)[len(self.base_url):]

    def thumb_url(self, asset_id, size='preview'):
        """For lists: the preview, as Immich's thumbnails are smaller than Kodi draws them."""
        return self.media_url('/assets/{}/thumbnail'.format(asset_id), size=size, edited='true')

    def photo_url(self, asset_id, size):
        """A photo to show. Ends in .jpg, as Kodi's slideshow only looks for a gain map then; the proxy drops it."""
        # fullsize only falls back to the original when edits are not requested; the proxy asks for them where there are any
        return self.media_url('/assets/{}/thumbnail.jpg'.format(asset_id), size=size,
                              edited=None if size == 'fullsize' else 'true')

    def fanart_url(self, asset_id):
        """The preview composed to fit the screen, by the proxy."""
        return proxy_address() + '/fanart/' + asset_id

    def image(self, asset_id, size='preview'):
        """A thumbnail's bytes, straight from the server rather than through the proxy."""
        return self.request('GET', '/assets/{}/thumbnail'.format(quote(asset_id)), params={'size': size, 'edited': 'true'},
                            raw=True)

    def person_thumb_url(self, person_id):
        return self.media_url('/people/{}/thumbnail'.format(person_id))

    def person_fanart_url(self, person_id):
        """A recent photo of them, composed to fit the screen by the proxy."""
        return proxy_address() + '/fanart/person/' + person_id

    def tag_fanart_url(self, tag_id):
        return proxy_address() + '/fanart/tag/' + tag_id

    def video_url(self, asset_id):
        return self.media_url('/assets/{}/video/playback'.format(asset_id))

    def clip_url(self, asset_id):
        """A moving photo's own clip, slowed down by the proxy."""
        return proxy_address() + '/clip/' + asset_id


def search_filter(**filters):
    """Immich's search filter: any of the ids, the start of a path, else an exact match.
    It finds trashed photos too unless told not to."""
    how = lambda k: 'any' if k.endswith('Ids') else 'startsWith' if k == 'originalPath' else 'eq'
    return dict({k: {how(k): v} for k, v in filters.items()}, trashedAt={'eq': None})


def _filters(filters):
    out = {'visibility': 'timeline', 'withStacked': 'true'}
    out.update({k: ('true' if v is True else 'false' if v is False else v) for k, v in filters.items()})
    return out


def _rows(cols):
    """Timeline buckets come back column-wise; turn them into one dict per asset."""
    ids = cols.get('id') or []
    keys = [k for k, v in cols.items() if isinstance(v, list) and len(v) == len(ids)]
    return [{k: cols[k][i] for k in keys} for i in range(len(ids))]


def _iso(text):
    try:
        return datetime.strptime(text[:19], '%Y-%m-%dT%H:%M:%S')
    except (TypeError, ValueError):
        return None


def from_bucket(row):
    taken = _iso(row.get('fileCreatedAt'))
    if taken is not None:
        taken += timedelta(hours=row.get('localOffsetHours') or 0)
    return {'id': row['id'], 'image': bool(row.get('isImage')), 'taken': taken,
            'ratio': row.get('ratio') or 1.0, 'duration': (row.get('duration') or 0) // 1000,
            'city': row.get('city'), 'country': row.get('country'),
            'live': row.get('livePhotoVideoId'), 'favorite': bool(row.get('isFavorite')),
            'thumbhash': row.get('thumbhash')}


def from_asset(a):
    exif = a.get('exifInfo') or {}
    width, height = a.get('width'), a.get('height')
    return {'id': a['id'], 'image': a.get('type') != 'VIDEO', 'taken': _iso(a.get('localDateTime')),
            'ratio': (width / height) if width and height else 1.0,
            'duration': (a.get('duration') or 0) // 1000, 'city': exif.get('city'),
            'country': exif.get('country'), 'live': a.get('livePhotoVideoId'),
            'favorite': bool(a.get('isFavorite')), 'thumbhash': a.get('thumbhash'),
            'mime': a.get('originalMimeType'), 'width': width, 'height': height, 'path': a.get('originalPath') or '',
            'owner': a.get('ownerId')}
