"""Cafe — 설정·저장소·엔진·봇 런타임을 한데 묶은 파사드.

봇 4개가 이 객체 하나를 공유합니다. (같은 프로세스)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from . import engine as engine_mod
from . import menu
from .config import Settings
from .coordinator import Coordinator
from .personas import ALL, Persona
from .render import featured_maid
from .store import Store


@dataclass
class Cafe:
    settings: Settings
    store: Store
    engine: engine_mod.ReplyEngine
    coordinator: Coordinator
    runtimes: dict[str, Any] = field(default_factory=dict)
    chatter: Any = None                       # chatter.ChatterRoom (bot.py에서 채움)
    chatter_ai: Any = None                    # 수다방 전용 AI (더 큰 모델)

    # ── 메이드 ──────────────────────────────────────────────
    @property
    def maids(self) -> tuple[Persona, ...]:
        return ALL

    def persona(self, key: str) -> Persona | None:
        for p in ALL:
            if p.key == key:
                return p
        return None

    def runtime(self, key: str):
        return self.runtimes.get(key)

    def key_by_user_id(self, user_id: int | None) -> str | None:
        """디스코드 봇 user id → 메이드 key"""
        if not user_id:
            return None
        for key, rt in self.runtimes.items():
            uid = getattr(rt, "user_id", None)
            if uid is not None and int(uid) == int(user_id):
                return key
        return None

    def mentioned_keys(self, users) -> list[str]:
        """멘션된 사용자 중 메이드인 사람만, 순서 유지."""
        keys: list[str] = []
        for u in users or ():
            key = self.key_by_user_id(getattr(u, "id", None))
            if key and key not in keys:
                keys.append(key)
        return keys

    async def say_as(self, key: str, channel, **kwargs):
        """해당 메이드의 봇으로 말한다. (없으면 None)"""
        rt = self.runtimes.get(key)
        if rt is None or channel is None:
            return None
        try:
            cid = getattr(channel, "id", None)
            target = None
            get_ch = getattr(rt.client, "get_channel", None)
            if cid is not None and callable(get_ch):
                target = get_ch(cid)
            if target is None and cid is not None:
                fetch_ch = getattr(rt.client, "fetch_channel", None)
                if callable(fetch_ch):
                    target = await fetch_ch(cid)
            if target is None:
                target = channel
            return await rt.client.say(target, **kwargs)
        except Exception:                      # noqa: BLE001
            import logging
            logging.getLogger("maidcafe.cafe").warning("메이드 발화 실패", exc_info=True)
            return None

    def online(self) -> list[Persona]:
        return [p for p in ALL if self.runtimes.get(p.key) is not None]

    def head(self):
        """슬래시 명령을 맡는 봇 (첫 번째로 켜진 메이드)."""
        for p in ALL:
            rt = self.runtimes.get(p.key)
            if rt is not None:
                return rt
        return None

    # ── 채널 ────────────────────────────────────────────────
    def hall_id(self, guild_id: int) -> int | None:
        return self.store.config_get_int(guild_id, "hall_channel")

    def channel_id(self, guild_id: int, kind: str) -> int | None:
        return self.store.config_get_int(guild_id, f"{kind}_channel")

    def ensure_chatter(self):
        """수다방 운영 객체를 돌려준다 (없으면 만든다)."""
        if self.chatter is None:
            from .chatter import ChatterRoom
            self.chatter = ChatterRoom(
                self, interval=getattr(self.settings, "chatter_interval", 420.0))
        return self.chatter

    # ── 주문 ────────────────────────────────────────────────
    def order_maid(self, profile: dict, item: menu.MenuItem,
                   preferred: Persona | None = None) -> Persona:
        """주문을 받을 메이드 — 지정 > 시그니처 담당 > 최애 > 오늘의 메이드."""
        if preferred is not None:
            return preferred
        owner = self.persona(item.maid)
        fav = self.persona(profile.get("favorite") or "")
        if owner and fav and owner.key == fav.key:
            return owner
        if fav is not None and item.key == fav.signature_item:
            return fav
        return owner or feature_fallback(profile)

    def points_for(self, persona: Persona, item: menu.MenuItem, profile: dict) -> int:
        base = max(2, 1 + item.price // 2000)
        if profile.get("favorite") == persona.key:
            base += 1
        if item.key == persona.signature_item:
            base += 1
        return base

    # ── 대화 ────────────────────────────────────────────────
    def context(self, uid: int, name: str, favorite_key: str | None = None,
                history: Iterable[tuple[str, str]] = (), hour: int = 21):
        profile = self.store.profile(uid, name)
        rows = {r["maid"]: r for r in profile["maids"]}
        row = rows.get(favorite_key or "", None)
        return engine_mod.ChatContext(
            uid=uid, user_name=profile["name"],
            level_name=(row or {}).get("level_name", "견습 손님"),
            points=(row or {}).get("points", 0),
            stamps=(row or {}).get("stamps", 0),
            orders=(row or {}).get("orders", 0),
            favorite=bool(favorite_key and profile.get("favorite") == favorite_key),
            hour=hour, history=tuple(history),
        )


def feature_fallback(profile: dict) -> Persona:
    fav = profile.get("favorite")
    for p in ALL:
        if p.key == fav:
            return p
    return featured_maid()
