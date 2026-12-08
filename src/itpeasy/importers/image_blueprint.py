"""Deterministic bitmap layout analyzer, visual ruler, icon cropper, and HTML-vs-source diff engine.

Why this module exists:
    Multimodal LLMs understand HMI semantics well ("header + 7-row table + 4 motor
    buttons + bottom nav") but cannot estimate exact pixel heights, margins, or hex
    colors from a raw PNG screenshot. Left unguided, they guess arbitrary CSS values
    (e.g. ``min-height: 52px``), leaving huge blank bands and distorted proportions.

    This module replaces visual guesswork with deterministic pixel measurements:
    1. ``inspect_image_size`` & ``suggest_hmi_canvases`` enforce explicit target HMI
       canvas resolution (never silently assuming ``1024x768`` when ambiguous).
    2. ``analyze_image_blueprint`` normalizes the source image to the confirmed
       ``(target_w, target_h)``, extracts dominant color palette, horizontal bands,
       vertical column splits, and major rectangular regions, and renders an
       ``annotated_ruler.png`` with pixel coordinate axes.
    3. ``crop_image_regions`` extracts non-standard icons/logos/diagrams directly
       from the normalized source PNG into ``assets/*.png`` so they become native
       ITP ``GraphicsView`` widgets instead of hallucinated SVGs.
    4. ``compare_rendered_vs_source`` diffs the headless-browser HTML render against
       the normalized source image globally and by grid/band, producing exact
       coordinates of worst mismatched zones plus a 3-panel visual comparison PNG.

    Uses Pillow (``PIL``) when installed for full format support (PNG/JPEG/WEBP/BMP)
    and fast Lanczos scaling, with a zero-dependency stdlib PNG fallback so the
    package keeps its zero-required-dependency core invariant.
"""

from __future__ import annotations

from collections import Counter, deque
from pathlib import Path
import re
import struct
from typing import Any
import zlib

try:  # Optional acceleration; core package remains zero-required-dependency.
    from PIL import Image as _PILImage, ImageDraw as _PILImageDraw
except Exception:  # pragma: no cover
    _PILImage = None
    _PILImageDraw = None


#: Standard Inovance InoTouchPad HMI screen resolutions: ``(width, height, label)``.
STANDARD_HMI_CANVASES: tuple[tuple[int, int, str], ...] = (
    (480, 272, '4.3" (16:9)'),
    (800, 480, '7" (5:3)'),
    (1024, 600, '7"/10" (17:10)'),
    (1024, 768, '10"/15" (4:3)'),
    (1280, 800, '10"/12" (16:10)'),
    (1920, 1080, '15"/21" (16:9)'),
)

_SAFE_CROP_NAME_RE = re.compile(r"[^0-9A-Za-z_-]+")


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(r))):02X}{max(0, min(255, int(g))):02X}{max(0, min(255, int(b))):02X}"


# ---------------------------------------------------------------------------
# Pure-stdlib PNG fallback (zero external dependencies)
# ---------------------------------------------------------------------------

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _read_png_stdlib(path: Path) -> tuple[int, int, bytes]:
    raw = path.read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"Non-PNG image requires Pillow to decode: {path}")
    pos = 8
    width = height = bit_depth = color_type = 0
    idat = bytearray()
    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        chunk = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(
                ">IIBBBBB", chunk[:13]
            )
            if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
                raise ValueError(
                    f"Unsupported PNG color_type={color_type}/bit_depth={bit_depth} without Pillow."
                )
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid PNG dimensions in {path}")
    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    decompressed = zlib.decompress(bytes(idat))
    out = bytearray(width * height * 3)
    prev_row = bytearray(stride)
    in_pos = 0
    for y in range(height):
        flt = decompressed[in_pos]
        in_pos += 1
        row = bytearray(decompressed[in_pos : in_pos + stride])
        in_pos += stride
        if flt == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif flt == 2:
            for i in range(stride):
                row[i] = (row[i] + prev_row[i]) & 0xFF
        elif flt == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif flt == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up = prev_row[i]
                up_left = prev_row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(left, up, up_left)) & 0xFF
        prev_row = row
        dst_off = y * width * 3
        if bpp == 3:
            out[dst_off : dst_off + width * 3] = row
        else:
            for x in range(width):
                s = x * 4
                d = dst_off + x * 3
                out[d] = row[s]
                out[d + 1] = row[s + 1]
                out[d + 2] = row[s + 2]
    return width, height, bytes(out)


def _write_png_stdlib(path: Path, width: int, height: int, rgb: bytes) -> Path:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    stride = width * 3
    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)
        start = y * stride
        raw_rows.extend(rgb[start : start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    payload = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _resize_rgb_nearest(
    src_w: int, src_h: int, rgb: bytes, dst_w: int, dst_h: int
) -> bytes:
    if src_w == dst_w and src_h == dst_h:
        return rgb
    out = bytearray(dst_w * dst_h * 3)
    src_stride = src_w * 3
    for y in range(dst_h):
        sy = min(src_h - 1, int(y * src_h / dst_h))
        srow = sy * src_stride
        drow = y * dst_w * 3
        for x in range(dst_w):
            sx = min(src_w - 1, int(x * src_w / dst_w))
            si = srow + sx * 3
            di = drow + x * 3
            out[di] = rgb[si]
            out[di + 1] = rgb[si + 1]
            out[di + 2] = rgb[si + 2]
    return bytes(out)


def _load_rgb(path: Path) -> tuple[int, int, bytes]:
    if _PILImage is not None:
        with _PILImage.open(path) as im:
            rgb_im = im.convert("RGB")
            return int(rgb_im.width), int(rgb_im.height), rgb_im.tobytes()
    return _read_png_stdlib(path)


def _save_rgb_png(path: Path, width: int, height: int, rgb: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if _PILImage is not None:
        im = _PILImage.frombytes("RGB", (int(width), int(height)), rgb)
        im.save(path, format="PNG")
        return path
    return _write_png_stdlib(path, width, height, rgb)


def _resize_rgb(
    src_w: int, src_h: int, rgb: bytes, dst_w: int, dst_h: int
) -> bytes:
    if src_w == dst_w and src_h == dst_h:
        return rgb
    if _PILImage is not None:
        im = _PILImage.frombytes("RGB", (int(src_w), int(src_h)), rgb)
        resampling = getattr(getattr(_PILImage, "Resampling", _PILImage), "LANCZOS", 1)
        resized = im.resize((int(dst_w), int(dst_h)), resampling)
        return resized.tobytes()
    return _resize_rgb_nearest(src_w, src_h, rgb, dst_w, dst_h)


def _crop_rgb_rect(
    src_w: int, src_h: int, rgb: bytes, x0: int, y0: int, cw: int, ch: int
) -> bytes:
    stride = src_w * 3
    out = bytearray(cw * ch * 3)
    row_len = cw * 3
    for row_idx in range(ch):
        s_off = (y0 + row_idx) * stride + x0 * 3
        d_off = row_idx * row_len
        out[d_off : d_off + row_len] = rgb[s_off : s_off + row_len]
    return bytes(out)


def _detect_outer_margin_crop(
    width: int, height: int, rgb: bytes
) -> tuple[int, int, int, int] | None:
    """Conservatively detect solid uniform outer letterbox/bezel bars around a screenshot.

    Only trims edges that are strictly uniform solid color (zero text/icons/borders),
    thick enough to be a capture letterbox (>= 4% of dimension), and near-black or
    near-white (or symmetric opposite-edge uniform bars), leaving >= 50% area intact.
    """
    if width < 120 or height < 120:
        return None
    stride = width * 3
    sx_list = list(range(0, width, max(1, width // 64)))
    sy_list = list(range(0, height, max(1, height // 64)))

    def row_uniform_rgb(y: int) -> tuple[int, int, int] | None:
        row = y * stride
        i0 = row + sx_list[0] * 3
        r0, g0, b0 = rgb[i0], rgb[i0 + 1], rgb[i0 + 2]
        for x in sx_list[1:]:
            i = row + x * 3
            if (
                abs(rgb[i] - r0) > 10
                or abs(rgb[i + 1] - g0) > 10
                or abs(rgb[i + 2] - b0) > 10
            ):
                return None
        return (r0, g0, b0)

    def col_uniform_rgb(x: int) -> tuple[int, int, int] | None:
        cx = x * 3
        i0 = sy_list[0] * stride + cx
        r0, g0, b0 = rgb[i0], rgb[i0 + 1], rgb[i0 + 2]
        for y in sy_list[1:]:
            i = y * stride + cx
            if (
                abs(rgb[i] - r0) > 10
                or abs(rgb[i + 1] - g0) > 10
                or abs(rgb[i + 2] - b0) > 10
            ):
                return None
        return (r0, g0, b0)

    def is_bar_color(col: tuple[int, int, int]) -> bool:
        r, g, b = col
        # Pure/near-black or pure/near-white capture letterbox bars
        return (r <= 18 and g <= 18 and b <= 18) or (r >= 248 and g >= 248 and b >= 248)

    def scan_rows(start: int, stop: int, step: int) -> tuple[int, tuple[int, int, int] | None]:
        ref = row_uniform_rgb(start)
        if ref is None:
            return 0, None
        cnt = 0
        for y in range(start, stop, step):
            u = row_uniform_rgb(y)
            if u is None or (
                abs(u[0] - ref[0]) > 10 or abs(u[1] - ref[1]) > 10 or abs(u[2] - ref[2]) > 10
            ):
                break
            cnt += 1
        return cnt, ref

    def scan_cols(start: int, stop: int, step: int) -> tuple[int, tuple[int, int, int] | None]:
        ref = col_uniform_rgb(start)
        if ref is None:
            return 0, None
        cnt = 0
        for x in range(start, stop, step):
            u = col_uniform_rgb(x)
            if u is None or (
                abs(u[0] - ref[0]) > 10 or abs(u[1] - ref[1]) > 10 or abs(u[2] - ref[2]) > 10
            ):
                break
            cnt += 1
        return cnt, ref

    top, c_top = scan_rows(0, height // 3, 1)
    bot, c_bot = scan_rows(height - 1, height - 1 - height // 3, -1)
    left, c_left = scan_cols(0, width // 3, 1)
    right, c_right = scan_cols(width - 1, width - 1 - width // 3, -1)

    min_v = max(16, int(height * 0.04))
    min_h = max(16, int(width * 0.04))

    def colors_close(a: tuple[int, int, int] | None, b: tuple[int, int, int] | None) -> bool:
        if a is None or b is None:
            return False
        return abs(a[0] - b[0]) <= 12 and abs(a[1] - b[1]) <= 12 and abs(a[2] - b[2]) <= 12

    sym_v = top >= min_v and bot >= min_v and colors_close(c_top, c_bot)
    sym_h = left >= min_h and right >= min_h and colors_close(c_left, c_right)

    trim_t = top if (top >= min_v and (sym_v or (c_top and is_bar_color(c_top)))) else 0
    trim_b = bot if (bot >= min_v and (sym_v or (c_bot and is_bar_color(c_bot)))) else 0
    trim_l = left if (left >= min_h and (sym_h or (c_left and is_bar_color(c_left)))) else 0
    trim_r = right if (right >= min_h and (sym_h or (c_right and is_bar_color(c_right)))) else 0

    if trim_t == 0 and trim_b == 0 and trim_l == 0 and trim_r == 0:
        return None
    nw = width - trim_l - trim_r
    nh = height - trim_t - trim_b
    if nw < int(width * 0.5) or nh < int(height * 0.5):
        return None
    return (trim_l, trim_t, nw, nh)


def _sample_edge_backdrop_rgb(width: int, height: int, rgb: bytes) -> tuple[int, int, int]:
    """Pick the dominant border pixel color for clean contain-fit letterboxing."""
    c: Counter[tuple[int, int, int]] = Counter()
    stride = width * 3
    for x in range(0, width, max(1, width // 48)):
        for y in (0, height - 1):
            i = y * stride + x * 3
            c[_quantize_color(rgb[i], rgb[i + 1], rgb[i + 2], step=8)] += 1
    for y in range(0, height, max(1, height // 48)):
        for x in (0, width - 1):
            i = y * stride + x * 3
            c[_quantize_color(rgb[i], rgb[i + 1], rgb[i + 2], step=8)] += 1
    return c.most_common(1)[0][0] if c else (240, 242, 245)


def _resize_contain_rgb(
    src_w: int, src_h: int, rgb: bytes, dst_w: int, dst_h: int
) -> tuple[bytes, dict[str, int]]:
    """Proportional contain-fit onto ``(dst_w, dst_h)`` without distorting circles/icons."""
    scale = min(dst_w / float(src_w), dst_h / float(src_h))
    fw = max(1, min(dst_w, int(round(src_w * scale))))
    fh = max(1, min(dst_h, int(round(src_h * scale))))
    ox = (dst_w - fw) // 2
    oy = (dst_h - fh) // 2

    fitted = _resize_rgb(src_w, src_h, rgb, fw, fh)
    br, bg, bb = _sample_edge_backdrop_rgb(src_w, src_h, rgb)
    canvas = bytearray([br, bg, bb] * (dst_w * dst_h))
    dst_stride = dst_w * 3
    src_stride = fw * 3
    for y in range(fh):
        d_off = (oy + y) * dst_stride + ox * 3
        s_off = y * src_stride
        canvas[d_off : d_off + src_stride] = fitted[s_off : s_off + src_stride]
    return bytes(canvas), {"x": ox, "y": oy, "width": fw, "height": fh}


# ---------------------------------------------------------------------------
# Resolution inspection & standard HMI canvas suggestions
# ---------------------------------------------------------------------------

def inspect_image_size(path: Path) -> tuple[int, int]:
    """Return ``(width, height)`` of a local image file."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Source image not found: {p}")
    if _PILImage is not None:
        with _PILImage.open(p) as im:
            return int(im.width), int(im.height)
    head = p.read_bytes()[:24]
    if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
        w, h = struct.unpack(">II", head[16:24])
        return int(w), int(h)
    w, h, _ = _read_png_stdlib(p)
    return w, h


def suggest_hmi_canvases(src_w: int, src_h: int) -> dict[str, Any]:
    """Check whether ``(src_w, src_h)`` is a standard HMI resolution and rank closest matches."""
    if src_w <= 0 or src_h <= 0:
        raise ValueError(f"Invalid source image size: {src_w}x{src_h}")
    ratio = src_w / float(src_h)
    exact_match = any(w == src_w and h == src_h for w, h, _ in STANDARD_HMI_CANVASES)
    ranked = sorted(
        STANDARD_HMI_CANVASES,
        key=lambda item: (abs((item[0] / float(item[1])) - ratio), abs(item[0] - src_w)),
    )
    return {
        "source_size": [int(src_w), int(src_h)],
        "aspect_ratio": round(ratio, 3),
        "exact_standard_match": exact_match,
        "suggested_canvases": [f"{w}x{h}" for w, h, _ in ranked],
        "suggested_details": [
            {
                "canvas": f"{w}x{h}",
                "label": lbl,
                "aspect_diff_pct": round(abs((w / float(h)) - ratio) / max(ratio, 1e-6) * 100.0, 1),
            }
            for w, h, lbl in ranked
        ],
    }


# ---------------------------------------------------------------------------
# Deterministic layout analysis: palette, horizontal bands, columns, boxes
# ---------------------------------------------------------------------------

def _quantize_color(r: int, g: int, b: int, step: int = 8) -> tuple[int, int, int]:
    return (
        min(255, ((r + step // 2) // step) * step),
        min(255, ((g + step // 2) // step) * step),
        min(255, ((b + step // 2) // step) * step),
    )


def _extract_palette(width: int, height: int, rgb: bytes, top_n: int = 10) -> list[dict[str, Any]]:
    counts: Counter[tuple[int, int, int]] = Counter()
    step_xy = max(1, min(width, height) // 180)
    stride = width * 3
    total = 0
    for y in range(0, height, step_xy):
        row = y * stride
        for x in range(0, width, step_xy):
            i = row + x * 3
            counts[_quantize_color(rgb[i], rgb[i + 1], rgb[i + 2], step=8)] += 1
            total += 1
    # Merge near-identical bins
    merged: list[tuple[tuple[int, int, int], int]] = []
    for col, cnt in counts.most_common(60):
        placed = False
        for idx, (mcol, mcnt) in enumerate(merged):
            if (
                abs(col[0] - mcol[0]) + abs(col[1] - mcol[1]) + abs(col[2] - mcol[2])
                <= 22
            ):
                merged[idx] = (mcol, mcnt + cnt)
                placed = True
                break
        if not placed:
            merged.append((col, cnt))
    merged.sort(key=lambda item: item[1], reverse=True)
    denom = float(total or 1)
    return [
        {
            "hex": _rgb_to_hex(*col),
            "rgb": [col[0], col[1], col[2]],
            "coverage_pct": round(cnt / denom * 100.0, 1),
        }
        for col, cnt in merged[:top_n]
    ]


def _detect_horizontal_bands(
    width: int, height: int, rgb: bytes
) -> list[dict[str, Any]]:
    """Segment the screen into horizontal bands (header, table rows, footer, nav)."""
    stride = width * 3
    sample_x = list(range(max(2, width // 40), width - max(2, width // 40), max(1, width // 128)))
    n_sx = max(1, len(sample_x))

    row_means: list[tuple[float, float, float]] = []
    row_modes: list[tuple[int, int, int]] = []
    row_edge_scores: list[float] = [0.0] * height

    for y in range(height):
        row = y * stride
        sr = sg = sb = 0
        c = Counter()
        for x in sample_x:
            i = row + x * 3
            r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
            sr += r
            sg += g
            sb += b
            c[_quantize_color(r, g, b, step=12)] += 1
        row_means.append((sr / n_sx, sg / n_sx, sb / n_sx))
        row_modes.append(c.most_common(1)[0][0])

    # Compute row-to-row horizontal transition score (fraction of sampled columns changing)
    for y in range(1, height):
        r_cur = y * stride
        r_prv = (y - 1) * stride
        hits = 0
        strong_hits = 0
        for x in sample_x:
            c_off = x * 3
            diff = (
                abs(rgb[r_cur + c_off] - rgb[r_prv + c_off])
                + abs(rgb[r_cur + c_off + 1] - rgb[r_prv + c_off + 1])
                + abs(rgb[r_cur + c_off + 2] - rgb[r_prv + c_off + 2])
            )
            if diff >= 14:
                hits += 1
            if diff >= 36:
                strong_hits += 1
        row_edge_scores[y] = hits / float(n_sx) + 0.5 * (strong_hits / float(n_sx))

    # Pick local peaks of row_edge_scores that indicate full-width horizontal splits/borders
    raw_cuts: list[int] = [0]
    min_gap = 12
    for y in range(6, height - 6):
        sc = row_edge_scores[y]
        # Either a strong edge across >= 45% of width, OR dominant row mode color shifted
        m_prev = row_modes[y - 1]
        m_cur = row_modes[y]
        mode_jump = abs(m_cur[0] - m_prev[0]) + abs(m_cur[1] - m_prev[1]) + abs(m_cur[2] - m_prev[2])
        is_peak = sc >= 0.42 and sc >= row_edge_scores[y - 1] and sc >= row_edge_scores[y + 1]
        if is_peak or (mode_jump >= 24 and sc >= 0.25):
            if y - raw_cuts[-1] >= min_gap:
                raw_cuts.append(y)
            elif sc > row_edge_scores[raw_cuts[-1]] and raw_cuts[-1] > 0:
                raw_cuts[-1] = y
    if height - raw_cuts[-1] < min_gap and len(raw_cuts) > 1:
        raw_cuts[-1] = height
    else:
        raw_cuts.append(height)

    bands: list[dict[str, Any]] = []
    for idx in range(len(raw_cuts) - 1):
        y0, y1 = raw_cuts[idx], raw_cuts[idx + 1]
        bh = y1 - y0
        if bh <= 0:
            continue
        # Sample dominant + mean color inside band interior
        c_band: Counter[tuple[int, int, int]] = Counter()
        sr = sg = sb = 0.0
        cnt = 0
        y_start = y0 + min(2, bh // 4)
        y_end = max(y_start + 1, y1 - min(2, bh // 4))
        for yy in range(y_start, y_end, max(1, (y_end - y_start) // 10)):
            c_band[row_modes[yy]] += 1
            rm = row_means[yy]
            sr += rm[0]
            sg += rm[1]
            sb += rm[2]
            cnt += 1
        dom = c_band.most_common(1)[0][0] if c_band else (255, 255, 255)
        mean_rgb = (int(sr / max(1, cnt)), int(sg / max(1, cnt)), int(sb / max(1, cnt)))
        hint = "content_band"
        if idx == 0 and bh <= int(height * 0.14):
            hint = "header"
        elif idx == len(raw_cuts) - 2 and bh <= int(height * 0.16):
            hint = "bottom_nav"
        elif bh <= 22:
            hint = "margin_or_strip"
        bands.append(
            {
                "index": idx,
                "y": y0,
                "y_end": y1,
                "height": bh,
                "dominant_hex": _rgb_to_hex(*dom),
                "mean_hex": _rgb_to_hex(*mean_rgb),
                "kind_hint": hint,
            }
        )
    return bands


def _detect_vertical_columns(
    width: int, height: int, rgb: bytes, bands: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Detect major vertical column splits inside the main content area."""
    y0 = bands[0]["y_end"] if bands and bands[0]["kind_hint"] == "header" else int(height * 0.10)
    y1 = bands[-1]["y"] if len(bands) >= 2 and bands[-1]["kind_hint"] == "bottom_nav" else int(height * 0.88)
    if y1 - y0 < 40:
        y0, y1 = 0, height
    stride = width * 3
    sample_y = list(range(y0 + 4, max(y0 + 5, y1 - 4), max(1, (y1 - y0) // 96)))
    n_sy = max(1, len(sample_y))

    col_scores = [0.0] * width
    for x in range(1, width):
        cx = x * 3
        px = (x - 1) * 3
        hits = 0
        for y in sample_y:
            row = y * stride
            diff = (
                abs(rgb[row + cx] - rgb[row + px])
                + abs(rgb[row + cx + 1] - rgb[row + px + 1])
                + abs(rgb[row + cx + 2] - rgb[row + px + 2])
            )
            if diff >= 14:
                hits += 1
        col_scores[x] = hits / float(n_sy)

    cuts = [0]
    min_gap = 12
    for x in range(6, width - 6):
        sc = col_scores[x]
        if sc >= 0.45 and sc >= col_scores[x - 1] and sc >= col_scores[x + 1]:
            if x - cuts[-1] >= min_gap:
                cuts.append(x)
            elif sc > col_scores[cuts[-1]] and cuts[-1] > 0:
                cuts[-1] = x
    if width - cuts[-1] < min_gap and len(cuts) > 1:
        cuts[-1] = width
    else:
        cuts.append(width)

    cols: list[dict[str, Any]] = []
    for idx in range(len(cuts) - 1):
        x0, x1 = cuts[idx], cuts[idx + 1]
        cw = x1 - x0
        if cw <= 0:
            continue
        mid_x = (x0 + x1) // 2
        c_col: Counter[tuple[int, int, int]] = Counter()
        for y in sample_y[::2]:
            i = y * stride + mid_x * 3
            c_col[_quantize_color(rgb[i], rgb[i + 1], rgb[i + 2], step=12)] += 1
        dom = c_col.most_common(1)[0][0] if c_col else (255, 255, 255)
        cols.append(
            {
                "index": idx,
                "x": x0,
                "x_end": x1,
                "width": cw,
                "dominant_hex": _rgb_to_hex(*dom),
            }
        )
    return cols


def _detect_horizontal_bands_in_rect(
    width: int,
    height: int,
    rgb: bytes,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
) -> list[dict[str, Any]]:
    """Detect horizontal sub-bands inside a specific rectangular panel ``[x0, x1) x [y0, y1)``."""
    pw = max(1, x1 - x0)
    ph = max(1, y1 - y0)
    if pw < 32 or ph < 40:
        return []
    stride = width * 3
    pad_x = max(2, pw // 24)
    sx_start = min(x1 - 1, x0 + pad_x)
    sx_end = max(sx_start + 1, x1 - pad_x)
    sample_x = list(range(sx_start, sx_end, max(1, (sx_end - sx_start) // 64)))
    n_sx = max(1, len(sample_x))

    row_modes: list[tuple[int, int, int]] = []
    row_scores: list[float] = [0.0] * ph
    for ry in range(ph):
        row = (y0 + ry) * stride
        c: Counter[tuple[int, int, int]] = Counter()
        for x in sample_x:
            i = row + x * 3
            c[_quantize_color(rgb[i], rgb[i + 1], rgb[i + 2], step=12)] += 1
        row_modes.append(c.most_common(1)[0][0])

    for ry in range(1, ph):
        r_cur = (y0 + ry) * stride
        r_prv = (y0 + ry - 1) * stride
        hits = 0
        strong = 0
        for x in sample_x:
            co = x * 3
            diff = (
                abs(rgb[r_cur + co] - rgb[r_prv + co])
                + abs(rgb[r_cur + co + 1] - rgb[r_prv + co + 1])
                + abs(rgb[r_cur + co + 2] - rgb[r_prv + co + 2])
            )
            if diff >= 14:
                hits += 1
            if diff >= 36:
                strong += 1
        row_scores[ry] = hits / float(n_sx) + 0.5 * (strong / float(n_sx))

    cuts = [0]
    min_gap = 12
    for ry in range(6, ph - 6):
        sc = row_scores[ry]
        mp = row_modes[ry - 1]
        mc = row_modes[ry]
        mjump = abs(mc[0] - mp[0]) + abs(mc[1] - mp[1]) + abs(mc[2] - mp[2])
        is_peak = sc >= 0.36 and sc >= row_scores[ry - 1] and sc >= row_scores[ry + 1]
        if is_peak or (mjump >= 24 and sc >= 0.22):
            if ry - cuts[-1] >= min_gap:
                cuts.append(ry)
            elif sc > row_scores[cuts[-1]] and cuts[-1] > 0:
                cuts[-1] = ry
    if ph - cuts[-1] < min_gap and len(cuts) > 1:
        cuts[-1] = ph
    else:
        cuts.append(ph)

    out: list[dict[str, Any]] = []
    for idx in range(len(cuts) - 1):
        a, b = cuts[idx], cuts[idx + 1]
        bh = b - a
        if bh <= 0:
            continue
        c_b: Counter[tuple[int, int, int]] = Counter()
        for yy in range(a + min(2, bh // 4), max(a + 1, b - min(2, bh // 4)), max(1, bh // 8)):
            c_b[row_modes[yy]] += 1
        dom = c_b.most_common(1)[0][0] if c_b else (255, 255, 255)
        out.append(
            {
                "y": y0 + a,
                "y_end": y0 + b,
                "height": bh,
                "dominant_hex": _rgb_to_hex(*dom),
            }
        )
    return out


def _detect_panel_regions(
    width: int,
    height: int,
    rgb: bytes,
    bands: list[dict[str, Any]],
    columns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Detect independent vertical panels (e.g. dark sidebar + right multi-card dashboard)
    and compute per-panel horizontal sub-bands so non-tabular layouts measure accurately.
    """
    body_y0 = bands[0]["y_end"] if bands and bands[0]["kind_hint"] == "header" else 0
    body_y1 = bands[-1]["y"] if len(bands) >= 2 and bands[-1]["kind_hint"] == "bottom_nav" else height
    if body_y1 - body_y0 < 60:
        body_y0, body_y1 = 0, height

    # Keep substantive vertical columns (>= 5% width)
    major_cols = [c for c in columns if int(c["width"]) >= max(36, int(width * 0.05))]
    if len(major_cols) < 2:
        return []

    panels: list[dict[str, Any]] = []
    for idx, col in enumerate(major_cols):
        px0 = int(col["x"])
        px1 = int(col["x_end"])
        pw = px1 - px0
        sub_bands = _detect_horizontal_bands_in_rect(
            width, height, rgb, px0, body_y0, px1, body_y1
        )
        frac = pw / float(width)
        role = "panel"
        if idx == 0 and px0 <= int(width * 0.04) and 0.10 <= frac <= 0.30:
            role = "left_sidebar"
        elif idx == len(major_cols) - 1 and px1 >= int(width * 0.96) and 0.10 <= frac <= 0.30:
            role = "right_sidebar"
        elif frac >= 0.45:
            role = "main_panel"
        panels.append(
            {
                "id": f"panel_{idx + 1}",
                "role_hint": role,
                "x": px0,
                "y": body_y0,
                "width": pw,
                "height": body_y1 - body_y0,
                "dominant_hex": col["dominant_hex"],
                "sub_bands": sub_bands,
            }
        )
    return panels


def _detect_distinct_boxes(
    width: int,
    height: int,
    rgb: bytes,
    bands: list[dict[str, Any]],
    columns: list[dict[str, Any]] | None = None,
    max_boxes: int = 80,
) -> list[dict[str, Any]]:
    """Detect prominent filled/bordered rectangular regions (pills, badges, cards, icons, diagrams).

    Uses a 2D ``(band, column)`` local backdrop table so dark sidebars next to
    light/dark dashboards or split-panel screens never bleed across boundaries.
    Runs on a 2x downsampled grid for speed (~80ms pure Python) and scales
    bounding boxes back to full target canvas coordinates.
    """
    scale = 2 if (width >= 600 and height >= 400) else 1
    gw, gh = width // scale, height // scale
    stride = width * 3

    col_list = columns if columns else [{"x": 0, "x_end": width, "width": width, "dominant_hex": "#FFFFFF"}]
    col_for_gx = [0] * gw
    for cidx, col in enumerate(col_list):
        gx0 = max(0, int(col["x"]) // scale)
        gx1 = min(gw, (int(col["x_end"]) + scale - 1) // scale)
        for gx in range(gx0, gx1):
            col_for_gx[gx] = cidx

    band_list = bands if bands else [{"y": 0, "y_end": height, "height": height, "dominant_hex": "#FFFFFF"}]
    band_for_gy = [0] * gh
    for bidx, b in enumerate(band_list):
        gy0 = max(0, int(b["y"]) // scale)
        gy1 = min(gh, (int(b["y_end"]) + scale - 1) // scale)
        for gy in range(gy0, gy1):
            band_for_gy[gy] = bidx

    # Sample local dominant RGB per (band, column) cell
    cell_bg: dict[tuple[int, int], tuple[int, int, int]] = {}
    for bidx, b in enumerate(band_list):
        by0 = max(0, int(b["y"]))
        by1 = min(height, int(b["y_end"]))
        y_step = max(1, (by1 - by0) // 10)
        for cidx, col in enumerate(col_list):
            cx0 = max(0, int(col["x"]))
            cx1 = min(width, int(col["x_end"]))
            x_step = max(1, (cx1 - cx0) // 12)
            cc: Counter[tuple[int, int, int]] = Counter()
            for sy in range(by0, by1, y_step):
                row = sy * stride
                for sx in range(cx0, cx1, x_step):
                    i = row + sx * 3
                    cc[_quantize_color(rgb[i], rgb[i + 1], rgb[i + 2], step=12)] += 1
            if cc:
                cell_bg[(bidx, cidx)] = cc.most_common(1)[0][0]
            else:
                hx = b["dominant_hex"].lstrip("#")
                cell_bg[(bidx, cidx)] = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))

    # Build a foreground mask: pixels that differ noticeably from their (band, column) local backdrop
    fg = bytearray(gw * gh)
    g_rgb = bytearray(gw * gh * 3)
    for gy in range(gh):
        sy = min(height - 1, gy * scale)
        row = sy * stride
        bidx = band_for_gy[gy]
        grow = gy * gw
        for gx in range(gw):
            sx = min(width - 1, gx * scale)
            si = row + sx * 3
            r, g, b = rgb[si], rgb[si + 1], rgb[si + 2]
            gi = (grow + gx) * 3
            g_rgb[gi] = r
            g_rgb[gi + 1] = g
            g_rgb[gi + 2] = b
            br, bg_c, bb = cell_bg[(bidx, col_for_gx[gx])]
            if abs(r - br) + abs(g - bg_c) + abs(b - bb) >= 26:
                fg[grow + gx] = 1

    visited = bytearray(gw * gh)
    boxes: list[dict[str, Any]] = []
    for gy in range(gh):
        grow = gy * gw
        for gx in range(gw):
            idx = grow + gx
            if not fg[idx] or visited[idx]:
                continue
            q: deque[tuple[int, int]] = deque([(gx, gy)])
            visited[idx] = 1
            min_x = max_x = gx
            min_y = max_y = gy
            area = 0
            col_counts: Counter[tuple[int, int, int]] = Counter()
            while q:
                cx, cy = q.popleft()
                area += 1
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy
                if area <= 600:
                    gi = (cy * gw + cx) * 3
                    col_counts[_quantize_color(g_rgb[gi], g_rgb[gi + 1], g_rgb[gi + 2], step=8)] += 1
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < gw and 0 <= ny < gh:
                        nidx = ny * gw + nx
                        if fg[nidx] and not visited[nidx]:
                            visited[nidx] = 1
                            q.append((nx, ny))

            bw = (max_x - min_x + 1) * scale
            bh = (max_y - min_y + 1) * scale
            # Keep meaningful rectangular UI controls/icons/pills; skip tiny text specks & full-screen walls
            if bw < 18 or bh < 16:
                continue
            if bw > int(width * 0.92) and bh > int(height * 0.70):
                continue
            fill_ratio = area / float((max_x - min_x + 1) * (max_y - min_y + 1))
            if fill_ratio < 0.20:
                continue
            dom = col_counts.most_common(1)[0][0] if col_counts else (200, 200, 200)
            boxes.append(
                {
                    "x": min_x * scale,
                    "y": min_y * scale,
                    "width": bw,
                    "height": bh,
                    "fill_hex": _rgb_to_hex(*dom),
                    "fill_ratio": round(fill_ratio, 2),
                }
            )

    boxes.sort(key=lambda item: (item["y"] // 12, item["x"]))
    for idx, item in enumerate(boxes[:max_boxes], 1):
        item["id"] = f"box_{idx}"
    return boxes[:max_boxes]


def _render_annotated_ruler(
    width: int,
    height: int,
    rgb: bytes,
    bands: list[dict[str, Any]],
    columns: list[dict[str, Any]],
    out_path: Path,
    panel_regions: list[dict[str, Any]] | None = None,
) -> Path:
    """Draw a crisp pixel coordinate ruler + detected band/column/panel lines over the normalized image."""
    if _PILImage is not None and _PILImageDraw is not None:
        base = _PILImage.frombytes("RGB", (width, height), rgb).convert("RGBA")
        overlay = _PILImage.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = _PILImageDraw.Draw(overlay)

        # Fine 100px coordinate grid
        for x in range(100, width, 100):
            draw.line([(x, 0), (x, height)], fill=(220, 38, 38, 70), width=1)
            draw.rectangle([(x - 16, 0), (x + 16, 13)], fill=(15, 23, 42, 200))
            draw.text((x - 13, 1), str(x), fill=(255, 255, 255, 255))
        for y in range(100, height, 100):
            draw.line([(0, y), (width, y)], fill=(220, 38, 38, 70), width=1)
            draw.rectangle([(0, y - 6), (28, y + 7)], fill=(15, 23, 42, 200))
            draw.text((2, y - 5), str(y), fill=(255, 255, 255, 255))

        # Horizontal band split markers on right margin
        drawn_y: set[int] = set()
        for b in bands:
            yb = int(b["y"])
            if 0 < yb < height:
                drawn_y.add(yb)
                draw.line([(0, yb), (width, yb)], fill=(236, 72, 153, 130), width=1)
                lbl = f"y={yb}"
                draw.rectangle([(width - 42, max(0, yb - 6)), (width, min(height, yb + 7))], fill=(190, 24, 93, 220))
                draw.text((width - 40, max(0, yb - 5)), lbl, fill=(255, 255, 255, 255))

        # Per-panel internal sub-band markers (e.g. stacked cards beside a sidebar)
        for p in panel_regions or []:
            px0 = int(p["x"])
            px1 = px0 + int(p["width"])
            for sb in p.get("sub_bands") or []:
                sy = int(sb["y"])
                if 0 < sy < height and all(abs(sy - dy) > 6 for dy in drawn_y):
                    draw.line([(px0, sy), (px1, sy)], fill=(245, 158, 11, 130), width=1)
                    draw.rectangle([(px0 + 2, max(0, sy - 6)), (px0 + 42, min(height, sy + 7))], fill=(180, 83, 9, 210))
                    draw.text((px0 + 4, max(0, sy - 5)), f"y={sy}", fill=(255, 255, 255, 255))

        # Vertical column markers on bottom margin
        for col in columns:
            xc = int(col["x"])
            if 0 < xc < width:
                draw.line([(xc, 0), (xc, height)], fill=(14, 165, 233, 120), width=1)
                lbl = f"x={xc}"
                draw.rectangle([(max(0, xc - 18), height - 14), (min(width, xc + 22), height)], fill=(3, 105, 161, 220))
                draw.text((max(0, xc - 16), height - 13), lbl, fill=(255, 255, 255, 255))

        composed = _PILImage.alpha_composite(base, overlay).convert("RGB")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        composed.save(out_path, format="PNG")
        return out_path

    # Pure-stdlib fallback: draw solid 1px ruler lines directly onto RGB buffer
    buf = bytearray(rgb)
    stride = width * 3
    for x in range(100, width, 100):
        for y in range(0, height, 2):
            i = y * stride + x * 3
            buf[i], buf[i + 1], buf[i + 2] = 220, 38, 38
    for b in bands:
        yb = int(b["y"])
        if 0 < yb < height:
            row = yb * stride
            for x in range(0, width, 2):
                i = row + x * 3
                buf[i], buf[i + 1], buf[i + 2] = 219, 39, 119
    return _save_rgb_png(out_path, width, height, bytes(buf))


def analyze_image_blueprint(
    image_path: Path,
    target_size: tuple[int, int],
    out_dir: Path,
    *,
    aspect_policy: str = "auto",
    auto_trim_margins: bool = True,
) -> dict[str, Any]:
    """Normalize ``image_path`` to ``target_size`` and extract deterministic HMI measurements.

    Supports arbitrary light/dark HMI themes, topbar+table screens, left-sidebar
    dashboards, split P&ID process screens, outer letterbox trimming, and
    proportional ``contain`` normalization when aspect ratios diverge (> 6%).
    """
    src_path = Path(image_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Source image not found: {src_path}")
    tw, th = int(target_size[0]), int(target_size[1])
    if tw <= 0 or th <= 0:
        raise ValueError(f"Invalid target canvas size: {tw}x{th}")

    orig_w, orig_h, src_rgb = _load_rgb(src_path)
    src_w, src_h = orig_w, orig_h
    trimmed_rect: dict[str, int] | None = None
    if auto_trim_margins:
        trim = _detect_outer_margin_crop(src_w, src_h, src_rgb)
        if trim is not None:
            tx, ty, cw, ch = trim
            src_rgb = _crop_rgb_rect(src_w, src_h, src_rgb, tx, ty, cw, ch)
            src_w, src_h = cw, ch
            trimmed_rect = {"x": tx, "y": ty, "width": cw, "height": ch}

    src_ratio = src_w / float(src_h)
    dst_ratio = tw / float(th)
    aspect_mismatch_pct = round(abs(dst_ratio - src_ratio) / max(src_ratio, 1e-6) * 100.0, 1)

    pol = (aspect_policy or "auto").strip().lower()
    if pol not in ("auto", "contain", "stretch"):
        raise ValueError(f"Unsupported aspect_policy {aspect_policy!r} (expected 'auto', 'contain', or 'stretch').")
    use_contain = pol == "contain" or (pol == "auto" and aspect_mismatch_pct > 6.0)

    if use_contain:
        norm_rgb, content_rect = _resize_contain_rgb(src_w, src_h, src_rgb, tw, th)
        applied_policy = "contain"
    else:
        norm_rgb = _resize_rgb(src_w, src_h, src_rgb, tw, th)
        content_rect = {"x": 0, "y": 0, "width": tw, "height": th}
        applied_policy = "stretch"

    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    norm_path = _save_rgb_png(out_root / "normalized_source.png", tw, th, norm_rgb)

    palette = _extract_palette(tw, th, norm_rgb, top_n=10)
    bands = _detect_horizontal_bands(tw, th, norm_rgb)
    columns = _detect_vertical_columns(tw, th, norm_rgb, bands)
    panel_regions = _detect_panel_regions(tw, th, norm_rgb, bands, columns)
    boxes = _detect_distinct_boxes(tw, th, norm_rgb, bands, columns=columns, max_boxes=80)
    ruler_path = _render_annotated_ruler(
        tw,
        th,
        norm_rgb,
        bands,
        columns,
        out_root / "annotated_ruler.png",
        panel_regions=panel_regions,
    )

    result: dict[str, Any] = {
        "source_image": str(src_path),
        "source_size": [orig_w, orig_h],
        "effective_source_size": [src_w, src_h],
        "target_canvas": [tw, th],
        "aspect_mismatch_pct": aspect_mismatch_pct,
        "applied_aspect_policy": applied_policy,
        "content_rect": content_rect,
        "normalized_source_path": str(norm_path),
        "annotated_ruler_path": str(ruler_path),
        "palette": palette,
        "horizontal_bands": bands,
        "vertical_columns": columns,
        "panel_regions": panel_regions,
        "detected_boxes": boxes,
    }
    if trimmed_rect is not None:
        result["trimmed_margin_rect"] = trimmed_rect
    if aspect_mismatch_pct > 6.0:
        result["aspect_ratio_warning"] = (
            f"Source aspect ratio ({src_w}x{src_h}) differs from target canvas ({tw}x{th}) "
            f"by {aspect_mismatch_pct}%. Applied '{applied_policy}' normalization "
            f"(content_rect={content_rect}) so circular gauges/icons are not distorted; "
            "confirm with the user if another HMI resolution fits better."
        )
    return result


# ---------------------------------------------------------------------------
# Lossless icon/logo cropping from normalized source PNG
# ---------------------------------------------------------------------------

def crop_image_regions(
    normalized_source_path: Path,
    crops: list[dict[str, Any]],
    assets_dir: Path,
) -> list[dict[str, Any]]:
    """Crop rectangular icon/logo regions from ``normalized_source_path`` into ``assets_dir``."""
    width, height, rgb = _load_rgb(Path(normalized_source_path))
    assets_root = Path(assets_dir)
    assets_root.mkdir(parents=True, exist_ok=True)
    stride = width * 3
    results: list[dict[str, Any]] = []
    used_names: set[str] = set()

    for idx, item in enumerate(crops, 1):
        if not isinstance(item, dict):
            raise ValueError(f"crops[{idx - 1}] must be an object with name, x, y, width, height.")
        raw_name = str(item.get("name") or f"crop_{idx}").strip()
        stem = _SAFE_CROP_NAME_RE.sub("_", raw_name).strip("_") or f"crop_{idx}"
        cand = stem
        suffix = 2
        while cand in used_names:
            cand = f"{stem}_{suffix}"
            suffix += 1
        used_names.add(cand)

        try:
            x = int(round(float(item["x"])))
            y = int(round(float(item["y"])))
            w = int(round(float(item["width"])))
            h = int(round(float(item["height"])))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                f"crops[{idx - 1}] ({raw_name!r}) requires numeric x, y, width, height."
            ) from exc

        x0 = max(0, min(width - 1, x))
        y0 = max(0, min(height - 1, y))
        x1 = max(x0 + 1, min(width, x + max(1, w)))
        y1 = max(y0 + 1, min(height, y + max(1, h)))
        cw, ch = x1 - x0, y1 - y0

        buf = bytearray(cw * ch * 3)
        for row_idx in range(ch):
            src_start = (y0 + row_idx) * stride + x0 * 3
            dst_start = row_idx * cw * 3
            buf[dst_start : dst_start + cw * 3] = rgb[src_start : src_start + cw * 3]

        filename = f"{cand}.png"
        out_file = _save_rgb_png(assets_root / filename, cw, ch, bytes(buf))
        results.append(
            {
                "name": cand,
                "filename": filename,
                "html_src": f"assets/{filename}",
                "abs_path": str(out_file),
                "x": x0,
                "y": y0,
                "width": cw,
                "height": ch,
            }
        )
    return results


# ---------------------------------------------------------------------------
# Pixel diff & 3-panel visual comparison (Source | HTML Render | Heatmap)
# ---------------------------------------------------------------------------

def compare_rendered_vs_source(
    source_png: Path,
    render_png: Path,
    out_diff_png: Path,
    *,
    bands: list[dict[str, Any]] | None = None,
    grid: tuple[int, int] = (8, 6),
    channel_threshold: int = 20,
) -> dict[str, Any]:
    """Compare HTML rendered PNG against normalized source PNG and emit a 3-panel diff heatmap."""
    sw, sh, srgb = _load_rgb(Path(source_png))
    rw, rh, rrgb = _load_rgb(Path(render_png))
    if (rw, rh) != (sw, sh):
        rrgb = _resize_rgb(rw, rh, rrgb, sw, sh)

    total_pixels = sw * sh
    changed_pixels = 0
    total_abs = 0
    heat = bytearray(sw * sh * 3)
    thresh = max(1, int(channel_threshold))

    gx_n, gy_n = max(1, int(grid[0])), max(1, int(grid[1]))
    cell_changed = [0] * (gx_n * gy_n)
    cell_total = [0] * (gx_n * gy_n)
    cell_src_rgb = [[0, 0, 0] for _ in range(gx_n * gy_n)]
    cell_rnd_rgb = [[0, 0, 0] for _ in range(gx_n * gy_n)]

    stride = sw * 3
    for y in range(sh):
        gy = min(gy_n - 1, (y * gy_n) // sh)
        row = y * stride
        for x in range(sw):
            gx = min(gx_n - 1, (x * gx_n) // sw)
            i = row + x * 3
            sr, sg, sb = srgb[i], srgb[i + 1], srgb[i + 2]
            rr, rg, rb = rrgb[i], rrgb[i + 1], rrgb[i + 2]
            dr = abs(sr - rr)
            dg = abs(sg - rg)
            db = abs(sb - rb)
            md = max(dr, dg, db)
            total_abs += dr + dg + db
            cidx = gy * gx_n + gx
            cell_total[cidx] += 1
            cell_src_rgb[cidx][0] += sr
            cell_src_rgb[cidx][1] += sg
            cell_src_rgb[cidx][2] += sb
            cell_rnd_rgb[cidx][0] += rr
            cell_rnd_rgb[cidx][1] += rg
            cell_rnd_rgb[cidx][2] += rb
            if md > thresh:
                changed_pixels += 1
                cell_changed[cidx] += 1
                # Red/amber heatmap intensity scaled by pixel delta
                intensity = min(255, int(md * 2.2))
                heat[i] = 255
                heat[i + 1] = max(0, 220 - intensity)
                heat[i + 2] = 30
            else:
                # Dimmed grayscale context so mismatched regions pop out unmistakably
                gray = (sr + sg + sb) // 9 + 18
                heat[i] = gray
                heat[i + 1] = gray
                heat[i + 2] = gray

    diff_ratio = changed_pixels / float(total_pixels or 1)
    mean_abs_diff = total_abs / float((total_pixels * 3) or 1)

    # Summarize grid regions & diagnose root mismatch causes
    zones: list[dict[str, Any]] = []
    for gy in range(gy_n):
        y0 = int(gy * sh / gy_n)
        y1 = int((gy + 1) * sh / gy_n)
        for gx in range(gx_n):
            x0 = int(gx * sw / gx_n)
            x1 = int((gx + 1) * sw / gx_n)
            cidx = gy * gx_n + gx
            ct = max(1, cell_total[cidx])
            cdiff = cell_changed[cidx] / float(ct)
            sm = [c // ct for c in cell_src_rgb[cidx]]
            rm = [c // ct for c in cell_rnd_rgb[cidx]]
            src_lum = (sm[0] + sm[1] + sm[2]) / 3.0
            rnd_lum = (rm[0] + rm[1] + rm[2]) / 3.0
            if rnd_lum - src_lum > 24:
                diag = "render is much brighter/blanker than source (missing content, wrong row height, or extra whitespace)"
            elif src_lum - rnd_lum > 24:
                diag = "render is much darker than source (shifted dark block, extra fill, or wrong height)"
            else:
                diag = "layout/position/color mismatch within region"
            zones.append(
                {
                    "zone": f"r{gy + 1}c{gx + 1}",
                    "x": x0,
                    "y": y0,
                    "width": x1 - x0,
                    "height": y1 - y0,
                    "diff_ratio": round(cdiff, 4),
                    "source_mean_hex": _rgb_to_hex(*sm),
                    "render_mean_hex": _rgb_to_hex(*rm),
                    "diagnosis": diag,
                }
            )
    zones.sort(key=lambda z: z["diff_ratio"], reverse=True)
    worst_regions = [z for z in zones[:6] if z["diff_ratio"] > 0.05]
    worst_zone_diff = zones[0]["diff_ratio"] if zones else 0.0

    # Per-band diff summary if horizontal bands were supplied
    band_diffs: list[dict[str, Any]] = []
    for b in bands or []:
        by0 = max(0, int(b.get("y", 0)))
        by1 = min(sh, int(b.get("y_end", by0 + int(b.get("height", 0)))))
        if by1 <= by0:
            continue
        b_changed = 0
        b_tot = (by1 - by0) * sw
        for y in range(by0, by1):
            row = y * stride
            for x in range(sw):
                i = row + x * 3
                if (
                    max(
                        abs(srgb[i] - rrgb[i]),
                        abs(srgb[i + 1] - rrgb[i + 1]),
                        abs(srgb[i + 2] - rrgb[i + 2]),
                    )
                    > thresh
                ):
                    b_changed += 1
        band_diffs.append(
            {
                "band_index": b.get("index"),
                "y": by0,
                "y_end": by1,
                "height": by1 - by0,
                "kind_hint": b.get("kind_hint"),
                "diff_ratio": round(b_changed / float(b_tot or 1), 4),
            }
        )

    # Compose 3-panel comparison PNG (scaled to panel width <= 560 so total <= ~1700px)
    panel_w = min(sw, 560)
    panel_h = max(1, int(round(sh * (panel_w / float(sw)))))
    p_src = _resize_rgb(sw, sh, srgb, panel_w, panel_h)
    p_rnd = _resize_rgb(sw, sh, rrgb, panel_w, panel_h)
    p_heat = _resize_rgb(sw, sh, bytes(heat), panel_w, panel_h)

    gap = 6
    header_h = 22 if (_PILImage is not None and _PILImageDraw is not None) else 0
    total_w = panel_w * 3 + gap * 2
    total_h = panel_h + header_h
    canvas = bytearray([24, 30, 38] * (total_w * total_h))
    p_stride = panel_w * 3
    t_stride = total_w * 3
    for y in range(panel_h):
        dst_row = (y + header_h) * t_stride
        src_row = y * p_stride
        canvas[dst_row : dst_row + p_stride] = p_src[src_row : src_row + p_stride]
        off2 = dst_row + (panel_w + gap) * 3
        canvas[off2 : off2 + p_stride] = p_rnd[src_row : src_row + p_stride]
        off3 = dst_row + (panel_w * 2 + gap * 2) * 3
        canvas[off3 : off3 + p_stride] = p_heat[src_row : src_row + p_stride]

    diff_path = Path(out_diff_png)
    if _PILImage is not None and _PILImageDraw is not None:
        im = _PILImage.frombytes("RGB", (total_w, total_h), bytes(canvas))
        draw = _PILImageDraw.Draw(im)
        draw.text((8, 5), f"1. SOURCE ({sw}x{sh})", fill=(226, 232, 240))
        draw.text((panel_w + gap + 8, 5), "2. HTML RENDER", fill=(226, 232, 240))
        draw.text(
            (panel_w * 2 + gap * 2 + 8, 5),
            f"3. DIFF HEATMAP (diff={diff_ratio * 100:.1f}%, worst={worst_zone_diff * 100:.1f}%)",
            fill=(252, 165, 165),
        )
        diff_path.parent.mkdir(parents=True, exist_ok=True)
        im.save(diff_path, format="PNG")
    else:
        _save_rgb_png(diff_path, total_w, total_h, bytes(canvas))

    return {
        "diff_ratio": round(diff_ratio, 4),
        "mean_abs_diff": round(mean_abs_diff, 2),
        "worst_zone_diff": round(worst_zone_diff, 4),
        "worst_regions": worst_regions,
        "band_diffs": band_diffs,
        "diff_image_path": str(diff_path),
    }
