# -*- coding: utf-8 -*-
import xbmc

if __name__ == '__main__':
    if not xbmc.getCondVisibility('Player.HasVideo | Window.IsActive(slideshow)'):
        xbmc.executebuiltin('SlideShow(plugin://plugin.image.immich/?action=screensaver,notrandom)')
