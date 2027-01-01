<img src="resources/icon.png" alt="Immich Viewer icon" width="128" align="right">

# Immich Viewer

View the photos and videos of your self-hosted [Immich](https://immich.app)
server on Kodi. Browse *On this day*, the timeline, people and pets, places,
albums and favourites, or search by description ("beach at sunset"). Or sit
back and watch them in Kodi's own slideshow, or as the screensaver.

View only: the add-on never changes anything on the server.

Needs Immich 2.0 or newer, and Kodi 23. For Kodi 22 there are the 0.3
versions, in the [`piers`](https://github.com/kel-mo/plugin.image.immich/tree/piers)
branch.

## Install

### Kodi 23

Version 1.0 isn't released yet. To try it:

1. Run `python3 build.py` in a checkout of this branch. It puts a zip in `dist/`.
2. In Kodi, turn on *Settings → System → Add-ons → Unknown sources*.
3. *Add-ons → Install from zip file* and pick that zip.

### Kodi 22

1. In Kodi, turn on *Settings → System → Add-ons → Unknown sources*.
2. Download the `repository.kelmo-<version>.zip` linked at the top of
   <https://kel-mo.github.io/repository.kelmo/>.
3. *Add-ons → Install from zip file* and pick that zip.
4. *Install from repository → kel-mo Add-on Repository → Picture add-ons →
   Immich Viewer → Install*.

## Sign in

1. In Immich, open *Account settings → API keys* and create a key. It needs
   at least `asset.read`, `asset.view`, `album.read` and `user.read`. Add
   `asset.download` for full resolution photos, `person.read` for people and
   `memory.read` for *On this day*.
2. Open Immich Viewer under *Pictures* in Kodi and choose *Sign in*, or open
   the add-on settings.
3. Enter your server address and the API key.

## Slideshow

Pick *Play slideshow* at the top of any list of photos, or from the context
menu of a year, month, person, place or album. *Shuffle everything* plays
random photos from the whole library.

It is Kodi's own slideshow, so its settings are Kodi's too: time per photo, pan
and zoom, shuffle and the date are under *Settings → Player → Pictures*. *Show
video files in listings*, under *Settings → Media → Pictures*, also decides
whether slideshows play videos.

Photos show at full resolution, which HDR photos need. If they load too slowly,
turn off *Full resolution* in the add-on's Browsing settings to use Immich's
previews. They play oldest first; *Photo order* there turns that around.

iPhone HEIC photos show as previews, unless Immich's administrator turns on
*Enable full-size image generation* under *Image Settings*.

## Screensaver

Pick Immich Viewer under *Settings → Interface → Screensaver*. It shows photos from
*On this day*, favourites, a search, the albums you choose, random albums or the
whole library. It leaves an open photo or a paused video on the screen.

## On the home screen

- Estuary: open *On this day* (or anything else) in the add-on, open its
  context menu and choose *Add to favourites*. It then shows under Home →
  Favourites.
- Skins with custom widgets: use `plugin://plugin.image.immich/?action=today`
  for a row of today's memories.
- The menu shows one of your photos with the folder's name over it, a new one
  each day. Turn it off with *Photo tiles* in the add-on's Browsing settings.

---

GPL-2.0-or-later. Not affiliated with the Immich project.
