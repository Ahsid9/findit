"""
Pure-Python + Pillow Computer Vision Feature Extraction & Similarity Engine.

Descriptors extracted per uploaded item photo:
  1. pHash (64-bit 2D DCT perceptual hash) — lighting & compression invariant
  2. dHash (64-bit gradient difference hash) — resilient to slight scaling/shifts
  3. aHash (64-bit average luminance hash) — coarse brightness signature
  4. Global HSV Color Histogram (72 bins) + Center-Weighted HSV Histogram (72 bins)
     -> Center crop focuses on the *object* rather than differing table/bench backgrounds!
  5. Spatial Color Layout (4x4 RGB mean grid)
  6. Sobel Gradient Edge Descriptor (4x4 grid x 4 orientation bins)
  7. Dominant Color Palette (top-4 quantized RGB hex swatches)
"""

from __future__ import annotations

import colorsys
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Tuple

from PIL import Image, ImageOps


# Precompute 16x16 DCT cosine basis table for fast pure-Python pHash
_DCT_N = 16
_DCT_COS = [
    [
        math.cos((2 * x + 1) * u * math.pi / (2 * _DCT_N))
        for x in range(_DCT_N)
    ]
    for u in range(_DCT_N)
]


def _compute_dct_phash(img: Image.Image) -> str:
    small = img.convert("L").resize((_DCT_N, _DCT_N), Image.Resampling.LANCZOS)
    pixels = list(small.getdata())
    matrix = [pixels[i * _DCT_N : (i + 1) * _DCT_N] for i in range(_DCT_N)]

    # Separable 1D DCT on rows then cols -> only need top-left 8x8 low-frequency block
    row_dct = []
    for r in range(_DCT_N):
        row = matrix[r]
        row_vals = []
        for u in range(8):
            s = 0.0
            cos_u = _DCT_COS[u]
            for x in range(_DCT_N):
                s += row[x] * cos_u[x]
            row_vals.append(s)
        row_dct.append(row_vals)

    coeffs = []
    for v in range(8):
        cos_v = _DCT_COS[v]
        for u in range(8):
            s = 0.0
            for y in range(_DCT_N):
                s += row_dct[y][u] * cos_v[y]
            coeffs.append(s)

    # Exclude DC coefficient (index 0) when computing median threshold
    ac_vals = sorted(coeffs[1:])
    median = ac_vals[len(ac_vals) // 2]
    bits = "".join("1" if c > median else "0" for c in coeffs)
    return f"{int(bits, 2):016x}"


def _compute_dhash(img: Image.Image) -> str:
    small = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = list(small.getdata())
    bits = []
    for y in range(8):
        row = px[y * 9 : (y + 1) * 9]
        for x in range(8):
            bits.append("1" if row[x] > row[x + 1] else "0")
    return f"{int(''.join(bits), 2):016x}"


def _compute_ahash(img: Image.Image) -> str:
    small = img.convert("L").resize((8, 8), Image.Resampling.LANCZOS)
    px = list(small.getdata())
    avg = sum(px) / len(px)
    bits = "".join("1" if p >= avg else "0" for p in px)
    return f"{int(bits, 2):016x}"


def _compute_hsv_histogram(img: Image.Image, center_crop: bool = False) -> List[float]:
    rgb = img.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
    pixels = list(rgb.getdata())

    # 8 hue x 3 saturation x 3 value = 72 bins
    bins = [0.0] * 72
    total_weight = 0.0
    for idx, (r, g, b) in enumerate(pixels):
        hf, sf, vf = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if center_crop:
            y = idx // 64
            x = idx % 64
            dx = (x - 31.5) / 22.0
            dy = (y - 31.5) / 22.0
            # Gaussian spatial focus on center object; mildly boost colorful foreground pixels
            spatial_w = math.exp(-(dx * dx + dy * dy) * 1.45)
            chroma_w = 0.55 + sf * 0.9
            w = spatial_w * chroma_w
        else:
            w = 1.0

        hi = min(7, int(hf * 8.0))
        si = 0 if sf < 0.22 else (1 if sf < 0.55 else 2)
        vi = 0 if vf < 0.28 else (1 if vf < 0.68 else 2)
        bins[hi * 9 + si * 3 + vi] += w
        total_weight += w

    denom = total_weight or 1.0
    return [round(v / denom, 6) for v in bins]


def _compute_spatial_grid(img: Image.Image) -> List[float]:
    grid = img.convert("RGB").resize((4, 4), Image.Resampling.BOX)
    vec = []
    for r, g, b in list(grid.getdata()):
        vec.extend([round(r / 255.0, 4), round(g / 255.0, 4), round(b / 255.0, 4)])
    return vec


def _compute_edge_grid(img: Image.Image) -> List[float]:
    gray = img.convert("L").resize((32, 32), Image.Resampling.BILINEAR)
    px = list(gray.getdata())
    # 4x4 cells, 4 gradient orientation bins per cell = 64 floats
    hist = [0.0] * 64
    for y in range(1, 31):
        cell_y = y // 8
        for x in range(1, 31):
            cell_x = x // 8
            tl = px[(y - 1) * 32 + (x - 1)]
            tc = px[(y - 1) * 32 + x]
            tr = px[(y - 1) * 32 + (x + 1)]
            ml = px[y * 32 + (x - 1)]
            mr = px[y * 32 + (x + 1)]
            bl = px[(y + 1) * 32 + (x - 1)]
            bc = px[(y + 1) * 32 + x]
            br = px[(y + 1) * 32 + (x + 1)]

            gx = -tl + tr - 2 * ml + 2 * mr - bl + br
            gy = -tl - 2 * tc - tr + bl + 2 * bc + br
            mag = math.hypot(gx, gy)
            if mag < 15.0:
                continue
            angle = (math.atan2(gy, gx) + math.pi) % math.pi  # unsigned 0..pi
            ori = min(3, int(angle / math.pi * 4.0))
            hist[(cell_y * 4 + cell_x) * 4 + ori] += mag

    norm = math.sqrt(sum(v * v for v in hist)) or 1.0
    return [round(v / norm, 5) for v in hist]


def _extract_dominant_colors(img: Image.Image, k: int = 4) -> List[str]:
    # Focus toward the center so swatch palette highlights the object
    w, h = img.size
    crop = img.crop((int(w * 0.2), int(h * 0.2), int(w * 0.8), int(h * 0.8)))
    small = crop.convert("RGB").resize((80, 80), Image.Resampling.BILINEAR)
    quantized = small.quantize(colors=k, method=Image.Quantize.MEDIANCUT)
    palette = quantized.getpalette() or []
    counts = quantized.getcolors(maxcolors=256) or []
    counts.sort(reverse=True, key=lambda pair: pair[0])

    hex_colors = []
    for _, idx in counts[:k]:
        r = palette[idx * 3]
        g = palette[idx * 3 + 1]
        b = palette[idx * 3 + 2]
        hex_colors.append(f"#{r:02x}{g:02x}{b:02x}")
    return hex_colors


def create_thumbnail(src_path: Path, thumb_path: Path, max_size: Tuple[int, int] = (560, 420)) -> Tuple[int, int]:
    with Image.open(src_path) as raw:
        img = ImageOps.exif_transpose(raw).convert("RGB")
        orig_w, orig_h = img.size
        thumb = ImageOps.fit(img, max_size, method=Image.Resampling.LANCZOS)
        thumb.save(thumb_path, format="JPEG", quality=84, optimize=True)
        return orig_w, orig_h


def extract_features(image_path: Path) -> Dict[str, Any]:
    with Image.open(image_path) as raw:
        img = ImageOps.exif_transpose(raw).convert("RGB")
        width, height = img.size
        # Downscale huge uploads once for fast deterministic descriptor extraction
        work = img.copy()
        work.thumbnail((512, 512), Image.Resampling.LANCZOS)

        return {
            "dhash": _compute_dhash(work),
            "ahash": _compute_ahash(work),
            "phash": _compute_dct_phash(work),
            "hsv_hist": _compute_hsv_histogram(work, center_crop=False),
            "center_hsv_hist": _compute_hsv_histogram(work, center_crop=True),
            "spatial_grid": _compute_spatial_grid(work),
            "edge_grid": _compute_edge_grid(work),
            "dominant_colors": _extract_dominant_colors(work, k=4),
            "img_width": width,
            "img_height": height,
        }


def hamming_distance(hex_a: str, hex_b: str) -> int:
    try:
        return (int(hex_a, 16) ^ int(hex_b, 16)).bit_count()
    except Exception:
        return 64


def _hist_bhattacharyya_sim(h1: List[float], h2: List[float]) -> float:
    bc = sum(math.sqrt(max(0.0, a) * max(0.0, b)) for a, b in zip(h1, h2))
    return max(0.0, min(1.0, bc))


def _hist_intersection_sim(h1: List[float], h2: List[float]) -> float:
    return max(0.0, min(1.0, sum(min(a, b) for a, b in zip(h1, h2))))


def _cosine_sim(v1: List[float], v2: List[float]) -> float:
    dot = sum(a * b for a, b in zip(v1, v2))
    n1 = math.sqrt(sum(a * a for a in v1))
    n2 = math.sqrt(sum(b * b for b in v2))
    if n1 == 0.0 or n2 == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (n1 * n2)))


def _hex_to_rgb(h: str) -> Tuple[float, float, float]:
    h = h.lstrip("#")
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def _palette_similarity(p1: List[str], p2: List[str]) -> float:
    if not p1 or not p2:
        return 0.0
    # Exponential perceptual curve gives strong separation between distinct colors
    c1 = [_hex_to_rgb(c) for c in p1]
    c2 = [_hex_to_rgb(c) for c in p2]
    sims = []
    for a in c1:
        best = max(
            math.exp(-4.2 * (math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b))) / math.sqrt(3.0)))
            for b in c2
        )
        sims.append(best)
    # Symmetric average so one muted palette doesn't inflate score
    sims_rev = []
    for b in c2:
        best = max(
            math.exp(-4.2 * (math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b))) / math.sqrt(3.0)))
            for a in c1
        )
        sims_rev.append(best)
    return max(0.0, min(1.0, 0.5 * (sum(sims) / len(sims) + sum(sims_rev) / len(sims_rev))))


def deserialize_feature_row(row: Any) -> Dict[str, Any]:
    return {
        "dhash": row["dhash"],
        "ahash": row["ahash"],
        "phash": row["phash"],
        "hsv_hist": json.loads(row["hsv_hist_json"]),
        "center_hsv_hist": json.loads(row["center_hsv_hist_json"]),
        "spatial_grid": json.loads(row["spatial_grid_json"]),
        "edge_grid": json.loads(row["edge_grid_json"]),
        "dominant_colors": json.loads(row["dominant_colors_json"]),
        "img_width": row["img_width"],
        "img_height": row["img_height"],
    }


def compare_features(feat_a: Dict[str, Any], feat_b: Dict[str, Any]) -> Dict[str, Any]:
    """Compare two extracted feature dicts and return an explainable visual similarity breakdown."""
    dist_phash = hamming_distance(feat_a["phash"], feat_b["phash"])
    dist_dhash = hamming_distance(feat_a["dhash"], feat_b["dhash"])
    dist_ahash = hamming_distance(feat_a["ahash"], feat_b["ahash"])

    phash_sim = max(0.0, 1.0 - dist_phash / 64.0)
    dhash_sim = max(0.0, 1.0 - dist_dhash / 64.0)
    ahash_sim = max(0.0, 1.0 - dist_ahash / 64.0)

    # Blend Bhattacharyya coefficient & intersection for stable HSV comparison
    color_sim = 0.6 * _hist_bhattacharyya_sim(feat_a["hsv_hist"], feat_b["hsv_hist"]) + 0.4 * _hist_intersection_sim(
        feat_a["hsv_hist"], feat_b["hsv_hist"]
    )
    center_color_sim = 0.65 * _hist_bhattacharyya_sim(
        feat_a["center_hsv_hist"], feat_b["center_hsv_hist"]
    ) + 0.35 * _hist_intersection_sim(
        feat_a["center_hsv_hist"], feat_b["center_hsv_hist"]
    )
    palette_sim = _palette_similarity(
        feat_a.get("dominant_colors", []), feat_b.get("dominant_colors", [])
    )

    spatial_sim = _cosine_sim(feat_a["spatial_grid"], feat_b["spatial_grid"])
    edge_sim = _cosine_sim(feat_a["edge_grid"], feat_b["edge_grid"])

    # Emphasize center-crop color + dominant palette + structural edges + perceptual hashes
    # so the *same object* photographed on different desks/tables scores strongly.
    image_score = (
        0.26 * center_color_sim
        + 0.14 * color_sim
        + 0.16 * palette_sim
        + 0.18 * edge_sim
        + 0.11 * phash_sim
        + 0.08 * dhash_sim
        + 0.07 * spatial_sim
    )

    # Bonus boost when perceptual hash detects a near-duplicate photo (e.g. re-cropped/compressed)
    if dist_phash <= 10 or dist_dhash <= 10:
        image_score = min(1.0, max(image_score, 0.88))

    return {
        "image_score": round(image_score, 4),
        "phash_sim": round(phash_sim, 4),
        "dhash_sim": round(dhash_sim, 4),
        "ahash_sim": round(ahash_sim, 4),
        "color_sim": round(color_sim, 4),
        "center_color_sim": round(center_color_sim, 4),
        "palette_sim": round(palette_sim, 4),
        "spatial_sim": round(spatial_sim, 4),
        "edge_sim": round(edge_sim, 4),
        "hamming_phash": dist_phash,
        "hamming_dhash": dist_dhash,
        "hamming_ahash": dist_ahash,
    }
