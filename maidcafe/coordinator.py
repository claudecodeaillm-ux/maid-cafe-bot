"""응답 조율자 — 4개의 봇 중 '누가' 대답할지 정합니다.

같은 메시지를 4개의 봇이 동시에 받기 때문에
  ① 라우팅은 같은 입력에 항상 같은 결과 (결정적)
  ② 실제 발언권은 SQLite 의 원자적 INSERT 로 한 명만 획득
  ③ 채널·메이드별 쿨다운으로 도배 방지
구조입니다. (봇을 각각 다른 프로세스로 돌려도 ②는 유지됩니다)
"""
from __future__ import annotations

import random
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from . import engine, menu
from .personas import ALL, Persona, find_by_name

# 감정선에 따른 우선순위 (결정적) — 슬플 땐 시로가 먼저 나선다
MOOD_BOOST: dict[str, tuple[str, ...]] = {
    "sad": ("shiro", "luna"),
    "affection": ("luna", "shiro"),
    "order": (),
    "compliment": (),
}


@dataclass
class Route:
    maid: Persona | None
    reason: str

    def __bool__(self) -> bool:
        return self.maid is not None


class Coordinator:
    def __init__(
        self,
        store=None,
        rng: random.Random | None = None,
        chat_cooldown: float = 2.5,
        maid_cooldown: float = 8.0,
        chime_chance: float = 0.22,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.store = store
        self.rng = rng or random.Random()
        self.chat_cooldown = chat_cooldown
        self.maid_cooldown = maid_cooldown
        self.chime_chance = chime_chance
        self.clock = clock
        self._last_channel: dict[int, float] = {}
        self._last_maid: dict[str, float] = {}
        self._counts: dict[tuple[int, str], int] = defaultdict(int)
        self._last_maid_by_channel: dict[int, str] = {}
        self._claimed: set[str] = set()

    # ── 라우팅 ──────────────────────────────────────────────
    def route(self, text: str, *, mentioned: Sequence[str] = (),
              reply_to: str | None = None, channel_id: int = 0) -> Route:
        if mentioned:
            for key in mentioned:
                for p in ALL:
                    if p.key == key:
                        return Route(p, "mention")
        if reply_to:
            for p in ALL:
                if p.key == reply_to:
                    return Route(p, "reply")
        named = find_by_name(text)
        if named:
            return Route(named[0], "name")

        low = (text or "").lower()
        scores: list[tuple[int, int, Persona]] = []
        for idx, p in enumerate(ALL):
            score = sum(2 for kw in p.keywords if kw in low)
            # 메뉴가 언급되면 그 메뉴 담당 메이드에게 살짝 가중
            item = menu.detect(low)
            if item and item.maid == p.key:
                score += 2
            scores.append((score, -idx, p))
        best = max(scores, key=lambda t: (t[0], t[1]))
        if best[0] > 0:
            return Route(best[2], "keyword")

        intent = engine.classify(text)
        for key in MOOD_BOOST.get(intent, ()):
            for p in ALL:
                if p.key == key:
                    return Route(p, f"mood:{intent}")

        return Route(self._rotation_next(channel_id), "rotation")

    def _rotation_next(self, channel_id: int) -> Persona:
        def key(p: Persona) -> tuple[int, int]:
            return (self._counts[(channel_id, p.key)], list(ALL).index(p))
        return min(ALL, key=key)

    # ── 발언권 ──────────────────────────────────────────────
    def claim(self, scope: str, maid: Persona) -> bool:
        """메시지 하나당 한 명만. scope 예: 'msg:1234:5678'"""
        if self.store is not None:
            try:
                return bool(self.store.try_claim(scope, maid.key))
            except Exception:
                pass
        if scope in self._claimed:
            return False
        self._claimed.add(scope)
        return True

    # ── 쿨다운 ──────────────────────────────────────────────
    def can_speak(self, channel_id: int, maid_key: str) -> bool:
        now = self.clock()
        if now - self._last_channel.get(channel_id, 0.0) < self.chat_cooldown:
            return False
        if now - self._last_maid.get(maid_key, 0.0) < self.maid_cooldown:
            return False
        return True

    def note(self, channel_id: int, maid_key: str) -> None:
        now = self.clock()
        self._last_channel[channel_id] = now
        self._last_maid[maid_key] = now
        self._counts[(channel_id, maid_key)] += 1
        self._last_maid_by_channel[channel_id] = maid_key

    # ── 티키타카 ────────────────────────────────────────────
    def pick_chime(self, channel_id: int, first: Persona) -> Persona | None:
        if self.rng.random() >= self.chime_chance:
            return None
        others = [p for p in ALL if p.key != first.key]
        if not others:
            return None
        # 최근에 말한 메이드는 살짝 피한다
        last = self._last_maid_by_channel.get(channel_id)
        pool = [p for p in others if p.key != last] or others
        return self.rng.choice(pool)

    def chime_delay(self) -> float:
        return self.rng.uniform(1.1, 2.6)
