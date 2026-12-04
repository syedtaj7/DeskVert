"""Quick picture edits: rotate, flip, grayscale, resize, remove hidden info, stitch.

- rotl / rotr / rot180 / flip: turned the way you see the picture (the camera's
  orientation flag is applied first), saved in the same format.
- gray:   black and white (transparency kept).
- resize: smaller only: half size, or the long side to 1920 / 1280 / 1080 px.
- clean:  removes location, camera and other hidden details. JPG and PNG are
          cleaned without re-encoding (the picture data is copied byte for byte).
- stitch: several pictures, one under the other, in one long image.
- dpi:    sets the print resolution (72 to 600 dpi) without touching the pixels;
          JPG only has its header changed, so nothing is re-encoded.
- anim:   several pictures as one animated GIF.
- crop:   to a shape (square, 4:5, 16:9...), from the middle.
- passport: a 4×6 inch print sheet of passport photos (35×45 mm or 2×2 in).
- wmark:  a text watermark, across the middle or in the corner.

Camera details and color profiles are kept unless the edit is "clean". Every
result is opened again and compared with what was expected.
"""

from __future__ import annotations

import struct
from pathlib import Path

from PIL import Image, ImageOps

from ..errors import ConversionError, VerificationError
from ..paths import long_path
from . import progress

EDITABLE = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "BMP": ".bmp", "TIFF": ".tiff"}
RESIZE = {"Half size": 0.5, "1920 px": 1920, "1280 px": 1280, "1080 px": 1080}
ORIENTATION = 0x0112
PRIVATE_TAGS = {0x8825: "location", 0x010F: "camera maker", 0x0110: "camera model", 0x9003: "date taken",
                0x013B: "author", 0xA430: "owner", 0x8298: "copyright", 0x9286: "comment"}


def _open(src: Path) -> Image.Image:
    try:
        im = Image.open(long_path(src))
        im.load()
    except Exception as e:  # noqa: BLE001
        raise ConversionError(f"This picture can't be opened ({e}).") from e
    if im.format not in EDITABLE:
        raise ConversionError("This edit works on JPG, PNG, WEBP, BMP and TIFF pictures. Convert it to one of "
                              "those first.")
    return im


def _upright(im: Image.Image) -> Image.Image:
    """As you see it: the camera's orientation flag applied to the pixels."""
    return ImageOps.exif_transpose(im) or im


def _webp_lossless(src: Path) -> bool:
    with open(long_path(src), "rb") as f:
        head = f.read(64)
    return b"VP8L" in head


def _save(im: Image.Image, out: Path, fmt: str, src_im: Image.Image, src: Path, keep_meta: bool = True) -> None:
    kw: dict = {}
    icc = src_im.info.get("icc_profile")
    if icc and fmt != "BMP":
        kw["icc_profile"] = icc
    if keep_meta and fmt in ("JPEG", "WEBP", "PNG", "TIFF"):
        exif = src_im.getexif()
        if exif:
            exif[ORIENTATION] = 1  # the pixels are already upright
            kw["exif"] = exif.tobytes()
    if fmt == "JPEG":
        if im.mode not in ("RGB", "L", "CMYK"):
            im = im.convert("RGB")
        kw.update(quality=95, optimize=True)
    elif fmt == "WEBP":
        kw.update(lossless=True) if _webp_lossless(src) else kw.update(quality=95, method=4)
    elif fmt == "TIFF":
        kw.update(compression="tiff_lzw")
    elif fmt == "BMP" and im.mode not in ("RGB", "L", "P", "1"):
        im = im.convert("RGB")
    im.save(long_path(out), format=fmt, **kw)


def _lossless(fmt: str, src: Path) -> bool:
    return fmt in ("PNG", "BMP", "TIFF") or (fmt == "WEBP" and _webp_lossless(src))


def _verify(out: Path, want: Image.Image, fmt: str, src: Path) -> Image.Image:
    import numpy as np

    try:
        got = Image.open(long_path(out))
        got.load()
    except Exception as e:  # noqa: BLE001
        raise VerificationError(f"the new picture can't be opened: {e}") from e
    if got.size != want.size:
        raise VerificationError(f"the picture is {got.size[0]}×{got.size[1]}, expected {want.size[0]}×{want.size[1]}")
    mode = "RGBA" if "A" in want.getbands() else ("L" if want.mode in ("L", "1") else "RGB")
    a = np.asarray(got.convert(mode), dtype=np.float32)
    b = np.asarray(want.convert(mode), dtype=np.float32)
    if _lossless(fmt, src):
        if not np.array_equal(a, b):
            raise VerificationError("the pixels changed")
    else:
        mse = float(np.mean((a - b) ** 2))
        if mse > 0 and 10 * np.log10(255 ** 2 / mse) < 34:
            raise VerificationError("the picture lost too much quality")
    return got


def _transform(src: Path, out: Path, op: str, opts: dict) -> list[str]:
    im = _open(src)
    fmt = im.format
    up = _upright(im)
    if op == "rotl":
        res, what = up.transpose(Image.Transpose.ROTATE_90), "Turned 90° to the left"
    elif op == "rotr":
        res, what = up.transpose(Image.Transpose.ROTATE_270), "Turned 90° to the right"
    elif op == "rot180":
        res, what = up.transpose(Image.Transpose.ROTATE_180), "Turned upside down"
    elif op == "flip":
        res, what = up.transpose(Image.Transpose.FLIP_LEFT_RIGHT), "Mirrored left to right"
    elif op == "gray":
        alpha = up.getchannel("A") if "A" in up.getbands() else None
        res = ImageOps.grayscale(up)
        if alpha is not None:
            res.putalpha(alpha)
        what = "Black and white"
    elif op == "resize":
        choice = str(opts.get("size", "Half size"))
        if choice not in RESIZE:
            raise ConversionError(f"Unknown size: {choice}")
        w, h = up.size
        k = RESIZE[choice] if choice == "Half size" else RESIZE[choice] / max(w, h)
        if k >= 1:
            raise ConversionError(f"This picture is already {w}×{h} px, smaller than {choice}.")
        size = (max(1, round(w * k)), max(1, round(h * k)))
        # full color for resampling (a palette would band); saved in the same format
        work = up if up.mode in ("RGB", "RGBA", "L", "LA") else up.convert("RGBA" if "A" in up.getbands() else "RGB")
        res = work.resize(size, Image.Resampling.LANCZOS)
        what = f"Resized from {w}×{h} to {size[0]}×{size[1]} px"
    else:
        raise ConversionError(f"Unknown edit: {op}")
    _save(res, out, fmt, im, src)
    _verify(out, res, fmt, src)
    return [f"{what}. Checked: {res.size[0]}×{res.size[1]} px, saved as {EDITABLE[fmt][1:].upper()}."]


# ---------------------------------------------------------------- remove hidden info

def _jpeg_strip(data: bytes) -> bytes:
    """Drop EXIF/XMP (APP1), Photoshop/IPTC (APP13), comments and other app blocks;
    keep JFIF (APP0), the color profile (APP2) and Adobe color info (APP14).
    The compressed picture itself is copied unchanged."""
    if data[:2] != b"\xff\xd8":
        raise ConversionError("This JPG is damaged.")
    out = bytearray(b"\xff\xd8")
    i = 2
    while i < len(data):
        if data[i] != 0xFF:
            raise ConversionError("This JPG is damaged.")
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0xDA:  # start of scan: the rest is the picture
            out += data[i:]
            return bytes(out)
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            out += data[i:i + 2]
            i += 2
            continue
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        seg = data[i:i + 2 + length]
        drop = marker == 0xFE or (0xE1 <= marker <= 0xEF and marker not in (0xE2, 0xEE))
        if not drop:
            out += seg
        i += 2 + length
    raise ConversionError("This JPG is damaged.")


def _found(im: Image.Image) -> list[str]:
    exif = im.getexif()
    found = [name for tag, name in PRIVATE_TAGS.items() if tag in exif]
    try:
        gps = exif.get_ifd(0x8825)
        if gps and "location" not in found:
            found.insert(0, "location")
    except Exception:  # noqa: BLE001
        pass
    if im.info.get("xmp") or "XML:com.adobe.xmp" in im.info:
        found.append("XMP details")
    return found


def _clean(src: Path, out: Path) -> list[str]:
    im = _open(src)
    fmt = im.format
    found = _found(im)
    orient = im.getexif().get(ORIENTATION, 1)
    if fmt == "JPEG" and orient in (1, None):
        import numpy as np

        Path(long_path(out)).write_bytes(_jpeg_strip(Path(long_path(src)).read_bytes()))
        how = "The picture data was copied unchanged."
        got = Image.open(long_path(out))
        got.load()
        if got.size != im.size or not np.array_equal(np.asarray(got), np.asarray(im)):
            raise VerificationError("the picture changed while cleaning")
    elif fmt == "PNG":
        clean = _upright(im)
        clean.info = {}
        kw = {"icc_profile": im.info["icc_profile"]} if im.info.get("icc_profile") else {}
        clean.save(long_path(out), format="PNG", **kw)  # no text, EXIF or time chunks
        how = "Saved without the hidden details; every pixel is identical."
        got = _verify(out, clean, fmt, src)
    else:
        clean = _upright(im)
        _save(clean, out, fmt, im, src, keep_meta=False)
        how = "Saved again without the hidden details."
        got = _verify(out, clean, fmt, src)
    left = _found(got)
    if left:
        raise VerificationError(f"still contains: {', '.join(left)}")
    what = ", ".join(found) if found else "no camera or location details were found, but other hidden data"
    return [f"Removed: {what}. {how}"]


# ---------------------------------------------------------------- stitch

def _stitch(sources: list[Path], out: Path) -> list[str]:
    ims = []
    for done, s in enumerate(sources):
        progress.step(done, len(sources), 0.0, 0.6)
        im = _open(s)
        ims.append(_upright(im).convert("RGBA" if "A" in im.getbands() else "RGB"))
    width = min(2400, max(i.width for i in ims))
    scaled = [i if i.width == width else i.resize((width, max(1, round(i.height * width / i.width))),
                                                     Image.Resampling.LANCZOS) for i in ims]
    height = sum(i.height for i in scaled)
    jpg = out.suffix.lower() == ".jpg"
    if jpg and height > 65000:
        raise ConversionError("Together these pictures are too tall for one JPG. Select fewer pictures.")
    if height > 120_000:
        raise ConversionError("Together these pictures are too tall for one image. Select fewer pictures.")
    alpha = any(i.mode == "RGBA" for i in scaled) and not jpg
    sheet = Image.new("RGBA" if alpha else "RGB", (width, height), (255, 255, 255, 0) if alpha else (255, 255, 255))
    y = 0
    for i in scaled:
        sheet.paste(i.convert(sheet.mode), (0, y))
        y += i.height
    if jpg:
        sheet.save(long_path(out), format="JPEG", quality=92, optimize=True)
    else:
        sheet.save(long_path(out), format="PNG")
    _verify(out, sheet, "JPEG" if jpg else "PNG", out)
    return [f"Checked: {len(ims)} pictures, one under the other, {width}×{height} px."]


# ---------------------------------------------------------------- print resolution (DPI)

DPI_FORMATS = {"JPEG", "PNG", "TIFF", "BMP"}


def _jpeg_set_dpi(data: bytes, dpi: int) -> bytes:
    """Change the JFIF density (and EXIF resolution, if present) in place; the picture data is untouched."""
    if data[:2] != b"\xff\xd8":
        raise ConversionError("This JPG is damaged.")
    out = bytearray(data)
    i, has_jfif = 2, False
    while i + 4 <= len(out) and out[i] == 0xFF and out[i + 1] != 0xDA:
        marker = out[i + 1]
        length = struct.unpack(">H", out[i + 2:i + 4])[0]
        seg = i + 4
        if marker == 0xE0 and out[seg:seg + 5] == b"JFIF\0":
            out[seg + 7] = 1  # dots per inch
            out[seg + 8:seg + 12] = struct.pack(">HH", dpi, dpi)
            has_jfif = True
        elif marker == 0xE1 and out[seg:seg + 6] == b"Exif\0\0":
            tiff = seg + 6
            end = "<" if out[tiff:tiff + 2] == b"II" else ">"
            ifd = tiff + struct.unpack(end + "I", out[tiff + 4:tiff + 8])[0]
            n = struct.unpack(end + "H", out[ifd:ifd + 2])[0]
            for k in range(n):
                e = ifd + 2 + 12 * k
                tag, typ = struct.unpack(end + "HH", out[e:e + 4])
                if tag in (0x011A, 0x011B) and typ == 5:
                    off = tiff + struct.unpack(end + "I", out[e + 8:e + 12])[0]
                    out[off:off + 8] = struct.pack(end + "II", dpi, 1)
                elif tag == 0x0128 and typ == 3:
                    out[e + 8:e + 10] = struct.pack(end + "H", 2)  # inches
        i = seg + length - 2
    if not has_jfif:
        app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0\x01\x01\x01" + struct.pack(">HH", dpi, dpi) + b"\0\0"
        out[2:2] = app0
    return bytes(out)


def _set_dpi(src: Path, out: Path, opts: dict) -> list[str]:
    import numpy as np

    try:
        dpi = int(str(opts.get("dpi", "300")).split()[0])
    except ValueError:
        dpi = 300
    if not 50 <= dpi <= 1200:
        raise ConversionError("Choose between 50 and 1200 dpi.")
    im = _open(src)
    fmt = im.format
    if fmt not in DPI_FORMATS:
        raise ConversionError("Print resolution can be set for JPG, PNG, TIFF and BMP pictures.")
    if fmt == "JPEG":
        Path(long_path(out)).write_bytes(_jpeg_set_dpi(Path(long_path(src)).read_bytes(), dpi))
        how = "Only the header changed; the picture wasn't re-encoded."
    else:
        kw = {"dpi": (dpi, dpi)}
        if im.info.get("icc_profile"):
            kw["icc_profile"] = im.info["icc_profile"]
        if fmt == "TIFF":
            kw["compression"] = "tiff_lzw"
        im.save(long_path(out), format=fmt, **kw)
        how = "Every pixel is identical."
    got = Image.open(long_path(out))
    got.load()
    if got.size != im.size or not np.array_equal(np.asarray(got), np.asarray(im)):
        raise VerificationError("the picture changed")
    have = got.info.get("dpi", (0, 0))
    if round(float(have[0])) != dpi:
        raise VerificationError("the resolution wasn't saved")
    w, h = im.size
    return [f"Set to {dpi} dpi: prints at {w / dpi * 2.54:.1f} \u00d7 {h / dpi * 2.54:.1f} cm. {how}"]


# ---------------------------------------------------------------- animated GIF

def _anim(sources: list[Path], out: Path, opts: dict) -> list[str]:
    try:
        secs = float(str(opts.get("delay", "1 s")).split()[0])
    except ValueError:
        secs = 1.0
    frames = []
    size = None
    for done, s in enumerate(sources):
        progress.step(done, len(sources), 0.0, 0.7)
        im = _upright(_open(s)).convert("RGBA")
        if size is None:
            k = min(1.0, 800 / max(im.size))  # GIFs stay small enough to share
            size = (max(1, round(im.width * k)), max(1, round(im.height * k)))
        fit = ImageOps.contain(im, size, Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", size, (255, 255, 255, 255))
        canvas.alpha_composite(fit, ((size[0] - fit.width) // 2, (size[1] - fit.height) // 2))
        frames.append(canvas.convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT,
                                                     dither=Image.Dither.FLOYDSTEINBERG))
    frames[0].save(long_path(out), "GIF", save_all=True, append_images=frames[1:], duration=int(secs * 1000),
                   loop=0, optimize=False, disposal=1)
    with Image.open(long_path(out)) as g:
        if getattr(g, "n_frames", 1) != len(frames) or g.size != size:
            raise VerificationError("frames are missing from the GIF")
    return [f"Checked: {len(frames)} pictures, {secs:g} s each, {size[0]}\u00d7{size[1]} px, looping."]



# ---------------------------------------------------------------- crop, passport sheet, watermark

RATIOS = {"1:1 square": (1, 1), "4:5 portrait": (4, 5), "3:2 photo": (3, 2), "16:9 wide": (16, 9),
          "9:16 story": (9, 16), "A4 page": (210, 297)}


def _crop_box(w: int, h: int, rw: int, rh: int) -> tuple[int, int, int, int]:
    """The largest centred rectangle of ratio rw:rh inside w×h."""
    if w * rh > h * rw:  # too wide: trim the sides
        nw = max(1, round(h * rw / rh))
        x = (w - nw) // 2
        return x, 0, x + nw, h
    nh = max(1, round(w * rh / rw))
    y = (h - nh) // 2
    return 0, y, w, y + nh


def _crop(src: Path, out: Path, opts: dict) -> list[str]:
    choice = str(opts.get("ratio", "1:1 square"))
    if choice not in RATIOS:
        raise ConversionError(f"Unknown shape: {choice}")
    im = _open(src)
    fmt = im.format
    up = _upright(im)
    w, h = up.size
    box = _crop_box(w, h, *RATIOS[choice])
    if (box[2] - box[0], box[3] - box[1]) == (w, h):
        raise ConversionError(f"This picture is already {choice.split()[0]}.")
    res = up.crop(box)
    _save(res, out, fmt, im, src)
    _verify(out, res, fmt, src)
    return [f"Cropped to {choice} from the middle: {w}×{h} → {res.size[0]}×{res.size[1]} px. Saved as "
            f"{EDITABLE[fmt][1:].upper()}."]


# Print sheets at 300 dpi on 4×6 inch photo paper: (photo w, h in px, columns, rows, sheet w, h)
PASSPORT = {"35×45 mm (India, UK, EU)": (413, 531, 4, 2, 1800, 1200),
            "2×2 inch (US)": (600, 600, 2, 3, 1200, 1800)}


def _passport(src: Path, out: Path, opts: dict) -> list[str]:
    from PIL import ImageDraw

    choice = str(opts.get("size", next(iter(PASSPORT))))
    if choice not in PASSPORT:
        raise ConversionError(f"Unknown photo size: {choice}")
    pw, ph, cols, rows, sw, sh = PASSPORT[choice]
    im = _open(src)
    up = _upright(im).convert("RGB")
    w, h = up.size
    if min(w, h) < 200:
        raise ConversionError(f"This picture is only {w}×{h} px: too small to print a sharp passport photo.")
    photo = up.crop(_crop_box(w, h, pw, ph)).resize((pw, ph), Image.Resampling.LANCZOS)
    sheet = Image.new("RGB", (sw, sh), "white")
    gx = (sw - cols * pw) // (cols + 1)
    gy = (sh - rows * ph) // (rows + 1)
    draw = ImageDraw.Draw(sheet)
    spots = []
    for r in range(rows):
        for c in range(cols):
            x, y = gx + c * (pw + gx), gy + r * (ph + gy)
            sheet.paste(photo, (x, y))
            spots.append((x, y))
            if gx or gy:  # thin grey frame to cut along
                draw.rectangle([x - 1, y - 1, x + pw, y + ph], outline=(200, 200, 200))
    sheet.save(long_path(out), "JPEG", quality=95, dpi=(300, 300), subsampling=0)
    with Image.open(long_path(out)) as back:
        back.load()
        if back.size != (sw, sh):
            raise VerificationError("the sheet has the wrong size")
        dpi = back.info.get("dpi", (0, 0))
        if round(dpi[0]) != 300:
            raise VerificationError("the print resolution wasn't saved")
        import numpy as np

        a = np.asarray(back.crop((spots[0][0], spots[0][1], spots[0][0] + pw, spots[0][1] + ph)), np.float32)
        b = np.asarray(photo, np.float32)
        if 10 * np.log10(255 ** 2 / max(1e-6, float(np.mean((a - b) ** 2)))) < 34:
            raise VerificationError("the photos on the sheet lost too much quality")
    n = cols * rows
    return [f"Checked: {n} photos of {choice.split(' (')[0]} on a 4×6 inch sheet, 300 dpi.",
            "Print at 100 % (actual size) on 4×6 photo paper. Make sure the face is centred and the background "
            "plain: the photo is cropped from the middle."]


def _font(px: int):
    from PIL import ImageFont

    import os

    for name in ("segoeuib.ttf", "arialbd.ttf", "arial.ttf"):
        path = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts" / name
        if path.exists():
            return ImageFont.truetype(str(path), px)
    return ImageFont.load_default(px)


def _watermark(src: Path, out: Path, opts: dict) -> list[str]:
    from PIL import ImageDraw

    text = " ".join(str(opts.get("text", "")).split())
    if not text:
        raise ConversionError("Type the watermark text.")
    where = str(opts.get("position", "Across the middle"))
    opacity = max(5, min(80, int(opts.get("opacity", 30))))
    im = _open(src)
    fmt = im.format
    up = _upright(im)
    base = up.convert("RGBA")
    w, h = base.size
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    alpha = round(255 * opacity / 100)
    if where == "Across the middle":
        size = max(12, int(min(w, h) / max(4, len(text) * 0.55)))
        f = _font(size)
        x0, y0, x1, y1 = draw.textbbox((0, 0), text, font=f)
        tile = Image.new("RGBA", (x1 - x0 + 8, y1 - y0 + 8), (0, 0, 0, 0))
        ImageDraw.Draw(tile).text((4 - x0, 4 - y0), text, font=f, fill=(255, 255, 255, alpha),
                                  stroke_width=max(1, size // 30), stroke_fill=(0, 0, 0, alpha))
        tile = tile.rotate(30, expand=True, resample=Image.Resampling.BICUBIC)
        layer.alpha_composite(tile, ((w - tile.width) // 2, (h - tile.height) // 2))
    else:
        size = max(12, min(w, h) // 22)
        f = _font(size)
        x0, y0, x1, y1 = draw.textbbox((0, 0), text, font=f)
        pad = size // 2
        draw.text((w - (x1 - x0) - pad - x0, h - (y1 - y0) - pad - y0), text, font=f, fill=(255, 255, 255, alpha),
                  stroke_width=max(1, size // 18), stroke_fill=(0, 0, 0, alpha))
    res = Image.alpha_composite(base, layer)
    if "A" not in up.getbands():
        res = res.convert("RGB" if up.mode != "L" else "L")
    _save(res, out, fmt, im, src)
    with Image.open(long_path(out)) as back:
        back.load()
        if back.size != up.size:
            raise VerificationError("the picture changed size")
        if back.convert("RGB").tobytes() == up.convert("RGB").tobytes():
            raise VerificationError("the watermark isn't on the picture")
    return [f"Watermark “{text}” ({where.lower()}, {opacity} % strength). Saved as "
            f"{EDITABLE[fmt][1:].upper()}, same size."]


# ---------------------------------------------------------------- picture to SVG (traced into shapes)

TRACE_MAX = 1400  # longest side traced, in pixels: bigger pictures are made smaller first (quick, sensible files)
TRACE_DETAIL = {  # vtracer settings per kind of picture
    "Logo or icon": dict(filter_speckle=8, color_precision=5, layer_difference=32, corner_threshold=60),
    "Drawing": dict(filter_speckle=4, color_precision=6, layer_difference=16, corner_threshold=60),
    "Photo (big file)": dict(filter_speckle=2, color_precision=8, layer_difference=10, corner_threshold=90),
}


def _trace(src: Path, out: Path, opts: dict) -> list[str]:
    """The picture traced into filled shapes (vtracer): sharp at any size, for logos, icons and drawings."""
    import io

    import numpy as np
    import vtracer

    im = _upright(_open(src)).convert("RGBA")
    notes: list[str] = []
    if max(im.size) > TRACE_MAX:
        k = TRACE_MAX / max(im.size)
        im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
        notes.append(f"Traced at {im.width}×{im.height} px (made smaller first; an SVG has no fixed size).")
    detail = str(opts.get("detail", "Logo or icon"))
    bw = str(opts.get("style", "Colour")) == "Black and white"
    if bw:  # black ink on white paper: see-through parts are paper, not ink
        paper = Image.new("RGBA", im.size, "white")
        paper.alpha_composite(im)
        im = paper.convert("L").point(lambda v: 255 if v > 127 else 0).convert("RGBA")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    svg = vtracer.convert_raw_image_to_svg(buf.getvalue(), img_format="png",
                                           colormode="binary" if bw else "color", hierarchical="stacked",
                                           mode="spline", **TRACE_DETAIL.get(detail, TRACE_DETAIL["Logo or icon"]))
    if "<path" not in svg:
        raise ConversionError("Nothing could be traced in this picture (it may be blank).")
    Path(long_path(out)).write_text(svg, encoding="utf-8")

    # check: drawn again, the SVG must look like the picture (both on white, compared small)
    from types import SimpleNamespace

    from .image import _open_svg

    drawn = _open_svg(out, SimpleNamespace(add=lambda *_a: None)).frames[0]
    size = (min(256, im.width), max(1, round(min(256, im.width) * im.height / im.width)))

    def flat(pic):
        white = Image.new("RGBA", pic.size, "white")
        white.alpha_composite(pic.convert("RGBA"))
        out_pic = white.convert("L" if bw else "RGB").resize(size, Image.BILINEAR)
        return np.asarray(out_pic, dtype=np.int16)

    diff = float(np.abs(flat(drawn) - flat(im)).mean())
    if diff > 30:  # e.g. smooth shading with no edges: it comes out as one flat shape
        raise ConversionError("The traced drawing doesn't look enough like this picture (smooth shading can't be "
                              "traced into shapes). Tracing works best on logos, icons and drawings.")
    shapes = svg.count("<path")
    kb = Path(long_path(out)).stat().st_size / 1024
    notes.insert(0, f"Checked: {shapes:,} shape{'s' if shapes != 1 else ''}, drawn again and compared with the "
                    f"picture; {kb:,.0f} KB.")
    if detail.startswith("Photo"):
        notes.append("Photos make big SVG files with many shapes; logos and drawings work best.")
    return notes


def convert(sources: list[Path], out: Path, fmt: str, opts: dict) -> list[str]:
    if fmt == "svg":
        return _trace(sources[0], out, opts)
    if fmt == "crop":
        return _crop(sources[0], out, opts)
    if fmt == "passport":
        return _passport(sources[0], out, opts)
    if fmt == "wmark":
        return _watermark(sources[0], out, opts)
    if fmt == "dpi":
        return _set_dpi(sources[0], out, opts)
    if fmt == "anim":
        if len(sources) < 2:
            raise ConversionError("Select two or more pictures for an animation.")
        return _anim(sources, out, opts)
    if fmt == "stitch":
        if len(sources) < 2:
            raise ConversionError("Select two or more pictures to stitch.")
        return _stitch(sources, out)
    if fmt == "clean":
        return _clean(sources[0], out)
    return _transform(sources[0], out, fmt, opts)

