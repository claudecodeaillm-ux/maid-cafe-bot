"""임베드/카드 렌더링 — discord.py 없이 dict 로 만든 뒤 ui 에서 Embed 로 변환."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from . import menu
from .personas import ALL, Persona

KST = timezone(timedelta(hours=9))

BAR_FULL = "▰"
BAR_EMPTY = "▱"

FORTUNES: tuple[str, ...] = (
    "오늘은 평소보다 말이 잘 통하는 날이에요. 먼저 말을 걸어 보세요.",
    "작은 실수가 있어도 웃어넘기면 오히려 호감이 올라가는 날.",
    "따뜻한 걸 마시면 운이 트여요. 라떼든 밀크티든 한 잔.",
    "오늘은 기다리던 답이 조금 늦게 올 수 있어요. 조급해하지 마세요.",
    "누군가에게 칭찬을 한마디 건네면 그게 그대로 돌아오는 날.",
    "조용한 자리가 운을 불러요. 창가 자리를 추천합니다.",
    "오늘의 행운 아이템은 딸기. 파르페를 시켜 보세요.",
)


# ── 유틸 ────────────────────────────────────────────────────
def won(n: int) -> str:
    return f"{int(n):,}원"


def bar(current: int, next_at: int | None, slots: int = 5) -> str:
    if next_at is None:
        return BAR_FULL * slots
    span = max(1, next_at)
    ratio = min(1.0, current / span)
    filled = max(0, min(slots, round(ratio * slots)))
    return BAR_FULL * filled + BAR_EMPTY * (slots - filled)


def featured_maid(day: date | None = None) -> Persona:
    day = day or datetime.now(KST).date()
    return ALL[day.toordinal() % len(ALL)]


def daily_special(day: date | None = None) -> menu.MenuItem:
    day = day or datetime.now(KST).date()
    return menu.MENU[(day.toordinal() * 7) % len(menu.MENU)]


def fortune(day: date | None = None) -> str:
    day = day or datetime.now(KST).date()
    return FORTUNES[day.toordinal() % len(FORTUNES)]


def maid_rows(profile: dict) -> list[dict]:
    return profile.get("maids") or []


def total_points(profile: dict) -> int:
    return sum(int(r.get("points", 0)) for r in maid_rows(profile))


def favorite_persona(profile: dict) -> Persona | None:
    key = profile.get("favorite")
    for p in ALL:
        if p.key == key:
            return p
    return None


def _embed(title: str, description: str = "", color: int = 0xF8935F,
           fields: list[dict] | None = None, footer: str = "",
           thumbnail: str | None = None, author: str | None = None) -> dict:
    data: dict = {"title": title[:256], "color": color}
    if author:
        data["author"] = {"name": author[:256]}
    if description:
        data["description"] = description[:4000]
    if fields:
        data["fields"] = [
            {"name": f["name"][:256], "value": str(f["value"])[:1024],
             "inline": bool(f.get("inline", False))}
            for f in fields
        ]
    if footer:
        data["footer"] = {"text": footer[:2048]}
    if thumbnail:
        data["thumbnail"] = {"url": thumbnail}
    return data


# ── 카드들 ──────────────────────────────────────────────────
def welcome_embed(persona: Persona, member_name: str, profile: dict | None = None,
                  *, featured: bool = False) -> dict:
    profile = profile or {}
    name = member_name or "주인님"
    desc = (
        f"**{name}** 님이 입장하셨어요.\n"
        f"{persona.emoji} **{persona.name}** · {persona.title}\n"
        f"> {persona.greeting}\n\n"
        f"*{persona.tagline}*"
    )
    fields = [
        {"name": "🍰 시그니처", "value": menu.get(persona.signature_item).name, "inline": True},
        {"name": "🎫 오늘의 도장", "value": "첫 방문 · 도장 1개 적립", "inline": True},
    ]
    if featured:
        fields.append({"name": "⭐ 오늘의 메이드", "value": f"오늘은 {persona.name}가 특별히 모시는 날!", "inline": False})
    if profile.get("visits"):
        fields.append({"name": "👋 재방문", "value": f"{profile['visits']}번째 방문", "inline": True})
    return _embed(f"🎀 {persona.name}의 카페에 어서 오세요",
                  desc, persona.color_int, fields,
                  footer="카페-홀에서 메이드들과 이야기해 보세요 · /메뉴 로 주문")


def menu_embed(profile: dict | None = None) -> dict:
    profile = profile or {}
    fav = favorite_persona(profile)
    lines = []
    for m in menu.MENU:
        owner = next((p for p in ALL if p.key == m.maid), None)
        tag = f" {owner.emoji}{owner.name}" if owner else ""
        lines.append(f"{m.emoji} **{m.name}** — {won(m.price)}{tag}")
    desc = "\n".join(lines)
    desc += ("\n\n아래 메뉴에서 골라 주세요. 주문하면 도장이 쌓이고, "
             "10개를 모으면 음료 한 잔이 무료예요.")
    fields = []
    if fav:
        sig = menu.get(fav.signature_item)
        fields.append({"name": f"{fav.emoji} 최애 {fav.name}의 추천",
                       "value": f"**{sig.name}** · {sig.desc}", "inline": False})
    return _embed("📖 오늘의 메뉴판", desc, (fav or featured_maid()).color_int, fields,
                  footer="원하는 메뉴를 선택하면 담당 메이드가 직접 받아 드려요.")


def receipt_embed(persona: Persona, item: menu.MenuItem, result) -> dict:
    """result: store.OrderResult"""
    lines = [
        f"**{item.emoji} {item.name}** · {won(item.price)}",
        f"담당 메이드 · {persona.emoji} {persona.name}",
        "",
        f"{persona.name} 호감도 +{result.points} → **{result.total_points}p** ({result.level_name})",
        f"도장 {result.stamps}/10" + ("  🎫 **무료 음료 쿠폰 +1!**" if result.ticket_earned else ""),
    ]
    if result.leveled_up:
        lines.append(f"✨ {persona.name}와의 관계가 **{result.level_name}**(으)로 올라갔어요!")
    return _embed("🧾 주문 영수증", "\n".join(lines), persona.color_int,
                  [{"name": "카페 랭크", "value": result.rank, "inline": True},
                   {"name": "보유 쿠폰", "value": f"{result.tickets}장", "inline": True}],
                  footer="맛있게 드세요, 주인님 ♡")


def affection_embed(profile: dict) -> dict:
    fav = favorite_persona(profile)
    fields = []
    for row in maid_rows(profile):
        p: Persona = row["persona"]
        mark = " ♥" if fav and p.key == fav.key else ""
        next_at = row.get("next_at")
        extra = f" (다음 {next_at}p)" if next_at else " (MAX)"
        fields.append({
            "name": f"{p.emoji} {p.name}{mark}",
            "value": f"{bar(row['points'], next_at)} {row['points']}p · {row['level_name']}{extra}\n"
                     f"도장 {row['stamps']}/10 · 주문 {row['orders']}회",
            "inline": False,
        })
    desc = (f"**{profile.get('name', '주인님')}** 님의 카페 랭크 · **{profile['rank']}**\n"
            f"총 호감도 **{total_points(profile)}p** · 보유 쿠폰 {profile.get('tickets', 0)}장")
    color = fav.color_int if fav else 0xF8935F
    return _embed("💗 메이드 호감도", desc, color, fields,
                  footer="대화와 주문으로 호감도가 올라요 · 10번째 도장마다 무료 음료")


def profile_embed(profile: dict) -> dict:
    fav = favorite_persona(profile)
    rows = maid_rows(profile)
    best = max(rows, key=lambda r: r["points"]) if rows else None
    fields = [
        {"name": "🏅 카페 랭크", "value": profile["rank"], "inline": True},
        {"name": "👣 방문", "value": f"{profile['visits']}회", "inline": True},
        {"name": "🧾 주문", "value": f"{profile['orders']}회", "inline": True},
        {"name": "💸 누적", "value": won(profile["spent"]), "inline": True},
        {"name": "🎫 쿠폰", "value": f"{profile['tickets']}장", "inline": True},
        {"name": "💗 총 호감도", "value": f"{total_points(profile)}p", "inline": True},
    ]
    if best:
        fields.append({"name": f"최애 메이드 {best['persona'].emoji}",
                       "value": f"**{best['persona'].name}** · {best['points']}p · {best['level_name']}",
                       "inline": False})
    return _embed(f"🎀 {profile.get('name', '주인님')}님의 카페 프로필", "", 
                  fav.color_int if fav else 0xF8935F, fields,
                  footer="주문할수록 단골이 됩니다 · /호감도 로 전체 보기")


def featured_embed(day: date | None = None) -> dict:
    day = day or datetime.now(KST).date()
    p = featured_maid(day)
    special = daily_special(day)
    fields = [
        {"name": "🍰 시그니처", "value": f"**{menu.get(p.signature_item).name}**", "inline": True},
        {"name": "🎁 오늘의 스페셜", "value": f"{special.emoji} **{special.name}** · {won(special.price)} "
                                        f"(+호감도 보너스)", "inline": True},
        {"name": "🔮 오늘의 한마디", "value": f"*{fortune(day)}*", "inline": False},
    ]
    return _embed(f"⭐ 오늘의 메이드 · {p.emoji} {p.name}",
                  f"{p.title} · *{p.tagline}*\n> {p.greeting}",
                  p.color_int, fields, footer=f"{day.isoformat()} · 매일 자정에 바뀝니다")


def profile_card(persona: Persona, *, fan_count: int = 0, top_fan: str = "") -> dict:
    info = menu.get(persona.signature_item)
    fields = [
        {"name": "🎭 성격", "value": persona.trait, "inline": False},
        {"name": "🍰 시그니처", "value": f"**{info.name}** — {info.desc}", "inline": False},
        {"name": "💬 말투", "value": f"{persona.speech} · 손님을 '{persona.honorific}'(이)라고 부름", "inline": True},
        {"name": "💗 단골", "value": f"{fan_count}명", "inline": True},
    ]
    if top_fan:
        fields.append({"name": "👑 최고 단골", "value": top_fan, "inline": True})
    return _embed(f"{persona.emoji} {persona.name} · {persona.title}",
                  f"*{persona.tagline}*\n\n> {persona.intro}", persona.color_int, fields,
                  footer="이 메이드와 이야기하려면 이름을 불러 주세요")


def guestbook_embed(entry: dict, persona: Persona | None) -> dict:
    who = persona.name if persona else "카페"
    return _embed("📖 메이드 방명록",
                  f"> {entry['content']}\n\n— **{entry.get('name') or '손님'}**",
                  persona.color_int if persona else 0xF8935F,
                  [{"name": "기록한 메이드", "value": who, "inline": True}],
                  footer="방명록은 카페에 남습니다")


def help_embed() -> dict:
    cmds = [
        ("/입장", "로비에서 인사하고 도장 1개 받기"),
        ("/메뉴", "메뉴판 보고 바로 주문 (버튼)"),
        ("/주문", "메이드와 메뉴를 골라 주문"),
        ("/호감도", "4명의 메이드별 호감도·도장"),
        ("/프로필", "내 카페 프로필"),
        ("/오늘의메이드", "오늘의 메이드와 스페셜"),
        ("/최애", "최애 메이드 지정"),
        ("/방명록", "방명록 남기기"),
        ("/쿠폰", "도장 10개 → 무료 음료 교환"),
        ("/카페세팅", "관리자: 채널·역할 자동 생성"),
    ]
    return _embed("🎀 메이드 카페 안내",
                  "메이드 4명(시로·리코·포포·루나)이 **각자의 봇**으로 실시간 대화해요.\n"
                  "`#카페-홀`에서 말을 걸거나, 메이드 이름을 불러 보세요.\n"
                  "`#💬-메이드-수다방`은 메이드들끼리 수다를 떠는 방이에요 (손님은 읽기만).\n\n"
                  + "\n".join(f"**{c}** — {d}" for c, d in cmds),
                  0xF8935F, [], footer="모든 기능은 무료 · NVIDIA AI 키는 선택 사항")
