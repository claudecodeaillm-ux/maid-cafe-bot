"""메뉴판 — 주문 가능한 아이템과 각 메이드의 시그니처."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MenuItem:
    key: str
    name: str
    price: int
    emoji: str
    maid: str          # 이 메뉴를 가장 잘 만드는 메이드
    desc: str
    stamp_bonus: int = 0


MENU: tuple[MenuItem, ...] = (
    MenuItem(
        key="omurice", name="오므라이스 케첩 아트", price=6500, emoji="🍳", maid="shiro",
        desc="주문할 때 원하는 그림을 말하면 케첩으로 그려 드려요. 오늘의 추천은 하트.",
        stamp_bonus=0,
    ),
    MenuItem(
        key="parfait", name="딸기 크림 파르페", price=7000, emoji="🍓", maid="riko",
        desc="직접 딴 딸기와 생크림을 층층이. 리코가 만든 날엔 딸기가 하나 더 들어갑니다.",
        stamp_bonus=1,
    ),
    MenuItem(
        key="latte", name="메이드 라떼", price=5000, emoji="☕", maid="shiro",
        desc="하트 라떼아트가 올라간 시그니처. 원두는 매일 아침 시로가 고릅니다.",
        stamp_bonus=0,
    ),
    MenuItem(
        key="moemoe", name="모에모에 큥~ 스페셜", price=12000, emoji="✨", maid="popo",
        desc="주문하면 메이드가 '모에모에 큥!'을 외워 드립니다. 케이크·음료·쿠키 세트.",
        stamp_bonus=2,
    ),
    MenuItem(
        key="milktea", name="달빛 자장가 밀크티", price=5500, emoji="🌙", maid="luna",
        desc="라벤더·캐모마일을 우린 따뜻한 밀크티. 밤에 마시면 잠이 잘 온다고 합니다.",
        stamp_bonus=0,
    ),
    MenuItem(
        key="pancake", name="폭신 수플레 팬케이크", price=8000, emoji="🥞", maid="popo",
        desc="포포가 뒤집다가 실패한 건 내놓지 않습니다. …대부분은요.",
        stamp_bonus=0,
    ),
)

BY_KEY: dict[str, MenuItem] = {m.key: m for m in MENU}

# 채팅에서 메뉴를 알아듣기 위한 별칭
ALIASES: dict[str, str] = {
    "오므라이스": "omurice", "오므": "omurice", "케첩": "omurice", "밥": "omurice",
    "파르페": "parfait", "딸기": "parfait", "디저트": "parfait",
    "라떼": "latte", "커피": "latte", "카페라떼": "latte",
    "스페셜": "moemoe", "모에모에": "moemoe", "큥": "moemoe",
    "밀크티": "milktea", "차": "milktea", "자장가": "milktea",
    "팬케이크": "pancake", "수플레": "pancake", "케이크": "pancake",
}


def get(key: str) -> MenuItem | None:
    return BY_KEY.get((key or "").strip().lower())


def by_maid(maid_key: str) -> list[MenuItem]:
    items = [m for m in MENU if m.maid == maid_key]
    # 시그니처가 항상 앞에 오도록
    from .personas import get as get_persona
    persona = get_persona(maid_key)
    if persona is not None:
        items.sort(key=lambda m: 0 if m.key == persona.signature_item else 1)
    return items


def detect(text: str) -> MenuItem | None:
    """문장에서 메뉴를 찾습니다. 가장 길게 일치하는 별칭을 우선."""
    low = (text or "").lower()
    best: tuple[int, str] | None = None
    for alias, key in ALIASES.items():
        pos = low.find(alias)
        if pos >= 0:
            score = len(alias)
            if best is None or score > best[0]:
                best = (score, key)
    return get(best[1]) if best else None


def signature_of(maid_key: str) -> MenuItem | None:
    from .personas import get as get_persona
    persona = get_persona(maid_key)
    if persona is not None and get(persona.signature_item) is not None:
        return get(persona.signature_item)
    items = by_maid(maid_key)
    return items[0] if items else None


def menu_lines() -> list[str]:
    return [f"{m.emoji} **{m.name}** · {m.price:,}원" for m in MENU]
