# -*- coding: utf-8 -*-
"""Fanart that fits: a picture far from 16:9 sits whole and sharp on a blurred, darkened copy of itself,
instead of being cropped to fill the screen."""
import io

SCREEN = 16 / 9
SLACK = 0.1                              # how far from 16:9 a picture may be and still fill the screen as it is
DIM = 0.5                                # brightness of the blurred copy
BLUR = (96, 54)                          # the copy is blurred this small, then stretched: soft, and quick


def compose(data):
    """The fanart as JPEG bytes; the picture as it came when it fills the screen already or PIL is missing."""
    try:
        from PIL import Image, ImageEnhance, ImageFilter, ImageOps
    except ImportError:
        return data
    src = Image.open(io.BytesIO(data))
    icc = src.info.get('icc_profile') if src.mode in ('RGB', 'RGBA') else None   # kept for Kodi to convert
    im = ImageOps.exif_transpose(src).convert('RGB')
    w, h = im.size
    if abs(w / h - SCREEN) < SLACK:
        return data
    size = (round(h * SCREEN), h) if w / h < SCREEN else (w, round(w / SCREEN))   # the picture's own size: never enlarged
    back = ImageEnhance.Brightness(ImageOps.fit(im, BLUR, Image.LANCZOS).filter(ImageFilter.GaussianBlur(3))).enhance(DIM)
    back = back.resize(size, Image.BICUBIC)                      # blurred and dimmed small, then stretched: quick
    back.paste(im, ((size[0] - w) // 2, (size[1] - h) // 2))
    out = io.BytesIO()
    back.save(out, 'JPEG', quality=88, icc_profile=icc)
    return out.getvalue()
