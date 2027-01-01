# -*- coding: utf-8 -*-
"""Account: the Immich server address and an API key, made in Immich or with an email and password."""
import hashlib

import xbmc
import xbmcgui

from . import kodi
from .api import MIN_SERVER, ApiError, AuthError, ImmichClient, clean_url

REQUIRED = {'asset.read', 'asset.view', 'album.read', 'user.read'}


def is_signed_in():
    return bool(kodi.setting('server_url') and kodi.setting('api_key'))


def fingerprint(server, api_key):
    return hashlib.sha256('{}|{}|{}'.format(server, api_key, MIN_SERVER).encode('utf-8')).hexdigest()[:16]


def reach(server):
    """A client for a server new enough to use, or ApiError with a message for the user."""
    server = clean_url(server)
    if not server:
        raise ApiError(kodi.L(30601))
    client = ImmichClient(server, '')
    version = client.server_version()
    if version < MIN_SERVER:
        raise ApiError(kodi.L(30621, *('.'.join(map(str, v)) for v in (version, MIN_SERVER))))
    return client


def verify(server, api_key):
    """Returns (server_url, api_key, user name) or raises ApiError with a message for the user."""
    client = reach(server)
    client.api_key = api_key.strip()
    try:
        perms = set((client.key_info() or {}).get('permissions') or [])  # needs no scope
    except AuthError:
        raise ApiError(kodi.L(30624))
    missing = REQUIRED - perms if 'all' not in perms else set()
    if missing:
        raise ApiError(kodi.L(30625, ', '.join(sorted(missing))))
    me = client.me()
    return client.base_url, client.api_key, me.get('name') or me.get('email') or ''


def store(server, api_key, name):
    kodi.set_setting('server_url', server)
    kodi.set_setting('api_key', api_key)
    kodi.set_setting('username', name)
    kodi.set_setting('key_check', fingerprint(server, api_key))


def checked(server, api_key):
    return kodi.fresh_setting('key_check') == fingerprint(server, api_key)


def check():
    """Verify the settings once after they or MIN_SERVER change; True when that was now, ApiError when they don't work."""
    server, api_key = kodi.setting('server_url'), kodi.setting('api_key')
    if checked(server, api_key):
        return False
    store(*verify(server, api_key))
    return True


def sign_in():
    """Ask for the server address, then for an email and password or an API key."""
    server = xbmcgui.Dialog().input(kodi.L(30101), kodi.fresh_setting('server_url'), type=xbmcgui.INPUT_ALPHANUM)
    if not server.strip():
        return False
    try:
        client = reach(server)
        api_key = choose(client)(client)
        if not api_key:
            return False
        result = verify(client.base_url, api_key)
    except ApiError as e:
        kodi.error(str(e))
        return False
    store(*result)
    kodi.notify(kodi.L(30604, result[2]))
    return True


def choose(client):
    """How to sign in: a function that gives an API key, or None when cancelled."""
    try:
        password, oidc = client.sign_ins()
    except ApiError as e:                       # Immich may still change this call; a key works without it
        kodi.log('sign-ins unknown: {}'.format(e))
        password = oidc = None
    if not password and not oidc:
        return typed_key
    rows = [(by_password, kodi.L(30630), kodi.L(30631))] if password else []
    rows.append((typed_key, kodi.L(30105), kodi.L(30632, oidc) if oidc else kodi.L(30633)))
    picked = xbmcgui.Dialog().select(kodi.L(30002), [xbmcgui.ListItem(name, hint, offscreen=True) for _, name, hint in rows],
                                     useDetails=True)
    return rows[picked][0] if picked >= 0 else lambda client: None


def typed_key(client):
    return xbmcgui.Dialog().input(kodi.L(30105), type=xbmcgui.INPUT_ALPHANUM, option=xbmcgui.ALPHANUM_HIDE_INPUT)


def key_name():
    """What the key is called in Immich's list: Kodi names itself "Kodi (host name)" until it's given a name."""
    name = xbmc.getInfoLabel('System.FriendlyName')
    return name if 'kodi' in name.lower() else 'Kodi ({})'.format(name) if name else 'Kodi'


def by_password(client):
    dialog, email = xbmcgui.Dialog(), ''
    while True:
        email = dialog.input(kodi.L(30634), email, type=xbmcgui.INPUT_ALPHANUM).strip()
        password = email and dialog.input(kodi.L(30635), type=xbmcgui.INPUT_ALPHANUM, option=xbmcgui.ALPHANUM_HIDE_INPUT)
        if not password:
            return None
        try:
            client.log_in(email, password)
        except ApiError as e:
            if e.status not in (400, 401):      # 400: not an email address
                raise
            kodi.error(kodi.L(30636))
        else:
            return client.make_key(key_name())


def sign_out():
    for key in ('api_key', 'username', 'key_check'):
        kodi.set_setting(key, '')
    kodi.notify(kodi.L(30609))
