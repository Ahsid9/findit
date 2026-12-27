"""
Seeds FindIt with realistic campus zones, demo accounts, authentic lost/found items
(using real photographs + Pillow feature extraction), automated matches, a sample
private ownership claim, and initial notifications.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.database import BASE_DIR, get_connection, hash_password, init_db
from backend.events import hub
from backend.matching import recompute_all_matches
from backend.vision import create_thumbnail, extract_features

UPLOADS_DIR = BASE_DIR / "static" / "uploads"
THUMBS_DIR = BASE_DIR / "static" / "uploads" / "thumbs"


def _iso_days_ago(days: float) -> str:
    dt = datetime.now(timezone.utc) - timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M")


def seed_database(force: bool = False) -> None:
    init_db()
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)

    conn = get_connection()
    existing_items = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    if existing_items > 0 and not force:
        conn.close()
        return

    if force:
        conn.executescript(
            """
            DELETE FROM notifications;
            DELETE FROM claims;
            DELETE FROM matches;
            DELETE FROM item_features;
            DELETE FROM item_private_notes;
            DELETE FROM items;
            DELETE FROM users;
            DELETE FROM zones;
            """
        )
        conn.commit()

    cur = conn.cursor()

    zones = [
        ("Main Library", "LIB", "North Quad", "Academic", 31.5204, 74.3587, "Ground Floor Reference Desk"),
        ("Engineering Hall", "ENG", "East Campus", "Academic", 31.5218, 74.3612, "Room E-104 Facilities Office"),
        ("Student Center Café", "STC", "Central Plaza", "Dining", 31.5196, 74.3596, "Information Kiosk Counter"),
        ("Science Auditorium", "SCI", "East Campus", "Lecture Hall", 31.5223, 74.3605, "Lobby Security Station"),
        ("Campus Sports Complex", "GYM", "West Field", "Recreation", 31.5182, 74.3561, "Front Check-in Desk"),
        ("South Transit Gate", "STG", "South Entrance", "Public Transit", 31.5174, 74.3592, "Gate Security Booth"),
        ("Architecture Atrium", "ARC", "North Quad", "Academic", 31.5210, 74.3574, "Atrium Reception"),
        ("Central Courtyard", "CTY", "Central Plaza", "Outdoor", 31.5200, 74.3591, "Student Center Lost & Found"),
    ]
    cur.executemany(
        """
        INSERT INTO zones (name, short_code, campus_area, zone_type, lat, lng, desk_location)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        zones,
    )
    zone_ids = {r[1]: r[0] for r in cur.execute("SELECT id, short_code FROM zones").fetchall()}

    demo_pw = hash_password("findit2026")
    users = [
        ("Amina Tariq", "amina@campus.edu", demo_pw, "member", "Computer Science", "#1D4E45"),
        ("Bilal Hassan", "bilal@campus.edu", demo_pw, "member", "Electrical Engineering", "#2B4560"),
        ("Nadia Qureshi", "nadia@campus.edu", demo_pw, "staff", "Campus Security Desk", "#8B4513"),
        ("Omar Farooq", "omar@campus.edu", demo_pw, "member", "Architecture", "#4A5D4E"),
    ]
    cur.executemany(
        """
        INSERT INTO users (full_name, email, password_hash, role, department, avatar_color)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        users,
    )
    user_ids = {r[1]: r[0] for r in cur.execute("SELECT id, email FROM users").fetchall()}

    # Items dataset — includes 2 authentic photo pairs + 1 green bottle + text-only campus items
    seed_items = [
        {
            "ref_code": "FI-L101",
            "report_type": "lost",
            "title": "Cognac Brown Leather Bifold Wallet",
            "category": "Wallets & Bags",
            "description": "Pebbled cognac brown leather bifold wallet left on an oak study table beside my notebook on the second floor of the Main Library. No cash logo on the outside, softly worn corners.",
            "color_tags": "brown cognac leather",
            "brand": "Fossil",
            "zone": "LIB",
            "location_detail": "2nd floor reading table near north window",
            "event_date": _iso_days_ago(1.4),
            "photo": "wallet_lost.jpg",
            "reporter": "amina@campus.edu",
            "prompt": "Describe a card or hidden note inside the wallet.",
            "secret_clue": "Contains a blue university ID ending in 482 and a folded café punch card with 6 stamps.",
        },
        {
            "ref_code": "FI-F201",
            "report_type": "found",
            "title": "Brown Pebbled Leather Wallet",
            "category": "Wallets & Bags",
            "description": "Found a brown pebbled leather bifold wallet near the Central Courtyard bench close to the library steps. Turned in to the Campus Security Desk for safekeeping.",
            "color_tags": "brown tan leather",
            "brand": "Fossil",
            "zone": "CTY",
            "location_detail": "Bench facing library stairs",
            "event_date": _iso_days_ago(1.1),
            "photo": "wallet_found.jpg",
            "reporter": "nadia@campus.edu",
            "prompt": "Name one card inside and the last 3 digits of any ID, or what folded card is tucked in the back slot.",
            "secret_clue": "Student ID ending in 482, transit pass, and a stamped café loyalty card (6 stamps).",
        },
        {
            "ref_code": "FI-L102",
            "report_type": "lost",
            "title": "Matte Navy Over-Ear Wireless Headphones",
            "category": "Electronics",
            "description": "Matte navy blue noise-canceling over-ear wireless headphones. Left them near the concrete patio bench outside the Student Center Café during lunch. Soft dark navy cushions.",
            "color_tags": "navy blue matte",
            "brand": "Sony",
            "zone": "STC",
            "location_detail": "Concrete patio bench by east entrance",
            "event_date": _iso_days_ago(2.2),
            "photo": "headphones_lost.jpg",
            "reporter": "bilal@campus.edu",
            "prompt": "Any distinctive mark, paired Bluetooth name, or inside ear-cup detail?",
            "secret_clue": "Paired device name is 'Bilal-WH' and there is a faint diagonal scuff on the left ear cup rim.",
        },
        {
            "ref_code": "FI-F202",
            "report_type": "found",
            "title": "Navy Blue Wireless Over-Ear Headphones",
            "category": "Electronics",
            "description": "Discovered matte navy blue wireless over-ear headphones sitting on a wooden study carrel inside Engineering Hall. No zippered case present, battery still turns on.",
            "color_tags": "navy blue dark",
            "brand": "Sony",
            "zone": "ENG",
            "location_detail": "Quiet study carrel row B, 1st floor",
            "event_date": _iso_days_ago(1.8),
            "photo": "headphones_found.jpg",
            "reporter": "omar@campus.edu",
            "prompt": "What is the Bluetooth pairing name or what faint mark appears on one of the ear cups?",
            "secret_clue": "Shows up as 'Bilal-WH' when pairing; tiny diagonal scratch on the outer left cup.",
        },
        {
            "ref_code": "FI-L103",
            "report_type": "lost",
            "title": "Forest Green Insulated Steel Water Bottle",
            "category": "Everyday Gear",
            "description": "Matte forest green 32oz stainless steel insulated water bottle with a brushed silver screw cap and loop handle. Forgot it on the middle wooden bench in Science Auditorium.",
            "color_tags": "green forest matte silver",
            "brand": "Hydro Flask",
            "zone": "SCI",
            "location_detail": "Middle row wooden bench, seat 14",
            "event_date": _iso_days_ago(0.8),
            "photo": "bottle_lost.jpg",
            "reporter": "omar@campus.edu",
            "prompt": "Is there a dent or marking on the underside?",
            "secret_clue": "Small oval dent on the bottom rim and initials 'O.F.' written in faint silver marker underneath.",
        },
        {
            "ref_code": "FI-F203",
            "report_type": "found",
            "title": "Green Matte Metal Water Bottle with Silver Cap",
            "category": "Everyday Gear",
            "description": "Large dark forest green matte insulated bottle with a brushed silver screw top found beside the whiteboard podium after the afternoon physics lecture. No photo attached yet — held at facilities desk.",
            "color_tags": "green matte silver metal",
            "brand": "Hydro Flask",
            "zone": "ENG",
            "location_detail": "Facilities bin outside E-104",
            "event_date": _iso_days_ago(0.4),
            "photo": None,
            "reporter": "nadia@campus.edu",
            "prompt": "Describe any dent or writing on the bottom of the bottle.",
            "secret_clue": "Small dent on base rim and faint 'O.F.' initials underneath.",
        },
        {
            "ref_code": "FI-L104",
            "report_type": "lost",
            "title": "Silver Keychain with Brass Keys & Teal Leather Fob",
            "category": "Keys & Access",
            "description": "Three house keys (two brass, one silver) on a steel split ring with a small teal pebbled leather keychain fob. Dropped somewhere along the walkway from Architecture Atrium to Main Library.",
            "color_tags": "teal brass silver leather",
            "brand": "",
            "zone": "ARC",
            "location_detail": "Covered colonnade walkway",
            "event_date": _iso_days_ago(3.0),
            "photo": None,
            "reporter": "amina@campus.edu",
            "prompt": "Any engraving on the leather fob or key tag?",
            "secret_clue": "Brass tag stamped 'APT 4B' next to the teal fob.",
        },
        {
            "ref_code": "FI-F204",
            "report_type": "found",
            "title": "Brass & Silver Keys on Teal Leather Tag",
            "category": "Keys & Access",
            "description": "Set of three metal keys (brass and silver) with a small teal leather loop fob picked up on a stone bench near the South Transit Gate bus shelter.",
            "color_tags": "teal brass silver",
            "brand": "",
            "zone": "STG",
            "location_detail": "East bus shelter stone bench",
            "event_date": _iso_days_ago(2.6),
            "photo": None,
            "reporter": "bilal@campus.edu",
            "prompt": "What number or text is stamped on the small metal tag?",
            "secret_clue": "Stamped 'APT 4B' on the tiny brass ring plate.",
        },
        {
            "ref_code": "FI-L105",
            "report_type": "lost",
            "title": "Tortoiseshell Eyeglasses in Tan Hard Case",
            "category": "Personal Accessories",
            "description": "Round tortoiseshell prescription glasses inside a snap-shut tan fabric hard case with a microfibre cloth. Might have slipped out of my gym bag near the Campus Sports Complex lockers.",
            "color_tags": "tan brown tortoiseshell",
            "brand": "Warby Parker",
            "zone": "GYM",
            "location_detail": "Men's locker hallway bench",
            "event_date": _iso_days_ago(1.9),
            "photo": None,
            "reporter": "bilal@campus.edu",
            "prompt": "What color is the cleaning cloth inside the case?",
            "secret_clue": "Slate grey cloth printed with a small topographic map pattern.",
        },
        {
            "ref_code": "FI-F205",
            "report_type": "found",
            "title": "Tan Hard Glasses Case with Reading Glasses",
            "category": "Personal Accessories",
            "description": "Light tan snap-close hard case containing dark patterned tortoiseshell frame eyeglasses. Handed in by a visitor at the Student Center Café counter.",
            "color_tags": "tan brown patterned",
            "brand": "Warby Parker",
            "zone": "STC",
            "location_detail": "Corner window booth near outlet",
            "event_date": _iso_days_ago(1.2),
            "photo": None,
            "reporter": "nadia@campus.edu",
            "prompt": "Describe the cloth or inner lining inside the glasses case.",
            "secret_clue": "Grey microfiber cloth with map line pattern.",
        },
    ]

    ref_to_id = {}
    for entry in seed_items:
        img_rel = None
        thumb_rel = None
        photo_file = entry["photo"]
        src_path = UPLOADS_DIR / photo_file if photo_file else None
        if src_path and src_path.exists():
            img_rel = f"/uploads/{photo_file}"
            thumb_name = f"thumb_{Path(photo_file).stem}.jpg"
            thumb_path = THUMBS_DIR / thumb_name
            create_thumbnail(src_path, thumb_path)
            thumb_rel = f"/uploads/thumbs/{thumb_name}"

        cur.execute(
            """
            INSERT INTO items (
                ref_code, report_type, title, category, description, color_tags,
                brand, zone_id, location_detail, event_date, image_path,
                image_thumb_path, reporter_id, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
            """,
            (
                entry["ref_code"],
                entry["report_type"],
                entry["title"],
                entry["category"],
                entry["description"],
                entry["color_tags"],
                entry["brand"],
                zone_ids[entry["zone"]],
                entry["location_detail"],
                entry["event_date"],
                img_rel,
                thumb_rel,
                user_ids[entry["reporter"]],
            ),
        )
        item_id = cur.lastrowid
        ref_to_id[entry["ref_code"]] = item_id

        cur.execute(
            """
            INSERT INTO item_private_notes (item_id, verification_prompt, secret_clue)
            VALUES (?, ?, ?)
            """,
            (item_id, entry["prompt"], entry["secret_clue"]),
        )

        if src_path and src_path.exists():
            feat = extract_features(src_path)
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

    # Run real automated multimodal matching across all seeded items!
    recompute_all_matches()

    # Add 1 sample pending private verification claim so reviewers can test the approval workflow
    conn = get_connection()
    wallet_match = conn.execute(
        "SELECT id, found_item_id, total_score FROM matches WHERE lost_item_id = ? AND found_item_id = ?",
        (ref_to_id["FI-L101"], ref_to_id["FI-F201"]),
    ).fetchone()
    if wallet_match:
        conn.execute(
            """
            INSERT INTO claims (
                match_id, item_id, claimant_id, finder_id, challenge_question,
                claimant_answer, private_contact, status, handoff_location
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 'Main Library Reference Desk')
            """,
            (
                wallet_match["id"],
                wallet_match["found_item_id"],
                user_ids["amina@campus.edu"],
                user_ids["nadia@campus.edu"],
                "Name one card inside and the last 3 digits of any ID, or what folded card is tucked in the back slot.",
                "My campus student ID ending in 482 is in the front sleeve, plus a folded Student Center café punch card with 6 stamps.",
                "amina@campus.edu · ext. 4120",
            ),
        )
        conn.execute("UPDATE matches SET status = 'claim_pending' WHERE id = ?", (wallet_match["id"],))
        conn.execute("UPDATE items SET status = 'claimed' WHERE id = ?", (ref_to_id["FI-F201"],))
        conn.commit()

    # Seed realistic notifications for demo accounts
    hp_match = conn.execute(
        "SELECT id, total_score FROM matches WHERE lost_item_id = ? AND found_item_id = ?",
        (ref_to_id["FI-L102"], ref_to_id["FI-F202"]),
    ).fetchone()
    bottle_match = conn.execute(
        "SELECT id, total_score FROM matches WHERE lost_item_id = ? AND found_item_id = ?",
        (ref_to_id["FI-L103"], ref_to_id["FI-F203"]),
    ).fetchone()
    conn.close()

    if wallet_match:
        hub.push_sync(
            user_ids["amina@campus.edu"],
            "match_found",
            f"Strong match ({round(wallet_match['total_score']*100)}%) for your wallet",
            "Found item 'Brown Pebbled Leather Wallet' at Central Courtyard matches your photo & description.",
            "match",
            wallet_match["id"],
        )
        hub.push_sync(
            user_ids["nadia@campus.edu"],
            "claim_received",
            "New ownership claim to verify",
            "Amina Tariq submitted a private ownership answer for Brown Pebbled Leather Wallet (FI-F201).",
            "claims",
            None,
        )
    if hp_match:
        hub.push_sync(
            user_ids["bilal@campus.edu"],
            "match_found",
            f"Potential match ({round(hp_match['total_score']*100)}%) for your headphones",
            "Found item 'Navy Blue Wireless Over-Ear Headphones' at Engineering Hall visually matches your report.",
            "match",
            hp_match["id"],
        )
        hub.push_sync(
            user_ids["omar@campus.edu"],
            "match_found",
            f"Possible owner found ({round(hp_match['total_score']*100)}%)",
            "Your found Sony headphones matched Bilal's lost report from Student Center Café.",
            "match",
            hp_match["id"],
        )
    if bottle_match:
        hub.push_sync(
            user_ids["omar@campus.edu"],
            "match_found",
            f"Text & zone match ({round(bottle_match['total_score']*100)}%) for water bottle",
            "Green Matte Metal Water Bottle turned in at Engineering Hall matches your lost report.",
            "match",
            bottle_match["id"],
        )


if __name__ == "__main__":
    seed_database(force=True)
    print("FindIt database seeded successfully.")
