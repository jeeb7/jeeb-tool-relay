"""The player's profile settings: name colour and picture (no window code here).

The picture is made small on this computer before it is sent: turned the right way up (EXIF),
first frame only, centre-cropped square and resized to 128x128 PNG. Pillow does that; it is
imported only when a picture is chosen, so the rest of the app works without it.
"""

import io
import os

from .overlay_core import COLOR_HEX, COLOR_KEYS

AVATAR_PX = 128
MAX_UPLOAD = 300 * 1024  # the relay's limit
MAX_SOURCE_BYTES = 25 * 1024 * 1024  # don't even open bigger files
PICTURE_TYPES = (("Pictures", "*.png *.jpg *.jpeg *.gif *.webp"), ("All files", "*.*"))

COLOR_NOTE = "Discord shows your name in this colour (on computers; its phone app shows it plain)."
PICTURE_SAVED = "Picture updated — Discord shows it on your next message."
NO_PILLOW = (
    "Setting a picture needs the Pillow image library, which this copy of the app doesn't include.\n\n"
    "Get the latest build of Jeeb Tool Relay, or run  pip install pillow  if you start it from source."
)


class PictureError(Exception):
    """A message for the player about the chosen picture."""


class PillowMissing(PictureError):
    pass


def color_key_for_hex(hex_color):
    """"blue" for "#01A2FF" (any case); "" when it isn't one of the colours."""
    if not isinstance(hex_color, str):
        return ""
    want = hex_color.upper()
    return next((k for k in COLOR_KEYS if COLOR_HEX[k] == want), "")


def color_label(key):
    return key.capitalize() if key in COLOR_HEX else "Default"


def pillow_available():
    try:
        import PIL.Image  # noqa: F401
    except Exception:
        return False
    return True


def prepare_avatar(path):
    """The picture at path as 128x128 PNG bytes. Raises PictureError (or PillowMissing)."""
    try:
        from PIL import Image, ImageOps
    except Exception:
        raise PillowMissing(NO_PILLOW) from None
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise PictureError(f"Couldn't open that file ({e.strerror or e}).") from None
    if size > MAX_SOURCE_BYTES:
        raise PictureError("That file is too big. Pick a picture under 25 MB.")
    try:
        with Image.open(path) as im:
            try:
                im.seek(0)  # animated GIF/WebP: the first frame
            except EOFError:
                pass
            im.load()
            frame = ImageOps.exif_transpose(im) or im
            frame = frame.convert("RGBA")
    except Image.DecompressionBombError:
        raise PictureError("That picture is far too large. Pick a smaller one.") from None
    except Exception:
        raise PictureError("That file isn't a picture this app can read (use PNG, JPEG, GIF or WebP).") from None
    w, h = frame.size
    if w < 1 or h < 1:
        raise PictureError("That picture is empty.")
    side = min(w, h)
    left, top = (w - side) // 2, (h - side) // 2
    frame = frame.crop((left, top, left + side, top + side))
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    frame = frame.resize((AVATAR_PX, AVATAR_PX), resample)
    out = io.BytesIO()
    frame.save(out, format="PNG", optimize=True)
    data = out.getvalue()
    if len(data) > MAX_UPLOAD:  # can't happen at 128x128, but the relay would refuse it
        raise PictureError("That picture is still too big after shrinking it.")
    return data


def friendly_error(err, what="That"):
    """A RelayError ("413 too big", "Can't reach relay (...)", ...) in plain words."""
    text = str(err)
    code = text.split(" ", 1)[0]
    return {
        "400": "The relay didn't accept that colour.",
        "403": "Your account isn't allowed to change this.",
        "413": "That picture is too big for the relay (max 300 KB).",
        "415": "The relay says that isn't a PNG, JPEG, GIF or WebP picture.",
        "429": "Too many picture changes. Try again in an hour.",
    }.get(code, f"{what} didn't work: {text}")
