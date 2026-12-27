"""
FindIt — Smart Lost & Found System API Server (FastAPI + SQLite FTS5 + Computer Vision).
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.database import (
    BASE_DIR,
    create_token,
    decode_token,
    get_connection,
    get_schema_stats,
    hash_password,
    init_db,
    verify_password,
)
from backend.events import get_user_notifications, hub
from backend.matching import (
    dynamic_rerank,
    recompute_all_matches,
    recompute_matches_for_item,
    score_pair,
    build_tfidf_index,
)
from backend.seed import seed_database
from backend.vision import (
    compare_features,
    create_thumbnail,
    deserialize_feature_row,
    extract_features,
)

STATIC_DIR = BASE_DIR / "static"
UPLOADS_DIR = STATIC_DIR / "uploads"
THUMBS_DIR = UPLOADS_DIR / "thumbs"
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    seed_database(force=False)
    yield


app = FastAPI(title="FindIt API", version="1.0.0", lifespan=lifespan)

# Mount uploads and static assets
app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def get_optional_user(authorization: Optional[str] = Header(default=None), token: Optional[str] = Query(default=None)) -> Optional[Dict[str, Any]]:
    raw = None
    if authorization and authorization.lower().startswith("bearer "):
        raw = authorization.split(" ", 1)[1].strip()
    elif token:
        raw = token
    if not raw:
        return None
    payload = decode_token(raw)
    if not payload:
        return None
    conn = get_connection()
    row = conn.execute(
        "SELECT id, full_name, email, role, department, avatar_color FROM users WHERE id = ?",
        (payload["uid"],),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def require_user(user: Optional[Dict[str, Any]] = Depends(get_optional_user)) -> Dict[str, Any]:
    if not user:
        raise HTTPException(status_code=401, detail="Please sign in to continue.")
    return user


# ---------------------------------------------------------------------------
# Pydantic request bodies
# ---------------------------------------------------------------------------

class RegisterRequest(BaseModel):
    full_name: str
    email: str
    password: str
    department: str = "Community Member"


class LoginRequest(BaseModel):
    email: str
    password: str


class ClaimCreateRequest(BaseModel):
    item_id: int
    match_id: Optional[int] = None
    claimant_answer: str
    private_contact: str = ""


class ClaimResolveRequest(BaseModel):
    decision: str  # 'approved' | 'rejected' | 'returned'
    reviewer_note: str = ""
    handoff_location: str = ""


class ItemStatusRequest(BaseModel):
    status: str  # 'open' | 'returned' | 'closed'


class RerankRequest(BaseModel):
    image: float = 0.36
    text: float = 0.30
    category: float = 0.16
    location: float = 0.10
    time: float = 0.08


class CompareRequest(BaseModel):
    item_a_id: int
    item_b_id: int


# ---------------------------------------------------------------------------
# Serialization helpers (strictly enforce privacy separation)
# ---------------------------------------------------------------------------

def _serialize_item_public(row: Any, feature_row: Any = None, top_match_score: Optional[float] = None, private_note: Any = None, viewer: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    d = {
        "id": row["id"],
        "ref_code": row["ref_code"],
        "report_type": row["report_type"],
        "title": row["title"],
        "category": row["category"],
        "description": row["description"],
        "color_tags": row["color_tags"],
        "brand": row["brand"],
        "zone_id": row["zone_id"],
        "zone_name": row["zone_name"],
        "zone_code": row["zone_code"],
        "campus_area": row["campus_area"],
        "desk_location": row["desk_location"],
        "location_detail": row["location_detail"],
        "event_date": row["event_date"],
        "image_path": row["image_path"],
        "image_thumb_path": row["image_thumb_path"],
        "reporter_id": row["reporter_id"],
        "reporter_name": row["reporter_name"],
        "reporter_avatar": row["reporter_avatar"],
        "reporter_dept": row["reporter_dept"],
        "status": row["status"],
        "created_at": row["created_at"],
        "dominant_colors": json.loads(feature_row["dominant_colors_json"]) if feature_row else [],
        "has_features": feature_row is not None,
        "top_match_score": round(top_match_score, 4) if top_match_score is not None else None,
    }
    if private_note is not None:
        # Verification *question* is public so owners know how to prove ownership.
        # Secret clue is STRICTLY private — visible ONLY to the item reporter or campus staff.
        d["verification_prompt"] = private_note["verification_prompt"]
        is_authorized = viewer is not None and (
            viewer["id"] == row["reporter_id"] or viewer["role"] == "staff"
        )
        if is_authorized:
            d["secret_clue"] = private_note["secret_clue"]
    return d


def _safe_save_upload(upload: UploadFile) -> tuple[str, str, Path]:
    ext = Path(upload.filename or "photo.jpg").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported image format. Please upload JPG, PNG, or WEBP.")
    data = upload.file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="Image exceeds the 10 MB limit.")
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded image file is empty.")

    stem = f"item_{secrets.token_hex(8)}"
    filename = f"{stem}{ext}"
    thumb_name = f"thumb_{stem}.jpg"
    dest = UPLOADS_DIR / filename
    thumb_dest = THUMBS_DIR / thumb_name
    dest.write_bytes(data)
    try:
        create_thumbnail(dest, thumb_dest)
    except Exception:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Could not decode the uploaded image.")
    return f"/uploads/{filename}", f"/uploads/thumbs/{thumb_name}", dest


# ---------------------------------------------------------------------------
# Root SPA entry
# ---------------------------------------------------------------------------

@app.get("/")
def serve_index():
    return FileResponse(str(STATIC_DIR / "index.html"))


# ---------------------------------------------------------------------------
# Auth endpoints
# ---------------------------------------------------------------------------

@app.get("/api/auth/demo-users")
def list_demo_users():
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, full_name, email, role, department, avatar_color FROM users ORDER BY id ASC LIMIT 6"
    ).fetchall()
    conn.close()
    return {"users": [dict(r) for r in rows]}


@app.post("/api/auth/register")
def register(req: RegisterRequest):
    email = req.email.strip().lower()
    if len(req.password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters.")
    if not req.full_name.strip() or "@" not in email:
        raise HTTPException(status_code=400, detail="Enter a valid name and email address.")

    conn = get_connection()
    exists = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if exists:
        conn.close()
        raise HTTPException(status_code=409, detail="An account with that email already exists.")
    palette = ["#1D4E45", "#2B4560", "#7A4A3A", "#4A5D4E", "#5A4B66"]
    color = palette[hash(email) % len(palette)]
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO users (full_name, email, password_hash, role, department, avatar_color)
        VALUES (?, ?, ?, 'member', ?, ?)
        """,
        (req.full_name.strip(), email, hash_password(req.password), req.department.strip() or "Community Member", color),
    )
    uid = cur.lastrowid
    conn.commit()
    user = dict(
        cur.execute(
            "SELECT id, full_name, email, role, department, avatar_color FROM users WHERE id = ?",
            (uid,),
        ).fetchone()
    )
    conn.close()
    return {"token": create_token(uid, "member"), "user": user}


@app.post("/api/auth/login")
def login(req: LoginRequest):
    email = req.email.strip().lower()
    conn = get_connection()
    row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    conn.close()
    if not row or not verify_password(req.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    user = {
        "id": row["id"],
        "full_name": row["full_name"],
        "email": row["email"],
        "role": row["role"],
        "department": row["department"],
        "avatar_color": row["avatar_color"],
    }
    return {"token": create_token(row["id"], row["role"]), "user": user}


@app.get("/api/auth/me")
def me(user: Dict[str, Any] = Depends(require_user)):
    return {"user": user}


# ---------------------------------------------------------------------------
# Zones & metadata
# ---------------------------------------------------------------------------

CATEGORIES = [
    "Wallets & Bags",
    "Electronics",
    "Keys & Access",
    "Everyday Gear",
    "Personal Accessories",
    "IDs & Documents",
    "Books & Notes",
    "Clothing",
    "Other",
]


@app.get("/api/zones")
def get_zones():
    conn = get_connection()
    rows = conn.execute("SELECT * FROM zones ORDER BY campus_area, name").fetchall()
    conn.close()
    return {"zones": [dict(r) for r in rows], "categories": CATEGORIES}


# ---------------------------------------------------------------------------
# Items CRUD
# ---------------------------------------------------------------------------

@app.get("/api/items")
def list_items(
    report_type: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    zone_id: Optional[int] = Query(default=None),
    status: Optional[str] = Query(default=None),
    has_photo: Optional[bool] = Query(default=None),
    mine: bool = Query(default=False),
    viewer: Optional[Dict[str, Any]] = Depends(get_optional_user),
):
    conn = get_connection()
    clauses = ["1=1"]
    params: List[Any] = []
    if report_type in ("lost", "found"):
        clauses.append("i.report_type = ?")
        params.append(report_type)
    if category:
        clauses.append("i.category = ?")
        params.append(category)
    if zone_id:
        clauses.append("i.zone_id = ?")
        params.append(zone_id)
    if status:
        clauses.append("i.status = ?")
        params.append(status)
    if has_photo:
        clauses.append("i.image_path IS NOT NULL")
    if mine and viewer:
        clauses.append("i.reporter_id = ?")
        params.append(viewer["id"])

    rows = conn.execute(
        f"""
        SELECT i.*, z.name AS zone_name, z.short_code AS zone_code,
               z.campus_area, z.desk_location,
               u.full_name AS reporter_name, u.avatar_color AS reporter_avatar, u.department AS reporter_dept
        FROM items i
        JOIN zones z ON z.id = i.zone_id
        JOIN users u ON u.id = i.reporter_id
        WHERE {' AND '.join(clauses)}
        ORDER BY (i.image_path IS NOT NULL) DESC, i.created_at DESC, i.id DESC
        """,
        params,
    ).fetchall()

    feats = {r["item_id"]: r for r in conn.execute("SELECT item_id, dominant_colors_json FROM item_features").fetchall()}
    notes = {r["item_id"]: r for r in conn.execute("SELECT item_id, verification_prompt, secret_clue FROM item_private_notes").fetchall()}

    # Best active match score per item
    match_scores: Dict[int, float] = {}
    for mr in conn.execute(
        "SELECT lost_item_id, found_item_id, total_score FROM matches WHERE status != 'dismissed'"
    ).fetchall():
        match_scores[mr["lost_item_id"]] = max(match_scores.get(mr["lost_item_id"], 0.0), mr["total_score"])
        match_scores[mr["found_item_id"]] = max(match_scores.get(mr["found_item_id"], 0.0), mr["total_score"])

    conn.close()
    items = [
        _serialize_item_public(r, feats.get(r["id"]), match_scores.get(r["id"]), notes.get(r["id"]), viewer)
        for r in rows
    ]
    return {"items": items, "total": len(items)}


@app.get("/api/items/{item_id}")
def get_item_detail(item_id: int, viewer: Optional[Dict[str, Any]] = Depends(get_optional_user)):
    conn = get_connection()
    row = conn.execute(
        """
        SELECT i.*, z.name AS zone_name, z.short_code AS zone_code,
               z.campus_area, z.desk_location,
               u.full_name AS reporter_name, u.avatar_color AS reporter_avatar, u.department AS reporter_dept
        FROM items i
        JOIN zones z ON z.id = i.zone_id
        JOIN users u ON u.id = i.reporter_id
        WHERE i.id = ?
        """,
        (item_id,),
    ).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Item not found.")

    feat = conn.execute("SELECT * FROM item_features WHERE item_id = ?", (item_id,)).fetchone()
    note = conn.execute("SELECT * FROM item_private_notes WHERE item_id = ?", (item_id,)).fetchone()

    matches = conn.execute(
        """
        SELECT m.*,
               CASE WHEN m.lost_item_id = ? THEN m.found_item_id ELSE m.lost_item_id END AS other_id
        FROM matches m
        WHERE (m.lost_item_id = ? OR m.found_item_id = ?) AND m.status != 'dismissed'
        ORDER BY m.total_score DESC
        LIMIT 6
        """,
        (item_id, item_id, item_id),
    ).fetchall()

    related_matches = []
    for m in matches:
        other = conn.execute(
            """
            SELECT i.id, i.ref_code, i.report_type, i.title, i.category, i.image_thumb_path,
                   i.event_date, i.status, z.name AS zone_name, z.short_code AS zone_code
            FROM items i
            JOIN zones z ON z.id = i.zone_id
            WHERE i.id = ?
            """,
            (m["other_id"],),
        ).fetchone()
        if other:
            related_matches.append(
                {
                    "match_id": m["id"],
                    "total_score": m["total_score"],
                    "image_score": m["image_score"],
                    "text_score": m["text_score"],
                    "explanation": m["explanation"],
                    "status": m["status"],
                    "other_item": dict(other),
                }
            )

    conn.close()
    top_score = related_matches[0]["total_score"] if related_matches else None
    item_data = _serialize_item_public(row, feat, top_score, note, viewer)
    if feat:
        item_data["visual_hashes"] = {
            "phash": feat["phash"],
            "dhash": feat["dhash"],
            "ahash": feat["ahash"],
            "dimensions": f"{feat['img_width']}×{feat['img_height']}",
        }
    item_data["matches"] = related_matches
    return {"item": item_data}


@app.post("/api/items")
def create_item(
    report_type: str = Form(...),
    title: str = Form(...),
    category: str = Form(...),
    description: str = Form(...),
    color_tags: str = Form(""),
    brand: str = Form(""),
    zone_id: int = Form(...),
    location_detail: str = Form(""),
    event_date: str = Form(...),
    verification_prompt: str = Form(""),
    secret_clue: str = Form(""),
    photo: Optional[UploadFile] = File(default=None),
    user: Dict[str, Any] = Depends(require_user),
):
    report_type = report_type.strip().lower()
    if report_type not in ("lost", "found"):
        raise HTTPException(status_code=400, detail="Report type must be 'lost' or 'found'.")
    if not title.strip() or not description.strip():
        raise HTTPException(status_code=400, detail="Title and description are required.")

    img_rel = None
    thumb_rel = None
    saved_path: Optional[Path] = None
    if photo and photo.filename:
        img_rel, thumb_rel, saved_path = _safe_save_upload(photo)

    conn = get_connection()
    zone = conn.execute("SELECT id, name FROM zones WHERE id = ?", (zone_id,)).fetchone()
    if not zone:
        conn.close()
        if saved_path:
            saved_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Selected campus zone does not exist.")

    next_seq = conn.execute("SELECT COALESCE(MAX(id), 0) + 101 FROM items").fetchone()[0]
    prefix = "L" if report_type == "lost" else "F"
    ref_code = f"FI-{prefix}{next_seq}"

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO items (
            ref_code, report_type, title, category, description, color_tags,
            brand, zone_id, location_detail, event_date, image_path,
            image_thumb_path, reporter_id, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
        """,
        (
            ref_code,
            report_type,
            title.strip(),
            category.strip(),
            description.strip(),
            color_tags.strip(),
            brand.strip(),
            zone_id,
            location_detail.strip(),
            event_date.strip(),
            img_rel,
            thumb_rel,
            user["id"],
        ),
    )
    item_id = cur.lastrowid

    default_prompt = (
        "Share a unique detail, serial number, or hidden mark that proves this item is yours."
        if not verification_prompt.strip()
        else verification_prompt.strip()
    )
    cur.execute(
        """
        INSERT INTO item_private_notes (item_id, verification_prompt, secret_clue)
        VALUES (?, ?, ?)
        """,
        (item_id, default_prompt, secret_clue.strip()),
    )

    if saved_path:
        feat = extract_features(saved_path)
        cur.execute(
            """
            INSERT INTO item_features (
                item_id, dhash, ahash, phash, hsv_hist_json, center_hsv_hist_json,
                spatial_grid_json, edge_grid_json, dominant_colors_json,
                img_width, img_height
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                feat["dhash"],
                feat["ahash"],
                feat["phash"],
                json.dumps(feat["hsv_hist"]),
                json.dumps(feat["center_hsv_hist"]),
                json.dumps(feat["spatial_grid"]),
                json.dumps(feat["edge_grid"]),
                json.dumps(feat["dominant_colors"]),
                feat["img_width"],
                feat["img_height"],
            ),
        )

    conn.commit()
    conn.close()

    # Automatically run multimodal matching & emit real-time notifications!
    new_matches = recompute_matches_for_item(item_id)
    for m in new_matches:
        pct = round(m["total_score"] * 100)
        lost_it = m["lost_item"]
        found_it = m["found_item"]
        if lost_it["reporter_id"] != found_it["reporter_id"]:
            hub.push_sync(
                lost_it["reporter_id"],
                "match_found",
                f"Match found ({pct}%) for {lost_it['title']}",
                f"'{found_it['title']}' at {found_it['zone_name']} matched your lost item. Open to verify ownership.",
                "match",
                m["match_id"],
            )
            hub.push_sync(
                found_it["reporter_id"],
                "match_found",
                f"Potential owner ({pct}%) for {found_it['title']}",
                f"'{lost_it['title']}' matches the item you reported at {found_it['zone_name']}.",
                "match",
                m["match_id"],
            )

    return {
        "item_id": item_id,
        "ref_code": ref_code,
        "matches_discovered": len(new_matches),
        "top_matches": [
            {
                "match_id": m["match_id"],
                "total_score": m["total_score"],
                "explanation": m["explanation"],
            }
            for m in sorted(new_matches, key=lambda x: x["total_score"], reverse=True)[:3]
        ],
    }


@app.patch("/api/items/{item_id}/status")
def update_item_status(item_id: int, req: ItemStatusRequest, user: Dict[str, Any] = Depends(require_user)):
    if req.status not in ("open", "returned", "closed"):
        raise HTTPException(status_code=400, detail="Invalid status.")
    conn = get_connection()
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if not item:
        conn.close()
        raise HTTPException(status_code=404, detail="Item not found.")
    if item["reporter_id"] != user["id"] and user["role"] != "staff":
        conn.close()
        raise HTTPException(status_code=403, detail="Only the reporter or staff can update this status.")
    conn.execute("UPDATE items SET status = ? WHERE id = ?", (req.status, item_id))
    conn.commit()
    conn.close()
    return {"ok": True, "status": req.status}


# ---------------------------------------------------------------------------
# Search (SQLite FTS5 BM25 + Reverse Image Search)
# ---------------------------------------------------------------------------

def _to_fts_query(raw: str) -> str:
    tokens = re.findall(r"[a-zA-Z0-9]+", raw.strip())
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"*' for t in tokens[:8])


@app.get("/api/search")
def search_items(
    q: str = Query(default=""),
    report_type: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    zone_id: Optional[int] = Query(default=None),
    has_photo: bool = Query(default=False),
    viewer: Optional[Dict[str, Any]] = Depends(get_optional_user),
):
    conn = get_connection()
    fts_q = _to_fts_query(q)
    bm25_scores: Dict[int, float] = {}
    matched_ids: Optional[List[int]] = None

    if fts_q:
        try:
            fts_rows = conn.execute(
                """
                SELECT rowid, bm25(items_fts, 4.0, 1.5, 2.0, 3.0, 2.5, 1.0) AS rank
                FROM items_fts
                WHERE items_fts MATCH ?
                ORDER BY rank ASC
                LIMIT 60
                """,
                (fts_q,),
            ).fetchall()
            matched_ids = [r["rowid"] for r in fts_rows]
            # SQLite bm25 returns negative values (more negative = better)
            if fts_rows:
                min_r = min(r["rank"] for r in fts_rows)
                max_r = max(r["rank"] for r in fts_rows)
                span = (max_r - min_r) or 1.0
                for r in fts_rows:
                    bm25_scores[r["rowid"]] = round(1.0 - (r["rank"] - min_r) / (span + 0.001) * 0.65, 3)
        except Exception:
            matched_ids = None

    clauses = ["1=1"]
    params: List[Any] = []
    if report_type in ("lost", "found"):
        clauses.append("i.report_type = ?")
        params.append(report_type)
    if category:
        clauses.append("i.category = ?")
        params.append(category)
    if zone_id:
        clauses.append("i.zone_id = ?")
        params.append(zone_id)
    if has_photo:
        clauses.append("i.image_path IS NOT NULL")
    if fts_q:
        if matched_ids:
            placeholders = ",".join("?" for _ in matched_ids)
            clauses.append(f"i.id IN ({placeholders})")
            params.extend(matched_ids)
        else:
            # Fuzzy fallback via LIKE when FTS returns zero matches
            like = f"%{q.strip()}%"
            clauses.append("(i.title LIKE ? OR i.description LIKE ? OR i.brand LIKE ? OR i.color_tags LIKE ?)")
            params.extend([like, like, like, like])

    rows = conn.execute(
        f"""
        SELECT i.*, z.name AS zone_name, z.short_code AS zone_code,
               z.campus_area, z.desk_location,
               u.full_name AS reporter_name, u.avatar_color AS reporter_avatar, u.department AS reporter_dept
        FROM items i
        JOIN zones z ON z.id = i.zone_id
        JOIN users u ON u.id = i.reporter_id
        WHERE {' AND '.join(clauses)}
        ORDER BY i.created_at DESC
        """,
        params,
    ).fetchall()

    feats = {r["item_id"]: r for r in conn.execute("SELECT item_id, dominant_colors_json FROM item_features").fetchall()}
    notes = {r["item_id"]: r for r in conn.execute("SELECT item_id, verification_prompt, secret_clue FROM item_private_notes").fetchall()}
    match_scores: Dict[int, float] = {}
    for mr in conn.execute("SELECT lost_item_id, found_item_id, total_score FROM matches WHERE status != 'dismissed'").fetchall():
        match_scores[mr["lost_item_id"]] = max(match_scores.get(mr["lost_item_id"], 0.0), mr["total_score"])
        match_scores[mr["found_item_id"]] = max(match_scores.get(mr["found_item_id"], 0.0), mr["total_score"])
    conn.close()

    results = []
    for r in rows:
        item = _serialize_item_public(r, feats.get(r["id"]), match_scores.get(r["id"]), notes.get(r["id"]), viewer)
        if fts_q:
            item["search_score"] = bm25_scores.get(r["id"], 0.3)
        results.append(item)

    if fts_q:
        results.sort(key=lambda x: x.get("search_score", 0.0), reverse=True)

    return {
        "query": q,
        "engine": "SQLite FTS5 (BM25 + Porter stemmer)" if fts_q and matched_ids else ("LIKE fallback" if fts_q else "Filtered feed"),
        "items": results,
        "total": len(results),
    }


@app.post("/api/search/image")
def reverse_image_search(
    photo: UploadFile = File(...),
    report_type: Optional[str] = Form(default=None),
    viewer: Optional[Dict[str, Any]] = Depends(get_optional_user),
):
    ext = Path(photo.filename or "query.jpg").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Please upload a JPG, PNG, or WEBP image.")
    data = photo.file.read()
    if len(data) > MAX_UPLOAD_BYTES or not data:
        raise HTTPException(status_code=400, detail="Invalid image upload.")

    with tempfile.NamedTemporaryFile(suffix=ext, delete=True) as tmp:
        tmp.write(data)
        tmp.flush()
        try:
            query_feat = extract_features(Path(tmp.name))
        except Exception:
            raise HTTPException(status_code=400, detail="Could not analyze the uploaded photo.")

    conn = get_connection()
    feat_rows = conn.execute("SELECT * FROM item_features").fetchall()
    clauses = ["i.image_path IS NOT NULL"]
    params: List[Any] = []
    if report_type in ("lost", "found"):
        clauses.append("i.report_type = ?")
        params.append(report_type)
    items = conn.execute(
        f"""
        SELECT i.*, z.name AS zone_name, z.short_code AS zone_code,
               z.campus_area, z.desk_location,
               u.full_name AS reporter_name, u.avatar_color AS reporter_avatar, u.department AS reporter_dept
        FROM items i
        JOIN zones z ON z.id = i.zone_id
        JOIN users u ON u.id = i.reporter_id
        WHERE {' AND '.join(clauses)}
        """,
        params,
    ).fetchall()
    notes = {r["item_id"]: r for r in conn.execute("SELECT item_id, verification_prompt, secret_clue FROM item_private_notes").fetchall()}
    conn.close()

    feat_map = {r["item_id"]: r for r in feat_rows}
    ranked = []
    for r in items:
        fr = feat_map.get(r["id"])
        if not fr:
            continue
        vis = compare_features(query_feat, deserialize_feature_row(fr))
        obj = _serialize_item_public(r, fr, None, notes.get(r["id"]), viewer)
        obj["visual_match"] = vis
        obj["search_score"] = vis["image_score"]
        ranked.append(obj)

    ranked.sort(key=lambda x: x["visual_match"]["image_score"], reverse=True)
    return {
        "query_palette": query_feat["dominant_colors"],
        "query_hashes": {
            "phash": query_feat["phash"],
            "dhash": query_feat["dhash"],
        },
        "items": ranked,
        "total": len(ranked),
    }


# ---------------------------------------------------------------------------
# Matches
# ---------------------------------------------------------------------------

def _hydrate_match(conn, m: Any) -> Dict[str, Any]:
    lost = conn.execute(
        """
        SELECT i.*, z.name AS zone_name, z.short_code AS zone_code, z.campus_area,
               z.desk_location, u.full_name AS reporter_name, u.avatar_color AS reporter_avatar, u.department AS reporter_dept
        FROM items i
        JOIN zones z ON z.id = i.zone_id
        JOIN users u ON u.id = i.reporter_id
        WHERE i.id = ?
        """,
        (m["lost_item_id"],),
    ).fetchone()
    found = conn.execute(
        """
        SELECT i.*, z.name AS zone_name, z.short_code AS zone_code, z.campus_area,
               z.desk_location, u.full_name AS reporter_name, u.avatar_color AS reporter_avatar, u.department AS reporter_dept
        FROM items i
        JOIN zones z ON z.id = i.zone_id
        JOIN users u ON u.id = i.reporter_id
        WHERE i.id = ?
        """,
        (m["found_item_id"],),
    ).fetchone()
    fl = conn.execute("SELECT dominant_colors_json, phash, dhash FROM item_features WHERE item_id = ?", (m["lost_item_id"],)).fetchone()
    ff = conn.execute("SELECT dominant_colors_json, phash, dhash FROM item_features WHERE item_id = ?", (m["found_item_id"],)).fetchone()
    found_note = conn.execute("SELECT verification_prompt FROM item_private_notes WHERE item_id = ?", (m["found_item_id"],)).fetchone()

    return {
        "id": m["id"],
        "total_score": m["total_score"],
        "image_score": m["image_score"],
        "text_score": m["text_score"],
        "category_score": m["category_score"],
        "location_score": m["location_score"],
        "time_score": m["time_score"],
        "distance_meters": m["distance_meters"],
        "phash_sim": m["phash_sim"],
        "dhash_sim": m["dhash_sim"],
        "color_sim": m["color_sim"],
        "center_color_sim": m["center_color_sim"],
        "spatial_sim": m["spatial_sim"],
        "edge_sim": m["edge_sim"],
        "shared_tokens": json.loads(m["shared_tokens_json"] or "[]"),
        "explanation": m["explanation"],
        "status": m["status"],
        "created_at": m["created_at"],
        "lost_item": _serialize_item_public(lost, fl) if lost else None,
        "found_item": _serialize_item_public(found, ff) if found else None,
        "verification_prompt": found_note["verification_prompt"] if found_note else "",
        "lost_hashes": {"phash": fl["phash"], "dhash": fl["dhash"]} if fl else None,
        "found_hashes": {"phash": ff["phash"], "dhash": ff["dhash"]} if ff else None,
    }


@app.get("/api/matches")
def list_matches(include_dismissed: bool = False):
    conn = get_connection()
    where = "1=1" if include_dismissed else "m.status != 'dismissed'"
    rows = conn.execute(
        f"SELECT m.* FROM matches m WHERE {where} ORDER BY m.total_score DESC, m.updated_at DESC"
    ).fetchall()
    hydrated = [_hydrate_match(conn, r) for r in rows]
    conn.close()
    return {"matches": hydrated, "total": len(hydrated)}


@app.get("/api/matches/{match_id}")
def get_match(match_id: int):
    conn = get_connection()
    row = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Match not found.")
    data = _hydrate_match(conn, row)
    conn.close()
    return {"match": data}


@app.post("/api/matches/{match_id}/dismiss")
def dismiss_match(match_id: int, user: Dict[str, Any] = Depends(require_user)):
    conn = get_connection()
    conn.execute("UPDATE matches SET status = 'dismissed' WHERE id = ?", (match_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/matches/recompute")
def trigger_recompute():
    created = recompute_all_matches()
    return {"ok": True, "new_matches": created}


# ---------------------------------------------------------------------------
# Private Ownership Verification Claims
# ---------------------------------------------------------------------------

@app.get("/api/claims")
def list_claims(user: Dict[str, Any] = Depends(require_user)):
    conn = get_connection()
    if user["role"] == "staff":
        rows = conn.execute(
            """
            SELECT c.*, i.title AS item_title, i.ref_code AS item_ref, i.image_thumb_path,
                   i.report_type, z.name AS zone_name, z.desk_location,
                   uc.full_name AS claimant_name, uc.avatar_color AS claimant_avatar, uc.department AS claimant_dept,
                   uf.full_name AS finder_name,
                   n.secret_clue AS finder_secret_clue
            FROM claims c
            JOIN items i ON i.id = c.item_id
            JOIN zones z ON z.id = i.zone_id
            JOIN users uc ON uc.id = c.claimant_id
            JOIN users uf ON uf.id = c.finder_id
            LEFT JOIN item_private_notes n ON n.item_id = c.item_id
            ORDER BY c.created_at DESC, c.id DESC
            """
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT c.*, i.title AS item_title, i.ref_code AS item_ref, i.image_thumb_path,
                   i.report_type, z.name AS zone_name, z.desk_location,
                   uc.full_name AS claimant_name, uc.avatar_color AS claimant_avatar, uc.department AS claimant_dept,
                   uf.full_name AS finder_name,
                   CASE WHEN c.finder_id = ? THEN n.secret_clue ELSE NULL END AS finder_secret_clue
            FROM claims c
            JOIN items i ON i.id = c.item_id
            JOIN zones z ON z.id = i.zone_id
            JOIN users uc ON uc.id = c.claimant_id
            JOIN users uf ON uf.id = c.finder_id
            LEFT JOIN item_private_notes n ON n.item_id = c.item_id
            WHERE c.claimant_id = ? OR c.finder_id = ?
            ORDER BY c.created_at DESC, c.id DESC
            """,
            (user["id"], user["id"], user["id"]),
        ).fetchall()
    conn.close()

    claims = []
    for r in rows:
        d = dict(r)
        d["is_reviewer"] = (user["id"] == r["finder_id"] or user["role"] == "staff")
        # Only expose private contact details after approval or to the claimant/reviewer
        if d["status"] not in ("approved", "returned") and user["id"] != r["claimant_id"] and not d["is_reviewer"]:
            d["private_contact"] = "Hidden until verified"
        claims.append(d)
    return {"claims": claims}


@app.post("/api/claims")
def submit_claim(req: ClaimCreateRequest, user: Dict[str, Any] = Depends(require_user)):
    if not req.claimant_answer.strip() or len(req.claimant_answer.strip()) < 6:
        raise HTTPException(status_code=400, detail="Please provide enough private detail to verify ownership.")

    conn = get_connection()
    item = conn.execute(
        """
        SELECT i.*, z.desk_location, n.verification_prompt
        FROM items i
        JOIN zones z ON z.id = i.zone_id
        LEFT JOIN item_private_notes n ON n.item_id = i.id
        WHERE i.id = ?
        """,
        (req.item_id,),
    ).fetchone()
    if not item:
        conn.close()
        raise HTTPException(status_code=404, detail="Item not found.")
    if item["reporter_id"] == user["id"]:
        conn.close()
        raise HTTPException(status_code=400, detail="You cannot submit a claim on your own report.")

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO claims (
            match_id, item_id, claimant_id, finder_id, challenge_question,
            claimant_answer, private_contact, status, handoff_location
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
        """,
        (
            req.match_id,
            item["id"],
            user["id"],
            item["reporter_id"],
            item["verification_prompt"] or "Describe a private identifying feature.",
            req.claimant_answer.strip(),
            req.private_contact.strip() or user["email"],
            item["desk_location"],
        ),
    )
    claim_id = cur.lastrowid
    if req.match_id:
        cur.execute("UPDATE matches SET status = 'claim_pending' WHERE id = ?", (req.match_id,))
    cur.execute("UPDATE items SET status = 'claimed' WHERE id = ? AND status IN ('open', 'matched')", (item["id"],))
    conn.commit()
    conn.close()

    hub.push_sync(
        item["reporter_id"],
        "claim_received",
        f"New ownership claim on {item['ref_code']}",
        f"{user['full_name']} submitted a private verification answer for '{item['title']}'.",
        "claims",
        claim_id,
    )
    return {"claim_id": claim_id, "status": "pending"}


@app.post("/api/claims/{claim_id}/resolve")
def resolve_claim(claim_id: int, req: ClaimResolveRequest, user: Dict[str, Any] = Depends(require_user)):
    if req.decision not in ("approved", "rejected", "returned"):
        raise HTTPException(status_code=400, detail="Decision must be approved, rejected, or returned.")

    conn = get_connection()
    claim = conn.execute(
        """
        SELECT c.*, i.title AS item_title, i.ref_code AS item_ref
        FROM claims c
        JOIN items i ON i.id = c.item_id
        WHERE c.id = ?
        """,
        (claim_id,),
    ).fetchone()
    if not claim:
        conn.close()
        raise HTTPException(status_code=404, detail="Claim not found.")
    if claim["finder_id"] != user["id"] and user["role"] != "staff":
        conn.close()
        raise HTTPException(status_code=403, detail="Only the item holder or campus staff can verify claims.")

    handoff = req.handoff_location.strip() or claim["handoff_location"]
    conn.execute(
        """
        UPDATE claims
        SET status = ?, reviewer_note = ?, handoff_location = ?,
            resolved_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        WHERE id = ?
        """,
        (req.decision, req.reviewer_note.strip(), handoff, claim_id),
    )

    if req.decision == "approved":
        if claim["match_id"]:
            conn.execute("UPDATE matches SET status = 'verified' WHERE id = ?", (claim["match_id"],))
        conn.execute("UPDATE items SET status = 'claimed' WHERE id = ?", (claim["item_id"],))
    elif req.decision == "returned":
        if claim["match_id"]:
            conn.execute("UPDATE matches SET status = 'verified' WHERE id = ?", (claim["match_id"],))
        conn.execute("UPDATE items SET status = 'returned' WHERE id = ?", (claim["item_id"],))
    else:
        if claim["match_id"]:
            conn.execute("UPDATE matches SET status = 'suggested' WHERE id = ?", (claim["match_id"],))
        conn.execute("UPDATE items SET status = 'matched' WHERE id = ? AND status = 'claimed'", (claim["item_id"],))

    conn.commit()
    conn.close()

    kind_map = {
        "approved": ("claim_approved", f"Ownership verified for {claim['item_ref']}!", f"Your claim for '{claim['item_title']}' was approved. Pickup / handoff: {handoff}."),
        "returned": ("item_returned", f"Item marked returned ({claim['item_ref']})", f"'{claim['item_title']}' has been marked successfully returned to you."),
        "rejected": ("claim_rejected", f"Verification needs more detail ({claim['item_ref']})", f"The holder couldn't confirm ownership yet for '{claim['item_title']}'. {req.reviewer_note.strip()}"[:180]),
    }
    kind, title, msg = kind_map[req.decision]
    hub.push_sync(claim["claimant_id"], kind, title, msg, "claims", claim_id)
    return {"ok": True, "status": req.decision}


# ---------------------------------------------------------------------------
# Notifications & Real-Time SSE Stream
# ---------------------------------------------------------------------------

@app.get("/api/notifications")
def list_notifications(user: Dict[str, Any] = Depends(require_user)):
    notes = get_user_notifications(user["id"], limit=35)
    unread = sum(1 for n in notes if not n["is_read"])
    return {"notifications": notes, "unread_count": unread}


@app.post("/api/notifications/read-all")
def mark_all_read(user: Dict[str, Any] = Depends(require_user)):
    conn = get_connection()
    conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/notifications/{notification_id}/read")
def mark_one_read(notification_id: int, user: Dict[str, Any] = Depends(require_user)):
    conn = get_connection()
    conn.execute(
        "UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?",
        (notification_id, user["id"]),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/api/events/stream")
async def sse_stream(token: Optional[str] = Query(default=None)):
    payload = decode_token(token) if token else None
    if not payload:
        raise HTTPException(status_code=401, detail="Valid token required for event stream.")
    return StreamingResponse(
        hub.stream_for_user(payload["uid"]),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Engine Lab endpoints (Image Similarity, DB stats, Live weight reranking)
# ---------------------------------------------------------------------------

@app.get("/api/engine/stats")
def engine_stats():
    stats = get_schema_stats()
    conn = get_connection()
    avg_match = conn.execute("SELECT AVG(total_score) FROM matches WHERE status != 'dismissed'").fetchone()[0]
    with_photo = conn.execute("SELECT COUNT(*) FROM items WHERE image_path IS NOT NULL").fetchone()[0]
    total_items = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    returned = conn.execute("SELECT COUNT(*) FROM items WHERE status = 'returned'").fetchone()[0]
    open_lost = conn.execute("SELECT COUNT(*) FROM items WHERE report_type = 'lost' AND status IN ('open', 'matched', 'claimed')").fetchone()[0]
    open_found = conn.execute("SELECT COUNT(*) FROM items WHERE report_type = 'found' AND status IN ('open', 'matched', 'claimed')").fetchone()[0]
    conn.close()
    return {
        "schema": stats,
        "metrics": {
            "total_items": total_items,
            "with_photo": with_photo,
            "open_lost": open_lost,
            "open_found": open_found,
            "returned": returned,
            "avg_match_score": round(avg_match, 4) if avg_match else 0.0,
        },
        "algorithms": {
            "image": [
                "2D DCT Perceptual Hash (pHash, 64-bit Hamming)",
                "Gradient Difference Hash (dHash, 64-bit Hamming)",
                "Center-Weighted HSV Histogram (72 bins, Bhattacharyya + Intersection)",
                "Spatial 4×4 RGB Color Layout & Median-Cut Palette",
                "Sobel 4×4×4 Gradient Orientation Descriptor",
            ],
            "search": [
                "SQLite FTS5 Virtual Table (Porter stemmer + unicode61)",
                "Weighted BM25 Field Ranking (title 4×, brand 3×, color 2.5×)",
                "Corpus TF-IDF Cosine Similarity + Title Bigram Dice",
                "Haversine Campus Spatial Distance & Temporal Decay",
            ],
            "privacy": [
                "Row-separated item_private_notes table",
                "Secret clues hidden from public/search endpoints",
                "Claim answers visible only to holder, claimant, and staff",
                "PBKDF2-HMAC-SHA256 passwords & HMAC-signed tokens",
            ],
        },
    }


@app.post("/api/engine/compare")
def engine_compare(req: CompareRequest):
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT i.*, z.name AS zone_name, z.short_code AS zone_code, z.lat, z.lng, z.desk_location
        FROM items i JOIN zones z ON z.id = i.zone_id
        """
    ).fetchall()
    items = [dict(r) for r in rows]
    item_a = next((i for i in items if i["id"] == req.item_a_id), None)
    item_b = next((i for i in items if i["id"] == req.item_b_id), None)
    if not item_a or not item_b:
        conn.close()
        raise HTTPException(status_code=404, detail="One or both items were not found.")

    vectors, _ = build_tfidf_index(items)
    fa = conn.execute("SELECT * FROM item_features WHERE item_id = ?", (req.item_a_id,)).fetchone()
    fb = conn.execute("SELECT * FROM item_features WHERE item_id = ?", (req.item_b_id,)).fetchone()
    conn.close()

    feat_a = deserialize_feature_row(fa) if fa else None
    feat_b = deserialize_feature_row(fb) if fb else None

    res = score_pair(item_a, item_b, vectors.get(item_a["id"], {}), vectors.get(item_b["id"], {}), feat_a, feat_b)
    return {
        "item_a": {
            "id": item_a["id"],
            "title": item_a["title"],
            "thumb": item_a["image_thumb_path"],
            "report_type": item_a["report_type"],
            "zone_code": item_a["zone_code"],
            "dominant_colors": feat_a["dominant_colors"] if feat_a else [],
            "phash": feat_a["phash"] if feat_a else None,
            "dhash": feat_a["dhash"] if feat_a else None,
        },
        "item_b": {
            "id": item_b["id"],
            "title": item_b["title"],
            "thumb": item_b["image_thumb_path"],
            "report_type": item_b["report_type"],
            "zone_code": item_b["zone_code"],
            "dominant_colors": feat_b["dominant_colors"] if feat_b else [],
            "phash": feat_b["phash"] if feat_b else None,
            "dhash": feat_b["dhash"] if feat_b else None,
        },
        "comparison": res,
    }


@app.post("/api/engine/rerank")
def engine_rerank(req: RerankRequest):
    weights = {
        "image": max(0.0, req.image),
        "text": max(0.0, req.text),
        "category": max(0.0, req.category),
        "location": max(0.0, req.location),
        "time": max(0.0, req.time),
    }
    return {"weights": weights, "pairs": dynamic_rerank(weights)}
