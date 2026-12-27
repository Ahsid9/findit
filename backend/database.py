import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import base64
import time
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "findit.db"
SECRET_FILE = BASE_DIR / ".secret_key"


def _load_or_create_secret() -> bytes:
    env_secret = os.environ.get("FINDIT_SECRET_KEY")
    if env_secret:
        return env_secret.encode("utf-8")
    if SECRET_FILE.exists():
        raw = SECRET_FILE.read_bytes().strip()
        if len(raw) >= 32:
            return raw
    raw = secrets.token_hex(32).encode("utf-8")
    SECRET_FILE.write_bytes(raw)
    try:
        os.chmod(SECRET_FILE, 0o600)
    except OSError:
        pass
    return raw


SECRET_KEY = _load_or_create_secret()


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def hash_password(password: str, salt: Optional[str] = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        120_000,
    )
    return f"pbkdf2_sha256${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt, expected_hex = stored.split("$", 2)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            120_000,
        )
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def create_token(user_id: int, role: str, ttl_seconds: int = 86400 * 7) -> str:
    payload = {
        "uid": user_id,
        "role": role,
        "exp": int(time.time()) + ttl_seconds,
    }
    body = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).rstrip(b"=")
    sig = hmac.new(SECRET_KEY, body, hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=")
    return f"{body.decode('ascii')}.{sig_b64.decode('ascii')}"


def decode_token(token: str) -> Optional[dict]:
    try:
        parts = token.split(".")
        if len(parts) != 2:
            return None
        body_str, sig_str = parts
        expected_sig = hmac.new(
            SECRET_KEY, body_str.encode("ascii"), hashlib.sha256
        ).digest()
        expected_b64 = base64.urlsafe_b64encode(expected_sig).rstrip(b"=").decode("ascii")
        if not hmac.compare_digest(sig_str, expected_b64):
            return None
        padding = "=" * (-len(body_str) % 4)
        payload = json.loads(base64.urlsafe_b64decode(body_str + padding).decode("utf-8"))
        if payload.get("exp", 0) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def init_db() -> None:
    conn = get_connection()
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS zones (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            short_code TEXT NOT NULL,
            campus_area TEXT NOT NULL,
            zone_type TEXT NOT NULL,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            desk_location TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('member', 'staff')),
            department TEXT NOT NULL DEFAULT 'Student',
            avatar_color TEXT NOT NULL DEFAULT '#1D4E45',
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );

        CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ref_code TEXT NOT NULL UNIQUE,
            report_type TEXT NOT NULL CHECK (report_type IN ('lost', 'found')),
            title TEXT NOT NULL,
            category TEXT NOT NULL,
            description TEXT NOT NULL,
            color_tags TEXT NOT NULL DEFAULT '',
            brand TEXT NOT NULL DEFAULT '',
            zone_id INTEGER NOT NULL REFERENCES zones(id),
            location_detail TEXT NOT NULL DEFAULT '',
            event_date TEXT NOT NULL,
            image_path TEXT,
            image_thumb_path TEXT,
            reporter_id INTEGER NOT NULL REFERENCES users(id),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'matched', 'claimed', 'returned', 'closed')),
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );

        -- Strictly separated table so private proof clues never leak in public queries
        CREATE TABLE IF NOT EXISTS item_private_notes (
            item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
            verification_prompt TEXT NOT NULL DEFAULT '',
            secret_clue TEXT NOT NULL DEFAULT '',
            contact_preference TEXT NOT NULL DEFAULT 'In-app message',
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );

        -- Precomputed image descriptors for fast pairwise visual matching
        CREATE TABLE IF NOT EXISTS item_features (
            item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
            dhash TEXT NOT NULL,
            ahash TEXT NOT NULL,
            phash TEXT NOT NULL,
            hsv_hist_json TEXT NOT NULL,
            center_hsv_hist_json TEXT NOT NULL,
            spatial_grid_json TEXT NOT NULL,
            edge_grid_json TEXT NOT NULL,
            dominant_colors_json TEXT NOT NULL,
            img_width INTEGER NOT NULL DEFAULT 0,
            img_height INTEGER NOT NULL DEFAULT 0,
            computed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );

        -- Persisted automated match suggestions with full explainability vector
        CREATE TABLE IF NOT EXISTS matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lost_item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
            found_item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
            total_score REAL NOT NULL,
            image_score REAL,
            text_score REAL NOT NULL,
            category_score REAL NOT NULL,
            location_score REAL NOT NULL,
            time_score REAL NOT NULL,
            distance_meters REAL,
            phash_sim REAL,
            dhash_sim REAL,
            color_sim REAL,
            center_color_sim REAL,
            spatial_sim REAL,
            edge_sim REAL,
            shared_tokens_json TEXT NOT NULL DEFAULT '[]',
            explanation TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'suggested'
                CHECK (status IN ('suggested', 'dismissed', 'claim_pending', 'verified')),
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (lost_item_id, found_item_id)
        );

        -- Private ownership verification claims
        CREATE TABLE IF NOT EXISTS claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id INTEGER REFERENCES matches(id) ON DELETE SET NULL,
            item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
            claimant_id INTEGER NOT NULL REFERENCES users(id),
            finder_id INTEGER NOT NULL REFERENCES users(id),
            challenge_question TEXT NOT NULL,
            claimant_answer TEXT NOT NULL,
            private_contact TEXT NOT NULL DEFAULT '',
            evidence_image_path TEXT,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected', 'returned')),
            reviewer_note TEXT NOT NULL DEFAULT '',
            handoff_location TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            resolved_at TEXT
        );

        -- Persistent real-time notification feed
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            link_type TEXT NOT NULL DEFAULT '',
            link_id INTEGER,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );

        CREATE INDEX IF NOT EXISTS idx_items_type_status ON items(report_type, status);
        CREATE INDEX IF NOT EXISTS idx_items_category ON items(category);
        CREATE INDEX IF NOT EXISTS idx_items_zone ON items(zone_id);
        CREATE INDEX IF NOT EXISTS idx_items_reporter ON items(reporter_id);
        CREATE INDEX IF NOT EXISTS idx_matches_score ON matches(total_score DESC);
        CREATE INDEX IF NOT EXISTS idx_matches_lost ON matches(lost_item_id);
        CREATE INDEX IF NOT EXISTS idx_matches_found ON matches(found_item_id);
        CREATE INDEX IF NOT EXISTS idx_claims_item ON claims(item_id);
        CREATE INDEX IF NOT EXISTS idx_claims_claimant ON claims(claimant_id);
        CREATE INDEX IF NOT EXISTS idx_claims_finder ON claims(finder_id);
        CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, is_read, created_at DESC);

        -- Full-Text Search (FTS5) virtual table for fast BM25 ranked search
        CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
            title,
            description,
            category,
            brand,
            color_tags,
            location_detail,
            content='items',
            content_rowid='id',
            tokenize='porter unicode61'
        );

        CREATE TRIGGER IF NOT EXISTS items_ai AFTER INSERT ON items BEGIN
            INSERT INTO items_fts(rowid, title, description, category, brand, color_tags, location_detail)
            VALUES (new.id, new.title, new.description, new.category, new.brand, new.color_tags, new.location_detail);
        END;

        CREATE TRIGGER IF NOT EXISTS items_ad AFTER DELETE ON items BEGIN
            INSERT INTO items_fts(items_fts, rowid, title, description, category, brand, color_tags, location_detail)
            VALUES ('delete', old.id, old.title, old.description, old.category, old.brand, old.color_tags, old.location_detail);
        END;

        CREATE TRIGGER IF NOT EXISTS items_au AFTER UPDATE ON items BEGIN
            INSERT INTO items_fts(items_fts, rowid, title, description, category, brand, color_tags, location_detail)
            VALUES ('delete', old.id, old.title, old.description, old.category, old.brand, old.color_tags, old.location_detail);
            INSERT INTO items_fts(rowid, title, description, category, brand, color_tags, location_detail)
            VALUES (new.id, new.title, new.description, new.category, new.brand, new.color_tags, new.location_detail);
        END;
        """
    )

    conn.commit()
    conn.close()


def get_schema_stats() -> dict:
    conn = get_connection()
    tables = [
        "zones",
        "users",
        "items",
        "item_private_notes",
        "item_features",
        "matches",
        "claims",
        "notifications",
    ]
    counts = {}
    for t in tables:
        counts[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    fts_rows = conn.execute("SELECT COUNT(*) FROM items_fts").fetchone()[0]
    counts["items_fts"] = fts_rows
    db_size_kb = round(DB_PATH.stat().st_size / 1024, 1) if DB_PATH.exists() else 0
    indexes = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%' ORDER BY name"
        ).fetchall()
    ]
    triggers = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' ORDER BY name"
        ).fetchall()
    ]
    conn.close()
    return {
        "engine": "SQLite 3 + FTS5 (Porter Stemmer) + WAL Mode",
        "db_size_kb": db_size_kb,
        "table_counts": counts,
        "indexes": indexes,
        "triggers": triggers,
    }
