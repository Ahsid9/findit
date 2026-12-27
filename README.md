# FindIt — Smart Lost & Found System

A full-stack Lost & Found platform for universities, campuses, and public spaces built with **FastAPI**, **SQLite 3 + FTS5**, **Pillow** computer vision descriptors, **Server-Sent Events (SSE)**, and **Vanilla HTML/CSS/JS**.

## Key Features
- **Lost & Found Reporting** with drag-and-drop photo uploads, campus zone selection, and private verification clues.
- **Image Similarity Engine** ([`backend/vision.py`](backend/vision.py)):
  - 64-bit 2D DCT **pHash**, gradient **dHash**, and average **aHash** (Hamming distance)
  - Global + **Gaussian center-weighted HSV histograms** (72 bins) to suppress differing backgrounds
  - Median-cut dominant color palette with exponential perceptual similarity
  - 4×4 spatial RGB layout and 4×4×4 Sobel gradient edge descriptors
- **Hybrid Search & Matching** ([`backend/matching.py`](backend/matching.py)):
  - **SQLite FTS5** virtual table with Porter stemming and weighted BM25 ranking
  - **Reverse Image Search** (`POST /api/search/image`)
  - Corpus **TF-IDF cosine similarity** + title character bigram Dice
  - **Haversine** campus distance and exponential temporal decay
  - Adaptive weighting when one or both items lack a photo
- **Private Ownership Verification**:
  - Secret clues live in a row-separated `item_private_notes` table and are never returned by public or search endpoints.
  - Verification answers and contact details are scoped to the claimant, item holder, and campus staff.
- **Real-Time Notifications** ([`backend/events.py`](backend/events.py)):
  - Persistent SQLite feed pushed instantly over **Server-Sent Events** (`GET /api/events/stream`).
- **Engine Lab**: Interactive pairwise visual comparator, live weight-tuning sliders, and SQLite/FTS5 telemetry.

## Run Locally
```bash
cd /home/antigravity/findit
python3 -m backend.seed      # optional: resets demo database
uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

## Demo Accounts (password: `findit2026`)
- `amina@campus.edu` — Student (Owner of cognac leather wallet)
- `bilal@campus.edu` — Student (Owner of navy headphones)
- `nadia@campus.edu` — Staff (Campus Security Desk reviewer)
- `omar@campus.edu` — Student (Finder of navy headphones)
