"""
Hybrid Text, Spatial, Temporal & Multimodal Matching Engine.

Combines:
  - TF-IDF Cosine Similarity over the live corpus (with stopword stripping & stemming)
  - Character Bigram Dice similarity (typo resilient)
  - Exact brand / color / token overlap extraction
  - Haversine spatial proximity between campus zones
  - Temporal plausibility scoring (found items should occur on/after lost date)
  - Visual similarity descriptors from backend.vision
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from backend.database import get_connection
from backend.vision import compare_features, deserialize_feature_row

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "near", "next", "is", "was", "were", "are", "be",
    "been", "being", "it", "its", "this", "that", "these", "those", "my", "our",
    "your", "his", "her", "their", "has", "have", "had", "left", "lost", "found",
    "missing", "someone", "picked", "inside", "outside", "under", "over", "after",
    "before", "around", "about", "very", "just", "some", "looks", "like", "item",
    "placed", "resting", "sitting", "possibly", "maybe", "area", "side", "floor",
    "room", "desk", "table", "chair", "bench", "second", "first", "third", "level",
}

COLOR_SYNONYMS = {
    "cognac": "brown",
    "tan": "brown",
    "chestnut": "brown",
    "camel": "brown",
    "leather": "leather",
    "navy": "blue",
    "indigo": "blue",
    "cobalt": "blue",
    "forest": "green",
    "olive": "green",
    "sage": "green",
    "emerald": "green",
    "charcoal": "grey",
    "slate": "grey",
    "gray": "grey",
    "silver": "metallic",
    "steel": "metallic",
    "matte": "matte",
}

MATCH_THRESHOLD = 0.42


def _stem(word: str) -> str:
    w = word.lower()
    if len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("ing") and len(w) > 5:
        return w[:-3]
    if w.endswith("ed") and len(w) > 4:
        return w[:-2]
    if w.endswith("es") and len(w) > 4:
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


def tokenize(text: str) -> List[str]:
    if not text:
        return []
    raw = re.findall(r"[a-z0-9]+", text.lower())
    out = []
    for tok in raw:
        if len(tok) < 2 or tok in STOPWORDS:
            continue
        stemmed = _stem(tok)
        out.append(stemmed)
        if tok in COLOR_SYNONYMS and COLOR_SYNONYMS[tok] != stemmed:
            out.append(COLOR_SYNONYMS[tok])
    return out


def _bigram_set(text: str) -> set:
    clean = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) < 2:
        return set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def _dice_coeff(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return (2.0 * len(a & b)) / (len(a) + len(b))


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _temporal_score(lost_date_str: str, found_date_str: str) -> float:
    try:
        lost_dt = datetime.fromisoformat(lost_date_str.replace("Z", ""))
        found_dt = datetime.fromisoformat(found_date_str.replace("Z", ""))
    except Exception:
        return 0.5
    delta_days = (found_dt - lost_dt).total_seconds() / 86400.0
    if delta_days < -2.0:
        # Found more than 2 days before reported lost -> unlikely (possible date typo)
        return max(0.05, math.exp(delta_days / 4.0) * 0.4)
    if -2.0 <= delta_days <= 1.0:
        return 1.0
    if delta_days <= 14.0:
        return max(0.25, math.exp(-delta_days / 10.0))
    return max(0.08, math.exp(-delta_days / 18.0))


def _item_doc_text(item: Dict[str, Any]) -> str:
    # Weight title and brand/color higher by repeating them
    parts = [
        item["title"], item["title"],
        item["brand"], item["brand"],
        item["color_tags"], item["color_tags"],
        item["category"],
        item["description"],
    ]
    return " ".join(p for p in parts if p)


def build_tfidf_index(items: List[Dict[str, Any]]) -> Tuple[Dict[int, Dict[str, float]], Dict[str, float]]:
    n_docs = max(1, len(items))
    df: Counter = Counter()
    doc_tokens: Dict[int, List[str]] = {}
    for it in items:
        toks = tokenize(_item_doc_text(it))
        doc_tokens[it["id"]] = toks
        for t in set(toks):
            df[t] += 1

    idf = {term: math.log((n_docs + 1.0) / (count + 1.0)) + 1.0 for term, count in df.items()}
    vectors: Dict[int, Dict[str, float]] = {}
    for item_id, toks in doc_tokens.items():
        if not toks:
            vectors[item_id] = {}
            continue
        tf = Counter(toks)
        total = float(len(toks))
        vec = {term: (cnt / total) * idf.get(term, 1.0) for term, cnt in tf.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        vectors[item_id] = {k: v / norm for k, v in vec.items()}
    return vectors, idf


def _cosine_sparse(v1: Dict[str, float], v2: Dict[str, float]) -> float:
    if not v1 or not v2:
        return 0.0
    if len(v1) > len(v2):
        v1, v2 = v2, v1
    return max(0.0, min(1.0, sum(val * v2.get(term, 0.0) for term, val in v1.items())))


def score_pair(
    lost: Dict[str, Any],
    found: Dict[str, Any],
    vec_lost: Dict[str, float],
    vec_found: Dict[str, float],
    feat_lost: Optional[Dict[str, Any]] = None,
    feat_found: Optional[Dict[str, Any]] = None,
    weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Compute a full multimodal match score + human-readable explanation."""
    tfidf_sim = _cosine_sparse(vec_lost, vec_found)
    title_dice = _dice_coeff(_bigram_set(lost["title"]), _bigram_set(found["title"]))
    text_score = min(1.0, 0.72 * tfidf_sim + 0.28 * title_dice)

    # Extract clean overlapping human-readable tokens
    lost_toks = set(tokenize(f"{lost['title']} {lost['description']} {lost['brand']} {lost['color_tags']}"))
    found_toks = set(tokenize(f"{found['title']} {found['description']} {found['brand']} {found['color_tags']}"))
    shared_tokens = sorted(lost_toks & found_toks)[:8]

    brand_bonus = 0.0
    if lost["brand"] and found["brand"] and lost["brand"].strip().lower() == found["brand"].strip().lower():
        brand_bonus = 0.12
    text_score = min(1.0, text_score + brand_bonus)

    # Category compatibility
    category_score = 1.0 if lost["category"].lower() == found["category"].lower() else 0.0

    # Spatial proximity (Haversine distance between campus zones)
    distance_m = haversine_meters(lost["lat"], lost["lng"], found["lat"], found["lng"])
    if distance_m < 30:
        location_score = 1.0
    else:
        location_score = max(0.05, math.exp(-distance_m / 450.0))

    # Temporal plausibility
    time_score = _temporal_score(lost["event_date"], found["event_date"])

    # Visual similarity (when both photos exist)
    vis: Optional[Dict[str, Any]] = None
    image_score: Optional[float] = None
    if feat_lost and feat_found:
        vis = compare_features(feat_lost, feat_found)
        image_score = vis["image_score"]

    # Adaptive weights (respects custom weights from Engine Lab sliders if provided)
    if image_score is not None:
        w = weights or {
            "image": 0.36,
            "text": 0.30,
            "category": 0.16,
            "location": 0.10,
            "time": 0.08,
        }
        w_sum = sum(w.values()) or 1.0
        total_score = (
            w.get("image", 0.36) * image_score
            + w.get("text", 0.30) * text_score
            + w.get("category", 0.16) * category_score
            + w.get("location", 0.10) * location_score
            + w.get("time", 0.08) * time_score
        ) / w_sum
    else:
        base_w = weights or {
            "text": 0.50,
            "category": 0.24,
            "location": 0.15,
            "time": 0.11,
        }
        w_no_img = {k: v for k, v in base_w.items() if k != "image"}
        w_sum = sum(w_no_img.values()) or 1.0
        total_score = (
            w_no_img.get("text", 0.50) * text_score
            + w_no_img.get("category", 0.24) * category_score
            + w_no_img.get("location", 0.15) * location_score
            + w_no_img.get("time", 0.11) * time_score
        ) / w_sum

    # Build concise explanation
    reasons: List[str] = []
    if image_score is not None and image_score >= 0.72:
        reasons.append(f"strong visual similarity ({round(image_score * 100)}%)")
    elif image_score is not None and image_score >= 0.55:
        reasons.append(f"moderate visual overlap ({round(image_score * 100)}%)")
    if shared_tokens:
        reasons.append(f"matching keywords: {', '.join(shared_tokens[:4])}")
    if category_score == 1.0:
        reasons.append(f"same category ({lost['category']})")
    if distance_m < 250:
        reasons.append(f"close proximity (~{int(round(distance_m))}m apart)")
    elif distance_m < 600:
        reasons.append(f"nearby zone (~{int(round(distance_m))}m)")
    if time_score >= 0.85:
        reasons.append("consistent timeline")

    explanation = "; ".join(reasons).capitalize() if reasons else "Partial feature overlap"

    return {
        "total_score": round(max(0.0, min(1.0, total_score)), 4),
        "image_score": image_score,
        "text_score": round(text_score, 4),
        "category_score": round(category_score, 4),
        "location_score": round(location_score, 4),
        "time_score": round(time_score, 4),
        "distance_meters": float(round(distance_m)),
        "phash_sim": vis["phash_sim"] if vis else None,
        "dhash_sim": vis["dhash_sim"] if vis else None,
        "color_sim": vis["color_sim"] if vis else None,
        "center_color_sim": vis["center_color_sim"] if vis else None,
        "spatial_sim": vis["spatial_sim"] if vis else None,
        "edge_sim": vis["edge_sim"] if vis else None,
        "shared_tokens": shared_tokens,
        "explanation": explanation,
        "visual_detail": vis,
    }


def _fetch_items_with_zones(conn) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT i.*, z.name AS zone_name, z.short_code AS zone_code,
               z.lat, z.lng, z.desk_location
        FROM items i
        JOIN zones z ON z.id = i.zone_id
        WHERE i.status NOT IN ('closed')
        """
    ).fetchall()
    return [dict(r) for r in rows]


def _fetch_feature_map(conn) -> Dict[int, Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM item_features").fetchall()
    return {r["item_id"]: deserialize_feature_row(r) for r in rows}


def recompute_matches_for_item(item_id: int, threshold: float = MATCH_THRESHOLD) -> List[Dict[str, Any]]:
    """Recompute all candidate matches against opposite-type items for a newly created/updated item."""
    conn = get_connection()
    items = _fetch_items_with_zones(conn)
    target = next((it for it in items if it["id"] == item_id), None)
    if not target:
        conn.close()
        return []

    vectors, _ = build_tfidf_index(items)
    feat_map = _fetch_feature_map(conn)

    opposite_type = "found" if target["report_type"] == "lost" else "lost"
    candidates = [
        it
        for it in items
        if it["report_type"] == opposite_type
        and it["status"] in ("open", "matched", "claimed")
        and it["id"] != target["id"]
    ]

    new_high_matches: List[Dict[str, Any]] = []
    cur = conn.cursor()

    for cand in candidates:
        lost = target if target["report_type"] == "lost" else cand
        found = cand if target["report_type"] == "lost" else target

        res = score_pair(
            lost,
            found,
            vectors.get(lost["id"], {}),
            vectors.get(found["id"], {}),
            feat_map.get(lost["id"]),
            feat_map.get(found["id"]),
        )
        if res["total_score"] < threshold:
            continue

        existing = cur.execute(
            "SELECT id, status FROM matches WHERE lost_item_id = ? AND found_item_id = ?",
            (lost["id"], found["id"]),
        ).fetchone()

        if existing:
            cur.execute(
                """
                UPDATE matches
                SET total_score = ?, image_score = ?, text_score = ?, category_score = ?,
                    location_score = ?, time_score = ?, distance_meters = ?,
                    phash_sim = ?, dhash_sim = ?, color_sim = ?, center_color_sim = ?,
                    spatial_sim = ?, edge_sim = ?, shared_tokens_json = ?, explanation = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                WHERE id = ?
                """,
                (
                    res["total_score"], res["image_score"], res["text_score"],
                    res["category_score"], res["location_score"], res["time_score"],
                    res["distance_meters"], res["phash_sim"], res["dhash_sim"],
                    res["color_sim"], res["center_color_sim"], res["spatial_sim"],
                    res["edge_sim"], json.dumps(res["shared_tokens"]), res["explanation"],
                    existing["id"],
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO matches (
                    lost_item_id, found_item_id, total_score, image_score, text_score,
                    category_score, location_score, time_score, distance_meters,
                    phash_sim, dhash_sim, color_sim, center_color_sim, spatial_sim,
                    edge_sim, shared_tokens_json, explanation, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'suggested')
                """,
                (
                    lost["id"], found["id"], res["total_score"], res["image_score"],
                    res["text_score"], res["category_score"], res["location_score"],
                    res["time_score"], res["distance_meters"], res["phash_sim"],
                    res["dhash_sim"], res["color_sim"], res["center_color_sim"],
                    res["spatial_sim"], res["edge_sim"],
                    json.dumps(res["shared_tokens"]), res["explanation"],
                ),
            )
            match_id = cur.lastrowid
            # Flag open items with a strong match as 'matched'
            if res["total_score"] >= 0.56:
                cur.execute(
                    "UPDATE items SET status = 'matched' WHERE id IN (?, ?) AND status = 'open'",
                    (lost["id"], found["id"]),
                )
            new_high_matches.append(
                {
                    "match_id": match_id,
                    "lost_item": lost,
                    "found_item": found,
                    **res,
                }
            )

    conn.commit()
    conn.close()
    return new_high_matches


def recompute_all_matches(threshold: float = MATCH_THRESHOLD) -> int:
    conn = get_connection()
    items = _fetch_items_with_zones(conn)
    lost_ids = [it["id"] for it in items if it["report_type"] == "lost"]
    conn.close()
    created = 0
    for lid in lost_ids:
        created += len(recompute_matches_for_item(lid, threshold=threshold))
    return created


def dynamic_rerank(weights: Dict[str, float]) -> List[Dict[str, Any]]:
    """Re-score every lost/found pair on the fly with custom weights (Engine Lab)."""
    conn = get_connection()
    items = _fetch_items_with_zones(conn)
    vectors, _ = build_tfidf_index(items)
    feat_map = _fetch_feature_map(conn)
    conn.close()

    lost_items = [it for it in items if it["report_type"] == "lost"]
    found_items = [it for it in items if it["report_type"] == "found"]
    results = []
    for lost in lost_items:
        for found in found_items:
            scored = score_pair(
                lost,
                found,
                vectors.get(lost["id"], {}),
                vectors.get(found["id"], {}),
                feat_map.get(lost["id"]),
                feat_map.get(found["id"]),
                weights=weights,
            )
            results.append(
                {
                    "lost_id": lost["id"],
                    "lost_title": lost["title"],
                    "lost_thumb": lost["image_thumb_path"],
                    "lost_zone": lost["zone_code"],
                    "found_id": found["id"],
                    "found_title": found["title"],
                    "found_thumb": found["image_thumb_path"],
                    "found_zone": found["zone_code"],
                    **scored,
                }
            )
    results.sort(key=lambda r: r["total_score"], reverse=True)
    return results[:12]
