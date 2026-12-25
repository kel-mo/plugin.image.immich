# -*- coding: utf-8 -*-
"""ListItems for Immich assets."""
import xbmc
import xbmcgui

from . import kodi

_formats = {}


def region(key):
    if key not in _formats:
        _formats[key] = xbmc.getRegion(key) or {'dateshort': '%d/%m/%Y', 'time': '%H:%M'}.get(key, '')
    return _formats[key]


def when(taken):
    if not taken:
        return ''
    clock = region('time').replace(':%S', '')
    return taken.strftime('{} {}'.format(region('dateshort'), clock))


def video_path(asset_id):
    """Kodi skips its file date check for plugin paths; answering it from the proxy can stall Kodi."""
    return 'plugin://{}/?action=video&id={}'.format(kodi.ADDON_ID, asset_id)


def place(asset):
    return ', '.join(p for p in (asset.get('city'), asset.get('country')) if p)


def asset_item(client, asset, size='preview'):
    label = when(asset['taken']) or asset['id']
    thumb = client.thumb_url(asset['id'])
    if asset['image']:
        url = client.photo_url(asset['id'], size)
    else:
        url = video_path(asset['id'])
    li = xbmcgui.ListItem(label, place(asset), path=url, offscreen=True)
    li.setArt({'thumb': thumb, 'icon': thumb, 'fanart': thumb})     # or skins load the original as a backdrop
    li.setContentLookup(False)
    li.setProperty('immich.id', asset['id'])
    if asset['taken']:
        li.setDateTime(asset['taken'].strftime('%Y-%m-%dT%H:%M:%S'))
    if asset['image']:
        li.setMimeType('image/jpeg')
        tag = li.getPictureInfoTag()
        if asset['taken']:
            tag.setDateTimeTaken(asset['taken'].strftime('%Y-%m-%dT%H:%M:%S'))
    else:
        li.setMimeType('video/mp4')
        li.setProperty('IsPlayable', 'true')
        tag = li.getVideoInfoTag()
        tag.setTitle(label)
        tag.setMediaType('video')
        if asset['duration']:
            tag.setDuration(asset['duration'])
    return li, url
