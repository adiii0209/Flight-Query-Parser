"""
Shrink photos before they are stored or put into a PDF.

A phone photo or screenshot is several MB, and reportlab stores a PNG almost raw, so one picture could make a
voucher 13 MB or more. A resized JPEG of the same picture is a few hundred KB and looks the same on screen and in print.
"""

import io

from PIL import Image, ImageOps

JPEG_QUALITY = 82


def compress_image(data: bytes, max_side: int) -> bytes:
    """
    Return the picture as a JPEG whose longest side is at most max_side pixels.

    Raises if data is not a readable image.
    """
    with Image.open(io.BytesIO(data)) as original:
        # Phones store rotation as a tag, which is lost on re-saving, so apply it to the pixels first.
        img = ImageOps.exif_transpose(original)
        img.thumbnail((max_side, max_side), Image.LANCZOS)
        if img.mode != "RGB":
            # JPEG has no transparency: lay the picture on white, otherwise clear areas turn black.
            rgba = img.convert("RGBA")
            img = Image.new("RGB", rgba.size, "white")
            img.paste(rgba, mask=rgba.getchannel("A"))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue()
