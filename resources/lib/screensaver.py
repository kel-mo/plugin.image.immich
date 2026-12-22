# -*- coding: utf-8 -*-
"""The photos for the screensaver, which is Kodi's own slideshow."""
import random

import xbmc

from . import kodi, plugin
from .api import ApiError

SOURCES = ('memories', 'random', 'favourites', 'search', 'albums', 'random_album')
ALBUM_SOURCES = ('albums', 'random_album')
ENOUGH = 500                             # photos from random albums before Kodi starts over


def photos(client, source, **params):
    return [a for a in plugin.source_assets(client, dict(params, source=source)) if a['image']]


def in_order(source):
    return source in ALBUM_SOURCES and not kodi.setting_bool('screensaver_shuffle')


def album_photos(client):
    chosen = [i for i in kodi.setting('screensaver_albums').split(',') if i]
    if in_order('albums'):                      # albums by date, each one's photos in the chosen photo order
        dates = {a['id']: a.get('startDate') or '' for a in client.albums()}
        chosen.sort(key=lambda i: dates.get(i, ''), reverse=plugin.newest_first())
        start = random.randrange(len(chosen)) if chosen else 0
        chosen = chosen[start:] + chosen[:start]    # a random one first, as one large album can fill hours
    found = {}
    for album_id in chosen:
        try:
            found.update((a['id'], a) for a in photos(client, 'album', album_id=album_id))
        except ApiError as e:                   # album gone since it was picked
            kodi.log('screensaver: album {}: {}'.format(album_id, e))
    return list(found.values())


def random_album_photos(client, mixed):
    """The photos of random albums, one album after another."""
    albums = [a for a in client.albums() if a.get('assetCount')]
    random.shuffle(albums)
    found = []
    for a in albums:
        album = photos(client, 'album', album_id=a['id'])
        if mixed:
            random.shuffle(album)
        found += album
        if len(found) >= ENOUGH:
            break
    return found


def pick(client):
    source = SOURCES[min(max(kodi.setting_int('screensaver_source'), 0), len(SOURCES) - 1)]
    query = kodi.setting('screensaver_query').strip()
    mixed = not in_order(source)
    if source == 'random_album':
        found = random_album_photos(client, mixed)
    else:
        if source == 'albums':
            found = album_photos(client)
        else:
            found = photos(client, source, query=query) if source != 'search' or query else []
        if mixed:
            random.shuffle(found)
    return found or photos(client, 'random')       # nothing on this day, no favourites, matches or albums


def slides(client):
    try:
        found = pick(client)
        if xbmc.getCondVisibility('System.ScreenSaverActive'):      # or the slideshow opens after Kodi woke up
            return plugin.list_slides(client, found)
    except ApiError as e:                           # no message over the screensaver
        kodi.log('screensaver: {}'.format(e))
    plugin.end(False)
