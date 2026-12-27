"""
Real-Time Notification Hub (Server-Sent Events + SQLite persistence).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Set

from backend.database import get_connection


class NotificationHub:
    def __init__(self) -> None:
        self._subscribers: Dict[int, Set[asyncio.Queue]] = {}

    def subscribe(self, user_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=32)
        self._subscribers.setdefault(user_id, set()).add(q)
        return q

    def unsubscribe(self, user_id: int, q: asyncio.Queue) -> None:
        subs = self._subscribers.get(user_id)
        if not subs:
            return
        subs.discard(q)
        if not subs:
            self._subscribers.pop(user_id, None)

    def push_sync(
        self,
        user_id: int,
        kind: str,
        title: str,
        message: str,
        link_type: str = "",
        link_id: int | None = None,
    ) -> Dict[str, Any]:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO notifications (user_id, kind, title, message, link_type, link_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, kind, title, message, link_type, link_id),
        )
        nid = cur.lastrowid
        row = cur.execute("SELECT * FROM notifications WHERE id = ?", (nid,)).fetchone()
        conn.commit()
        conn.close()
        payload = dict(row)

        # Deliver immediately to any open SSE clients for this user
        subs = list(self._subscribers.get(user_id, ()))
        for q in subs:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass
        return payload

    async def stream_for_user(self, user_id: int):
        q = self.subscribe(user_id)
        try:
            # Send initial connected ping
            yield f"event: connected\ndata: {json.dumps({'user_id': user_id})}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield f"event: notification\ndata: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            self.unsubscribe(user_id, q)


hub = NotificationHub()


def get_user_notifications(user_id: int, limit: int = 30) -> List[Dict[str, Any]]:
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT * FROM notifications
        WHERE user_id = ?
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        """,
        (user_id, limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]
