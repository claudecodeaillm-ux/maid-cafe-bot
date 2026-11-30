"""SQLite 저장소 — 호감도 · 주문 · 도장 · 방명록 · 서버 설정.

4개의 봇이 같은 파일을 함께 쓰므로 WAL 모드 + 짧은 트랜잭션으로 다룹니다.
(discord.py 없이도 임포트/테스트 가능)
"""
from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Iterable

from .personas import ALL

KST = timezone(timedelta(hours=9))

# (최소 포인트, 이름)
LEVELS: tuple[tuple[int, str], ...] = (
    (0, "견습 손님"),
    (25, "아는 얼굴"),
    (80, "단골"),
    (200, "VIP"),
    (450, "운명의 주인님"),
)
RANKS: tuple[tuple[int, str], ...] = (
    (0, "신규 손님"),
    (100, "홀 단골"),
    (300, "카페 VIP"),
    (700, "메이드들의 전설"),
)
STAMPS_PER_TICKET = 10

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    uid        INTEGER PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    visits     INTEGER NOT NULL DEFAULT 0,
    orders     INTEGER NOT NULL DEFAULT 0,
    spent      INTEGER NOT NULL DEFAULT 0,
    favorite   TEXT,
    tickets    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS affection (
    uid     INTEGER NOT NULL,
    maid    TEXT NOT NULL,
    points  INTEGER NOT NULL DEFAULT 0,
    chats   INTEGER NOT NULL DEFAULT 0,
    orders  INTEGER NOT NULL DEFAULT 0,
    stamps  INTEGER NOT NULL DEFAULT 0,
    last_at TEXT NOT NULL,
    PRIMARY KEY (uid, maid)
);
CREATE TABLE IF NOT EXISTS orders (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    uid     INTEGER NOT NULL,
    maid    TEXT NOT NULL,
    item    TEXT NOT NULL,
    price   INTEGER NOT NULL DEFAULT 0,
    channel INTEGER,
    ts      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS guestbook (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    uid     INTEGER NOT NULL,
    name    TEXT NOT NULL DEFAULT '',
    maid    TEXT,
    content TEXT NOT NULL,
    ts      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS guild_config (
    gid   INTEGER NOT NULL,
    key   TEXT NOT NULL,
    value TEXT,
    PRIMARY KEY (gid, key)
);
CREATE TABLE IF NOT EXISTS claims (
    a_key TEXT PRIMARY KEY,
    maid  TEXT NOT NULL,
    ts    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_aff_maid ON affection(maid, points DESC);
CREATE INDEX IF NOT EXISTS idx_orders_uid ON orders(uid, ts DESC);
"""


def level_for(points: int) -> tuple[int, str]:
    lv = 1
    name = LEVELS[0][1]
    for idx, (need, title) in enumerate(LEVELS, start=1):
        if points >= need:
            lv, name = idx, title
    return lv, name


def next_level_at(points: int) -> int | None:
    for need, _ in LEVELS:
        if points < need:
            return need
    return None


def rank_for(total_points: int) -> tuple[int, str]:
    lv = 1
    name = RANKS[0][1]
    for idx, (need, title) in enumerate(RANKS, start=1):
        if total_points >= need:
            lv, name = idx, title
    return lv, name


def _now() -> str:
    return datetime.now(timezone.utc).astimezone(KST).isoformat(timespec="seconds")


@dataclass
class OrderResult:
    item: str
    price: int
    maid: str
    points: int
    total_points: int
    level: int
    level_name: str
    leveled_up: bool
    stamps: int
    ticket_earned: bool
    tickets: int
    rank: str


class Store:
    def __init__(self, path: str | os.PathLike[str] = "data/maidcafe.sqlite3"):
        self.path = Path(path)
        if self.path.parent and str(self.path.parent) not in ("", "."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self._con.row_factory = sqlite3.Row
        with self._lock:
            self._con.execute("PRAGMA journal_mode=WAL")
            self._con.execute("PRAGMA busy_timeout=8000")
            self._con.executescript(SCHEMA)
            self._con.commit()

    # ── 기본 ────────────────────────────────────────────────
    def close(self) -> None:
        with self._lock:
            self._con.close()

    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._con.execute(sql, tuple(params))
            self._con.commit()
            return cur

    def _row(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._con.execute(sql, tuple(params)).fetchone()

    def _rows(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._con.execute(sql, tuple(params)).fetchall())

    # ── 사용자 ──────────────────────────────────────────────
    def ensure_user(self, uid: int, name: str = "") -> dict:
        now = _now()
        row = self._row("SELECT * FROM users WHERE uid=?", (uid,))
        if row is None:
            self._exec(
                "INSERT INTO users(uid,name,created_at,last_seen) VALUES(?,?,?,?)",
                (uid, name, now, now),
            )
        else:
            self._exec(
                "UPDATE users SET last_seen=?, name=CASE WHEN ?<>'' THEN ? ELSE name END WHERE uid=?",
                (now, name, name, uid),
            )
        return dict(self._row("SELECT * FROM users WHERE uid=?", (uid,)))

    def add_visit(self, uid: int, name: str = "") -> dict:
        self.ensure_user(uid, name)
        self._exec("UPDATE users SET visits=visits+1 WHERE uid=?", (uid,))
        return dict(self._row("SELECT * FROM users WHERE uid=?", (uid,)))

    def set_favorite(self, uid: int, maid: str) -> None:
        self.ensure_user(uid)
        self._exec("UPDATE users SET favorite=? WHERE uid=?", (maid, uid))

    # ── 호감도 ──────────────────────────────────────────────
    def _aff_row(self, uid: int, maid: str) -> sqlite3.Row:
        row = self._row("SELECT * FROM affection WHERE uid=? AND maid=?", (uid, maid))
        if row is None:
            self._exec(
                "INSERT INTO affection(uid,maid,last_at) VALUES(?,?,?)", (uid, maid, _now())
            )
            row = self._row("SELECT * FROM affection WHERE uid=? AND maid=?", (uid, maid))
        assert row is not None
        return row

    def add_chat(self, uid: int, maid: str, points: int = 1) -> tuple[int, bool]:
        """대화 1회 → 호감도 적립. (총 포인트, 레벨업 여부)"""
        self.ensure_user(uid)
        row = self._aff_row(uid, maid)
        before = int(row["points"])
        after = before + max(0, points)
        self._exec(
            "UPDATE affection SET points=?, chats=chats+1, last_at=? WHERE uid=? AND maid=?",
            (after, _now(), uid, maid),
        )
        return after, level_for(after)[0] > level_for(before)[0]

    def add_points(self, uid: int, maid: str, points: int) -> int:
        self.ensure_user(uid)
        row = self._aff_row(uid, maid)
        after = int(row["points"]) + points
        self._exec(
            "UPDATE affection SET points=?, last_at=? WHERE uid=? AND maid=?",
            (after, _now(), uid, maid),
        )
        return after

    def affection(self, uid: int) -> list[dict]:
        """4명 전부에 대한 호감도(없으면 0으로 채움)."""
        rows = {r["maid"]: dict(r) for r in self._rows("SELECT * FROM affection WHERE uid=?", (uid,))}
        out: list[dict] = []
        for p in ALL:
            row = rows.get(p.key) or {"uid": uid, "maid": p.key, "points": 0, "chats": 0,
                                      "orders": 0, "stamps": 0, "last_at": ""}
            points = int(row["points"])
            lv, lv_name = level_for(points)
            out.append({
                "maid": p.key, "persona": p, "points": points,
                "chats": int(row["chats"]), "orders": int(row["orders"]),
                "stamps": int(row["stamps"]), "level": lv, "level_name": lv_name,
                "next_at": next_level_at(points),
            })
        return out

    def best_maid(self, uid: int) -> str | None:
        """가장 호감도가 높은 메이드 (동률이면 먼저 정의된 메이드)."""
        rows = self.affection(uid)
        best = max(rows, key=lambda r: (r["points"], -[p.key for p in ALL].index(r["maid"])))
        return best["maid"] if best["points"] > 0 else None

    # ── 주문 ────────────────────────────────────────────────
    def add_order(self, uid: int, maid: str, item: str, price: int,
                  points: int | None = None, stamps: int = 1,
                  channel: int | None = None) -> OrderResult:
        self.ensure_user(uid)
        gained = points if points is not None else max(1, 2 + price // 2000)
        row = self._aff_row(uid, maid)
        before_pts = int(row["points"])
        before_stamps = int(row["stamps"])

        after_pts = before_pts + gained
        stamps_total = before_stamps + max(0, stamps)
        ticket_earned = stamps_total >= STAMPS_PER_TICKET
        stamps_left = stamps_total % STAMPS_PER_TICKET

        self._exec(
            "UPDATE affection SET points=?, orders=orders+1, stamps=?, last_at=? "
            "WHERE uid=? AND maid=?",
            (after_pts, stamps_left, _now(), uid, maid),
        )
        self._exec(
            "UPDATE users SET orders=orders+1, spent=spent+? WHERE uid=?", (price, uid)
        )
        if ticket_earned:
            self._exec("UPDATE users SET tickets=tickets+1 WHERE uid=?", (uid,))
        self._exec(
            "INSERT INTO orders(uid,maid,item,price,channel,ts) VALUES(?,?,?,?,?,?)",
            (uid, maid, item, price, channel, _now()),
        )
        lv, lv_name = level_for(after_pts)
        total = self.total_points(uid)
        return OrderResult(
            item=item, price=price, maid=maid, points=gained, total_points=after_pts,
            level=lv, level_name=lv_name,
            leveled_up=level_for(before_pts)[0] < lv, stamps=stamps_left,
            ticket_earned=ticket_earned,
            tickets=int(self._row("SELECT tickets FROM users WHERE uid=?", (uid,))["tickets"]),
            rank=rank_for(total)[1],
        )

    def total_points(self, uid: int) -> int:
        row = self._row("SELECT COALESCE(SUM(points),0) AS s FROM affection WHERE uid=?", (uid,))
        return int(row["s"]) if row else 0

    def redeem_ticket(self, uid: int) -> bool:
        row = self._row("SELECT tickets FROM users WHERE uid=?", (uid,))
        if not row or int(row["tickets"]) <= 0:
            return False
        self._exec("UPDATE users SET tickets=tickets-1 WHERE uid=?", (uid,))
        return True

    # ── 프로필 ──────────────────────────────────────────────
    def profile(self, uid: int, name: str = "") -> dict:
        user = self.ensure_user(uid, name)
        aff = self.affection(uid)
        total = sum(r["points"] for r in aff)
        fav = user.get("favorite")
        if not fav:
            fav = self.best_maid(uid)
        rank_lv, rank = rank_for(total)
        return {
            "uid": uid,
            "name": user.get("name") or name or "손님",
            "visits": int(user.get("visits") or 0),
            "orders": int(user.get("orders") or 0),
            "spent": int(user.get("spent") or 0),
            "tickets": int(user.get("tickets") or 0),
            "favorite": fav,
            "total_points": total,
            "rank": rank,
            "rank_level": rank_lv,
            "maids": aff,
        }

    def top_fans(self, maid: str, limit: int = 5) -> list[dict]:
        rows = self._rows(
            "SELECT a.uid, a.points, u.name, u.favorite FROM affection a "
            "LEFT JOIN users u ON u.uid=a.uid WHERE a.maid=? ORDER BY a.points DESC LIMIT ?",
            (maid, limit),
        )
        return [dict(r) for r in rows]

    # ── 방명록 ──────────────────────────────────────────────
    def guestbook_add(self, uid: int, name: str, content: str, maid: str | None = None) -> int:
        cur = self._exec(
            "INSERT INTO guestbook(uid,name,maid,content,ts) VALUES(?,?,?,?,?)",
            (uid, name, maid, content, _now()),
        )
        return int(cur.lastrowid or 0)

    def guestbook_recent(self, limit: int = 5) -> list[dict]:
        return [dict(r) for r in self._rows(
            "SELECT * FROM guestbook ORDER BY id DESC LIMIT ?", (limit,))]

    # ── 서버 설정 ───────────────────────────────────────────
    def config_set(self, gid: int, key: str, value: Any) -> None:
        self._exec(
            "INSERT INTO guild_config(gid,key,value) VALUES(?,?,?) "
            "ON CONFLICT(gid,key) DO UPDATE SET value=excluded.value",
            (gid, key, None if value is None else str(value)),
        )

    def config_get(self, gid: int, key: str, default: Any = None) -> Any:
        row = self._row("SELECT value FROM guild_config WHERE gid=? AND key=?", (gid, key))
        return default if row is None or row["value"] is None else row["value"]

    def config_get_int(self, gid: int, key: str) -> int | None:
        v = self.config_get(gid, key)
        try:
            return int(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def configured_guilds(self) -> list[int]:
        return [int(r["gid"]) for r in self._rows(
            "SELECT DISTINCT gid FROM guild_config WHERE key='hall_channel'")]

    # ── 한 메시지에는 한 명만 응답 (봇 4개 공유 잠금) ──────────
    def try_claim(self, key: str, maid: str) -> bool:
        """먼저 INSERT 한 봇만 True. 다른 프로세스에서 돌려도 안전."""
        cur = self._exec(
            "INSERT OR IGNORE INTO claims(a_key,maid,ts) VALUES(?,?,?)", (key, maid, _now())
        )
        return cur.rowcount == 1

    def claimed_by(self, key: str) -> str | None:
        row = self._row("SELECT maid FROM claims WHERE a_key=?", (key,))
        return str(row["maid"]) if row else None

    def prune_claims(self, keep: int = 500) -> None:
        self._exec(
            "DELETE FROM claims WHERE a_key NOT IN "
            "(SELECT a_key FROM claims ORDER BY ts DESC LIMIT ?)", (keep,)
        )

    def wipe_user(self, uid: int) -> None:
        """테스트/초기화용."""
        for sql in ("DELETE FROM users WHERE uid=?", "DELETE FROM affection WHERE uid=?",
                    "DELETE FROM orders WHERE uid=?"):
            self._exec(sql, (uid,))
