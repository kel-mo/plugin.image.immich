<img src="resources/icon.png" alt="Immich Viewer icon" width="128" align="right">

# Immich Viewer

View the photos and videos of your self-hosted [Immich](https://immich.app)
server on Kodi. Browse *On this day*, the timeline, people and pets, places,
albums, favourites, partners' libraries, videos, tags, folders and the archive, or
search by description ("beach at sunset"). Or sit
back and watch them as a slideshow that crossfades and slowly pans and zooms
across each photo.

View only: the add-on never changes your photos or albums. The one thing it can
add is its own API key, when you sign in with a password.

Needs the latest Immich, 4.0.1 or newer, and Kodi 22.

## Install

1. In Kodi, turn on *Settings → System → Add-ons → Unknown sources*.
2. Download the `repository.kelmo-<version>.zip` linked at the top of
   <https://kel-mo.github.io/repository.kelmo/>.
3. *Add-ons → Install from zip file* and pick that zip.
4. *Install from repository → kel-mo Add-on Repository → Picture add-ons →
   Immich Viewer → Install*.

## Sign in

Open Immich Viewer under *Pictures* in Kodi, choose *Sign in* and enter your server
address. Then pick one:

- **Email and password.** Kodi uses them once to make its own API key, which can
  only read, and doesn't keep the password. The key is in Immich under *Account
  settings → API keys*; delete it there when you no longer need it.
- **API key**, also for those who sign in to Immich with OAuth / OIDC. In a
  browser, open *Account settings → API keys* and create a key. It needs at least
  `asset.read`, `asset.view`, `album.read` and `user.read`. Add `asset.download`
  for full resolution photos, `person.read` for people, `memory.read` for *On
  this day*, `partner.read` for partners, `tag.read` for tags and `folder.read` for
  folders.

## Slideshow

Pick *Play slideshow* at the top of any list of photos, or from the context
menu of a year, month, person, place or album. *Shuffle everything* plays random photos from the whole
library. During the slideshow:

| Key | Does |
|---|---|
| Left / Right | Previous / next |
| Select, Play, Pause | Pause or resume |
| Info | Caption, caption and photo details, or nothing |
| Back | Close |

Photos show at full resolution. If they load too slowly, turn off *Full
resolution* in the add-on settings to use Immich's previews. iPhone HEIC photos
show as previews, unless Immich's administrator turns on *Enable full-size image
generation* under *Image Settings*.

Photos play oldest first; *Photo order* turns that around. Time per photo,
crossfade, pan and zoom, shuffle and videos are also in the
add-on settings. *Smooth zoom* stops fine detail such as sand or leaves from
shimmering while photos zoom; it needs a Kodi build with mipmapped textures
(the `mipmap` texture attribute) and looks worse without one.

## On the home screen

- Estuary: open *On this day* (or anything else) in the add-on, open its
  context menu and choose *Add to favourites*. It then shows under Home →
  Favourites.
- Skins with custom widgets: use `plugin://plugin.image.immich/?action=today`
  for a row of today's memories.
- The menu shows one of your photos with the folder's name over it, a new one
  each day. Turn it off with *Photo tiles* in the add-on's Browsing settings.

---

GPL-2.0-or-later. The thumbhash decoder is ported from
[evanw/thumbhash](https://github.com/evanw/thumbhash) (MIT). Not affiliated with the
Immich project.
