"""서버 자동 세팅 — 카테고리 · 채널 · 역할 · 메이드 소개 카드.

`/카페세팅`(관리자) 또는 `python setup_server.py` 로 실행합니다.
여러 번 실행해도 안전합니다(없는 것만 만듦).

채널을 찾을 때는 ① DB에 저장된 채널 ID → ② 이름 그대로 → ③ 공백/쉼표 정규화
→ ④ 이모지를 지운 슬러그 순으로 확인합니다. 재배포·재기동 때 디스코드가
채널 이름을 `🎀-입구-—-어서-오세요-주인님` 처럼 바꿔 저장해도 기존 채널을
찾아내 중복 생성하지 않습니다.
"""
from __future__ import annotations

import logging
import re

import discord

from . import menu, render
from .cafe import Cafe
from .chatter import CHATTER_CHANNEL_NAME
from .personas import ALL

log = logging.getLogger("maidcafe.setup")

CATEGORY_NAME = "🎀 메이드 카페"
ROLE_COLORS = {
    "손님": 0xF8935F,
    "단골": 0xFFB27A,
    "VIP": 0xFFD166,
    "전설": 0xA78BFA,
}
RANK_ROLES = {
    "신규 손님": "🎀 손님",
    "홀 단골": "☕ 단골",
    "카페 VIP": "👑 VIP",
    "메이드들의 전설": "🌟 전설",
}
GUEST_ROLE_NAMES = ("🎀 손님", "☕ 단골", "👑 VIP", "🌟 전설")

CHANNELS = (
    ("lobby", "🎀 입구 — 어서 오세요, 주인님",
     "입장 인사를 남기는 곳. /입장 으로 도장을 받아 가세요."),
    ("hall", "☕ 카페 홀 — 메이드들이 있는 곳",
     "메이드에게 말을 걸어 보세요. 이름을 부르면 그 메이드가 대답해요."),
    ("order", "🧾 주문 카운터",
     "/메뉴 또는 /주문 으로 주문하면 담당 메이드가 직접 받아 드려요."),
    ("chatter", CHATTER_CHANNEL_NAME,
     "메이드들만 말하는 수다방이에요. 손님은 읽기만 할 수 있어요."),
    ("guestbook", "📖 메이드 방명록",
     "오늘의 메이드에게 한마디. /방명록 으로 남길 수 있어요."),
    ("profile", "🖼️ 메이드 소개",
     "네 명의 메이드 프로필. 이름을 불러 대화를 시작해 보세요."),
)


async def _ensure_role(guild: discord.Guild, name: str, color: int) -> discord.Role:
    role = discord.utils.get(guild.roles, name=name)
    if role is not None:
        return role
    return await guild.create_role(
        name=name, color=discord.Color(color), reason="메이드 카페 자동 세팅")


# ── 채널 이름 매칭 ───────────────────────────────────────────
def _normalize_channel_name(name: str) -> str:
    return re.sub(r"[\s,]+", "-", (name or "").strip()).lower()


def channel_slug(name: str) -> str:
    """이모지·기호를 지운 비교용 이름 — `🎀 입구 — 어서 오세요` == `🎀-입구-—-어서-오세요`."""
    return re.sub(r"[^0-9a-z가-힣]+", "-", (name or "").lower()).strip("-")


def _pick_channel(channels, name: str, stored_id: int | None = None):
    """기존 채널 찾기 — (채널, 어떻게 찾았는지) 반환. 없으면 (None, "")."""
    pool = [c for c in (channels or ()) if c is not None]
    if stored_id:
        for ch in pool:
            if getattr(ch, "id", None) == stored_id:
                return ch, "id"

    def oldest(items):
        return sorted(items, key=lambda c: getattr(c, "id", 0) or 0)[0]

    exact = [c for c in pool if getattr(c, "name", "") == name]
    if exact:
        return oldest(exact), "name"
    target = _normalize_channel_name(name)
    near = [c for c in pool if _normalize_channel_name(getattr(c, "name", "")) == target]
    if near:
        return oldest(near), "normalized"
    slug = channel_slug(name)
    if slug:
        near = [c for c in pool if channel_slug(getattr(c, "name", "")) == slug]
        if near:
            return oldest(near), "slug"
    return None, ""


def _find_text_channel(guild: discord.Guild, name: str,
                       stored_id: int | None = None) -> discord.TextChannel | None:
    channel, _ = _pick_channel(getattr(guild, "text_channels", ()), name, stored_id)
    return channel


def _as_text_channel(guild: discord.Guild, channel_id: int | None):
    """ID → 글을 쓸 수 있는 텍스트 채널 (없으면 None)."""
    channel = guild.get_channel(channel_id) if channel_id else None
    if channel is None:
        return None
    if isinstance(channel, discord.TextChannel):
        return channel
    if all(hasattr(channel, attr) for attr in ("edit", "overwrites_for", "send")):
        return channel
    return None


def find_duplicate_channels(guild: discord.Guild) -> list[list[str]]:
    """같은 슬러그로 두 번 이상 생긴 채널 묶음 (재배포 사고 흔적 확인용)."""
    dupes: list[list[str]] = []
    for _key, name, _topic in CHANNELS:
        slug = channel_slug(name)
        if not slug:
            continue
        same = [c.name for c in guild.text_channels if channel_slug(c.name) == slug]
        if len(same) > 1:
            dupes.append(same)
    return dupes


async def _ensure_channel(guild: discord.Guild, category: discord.CategoryChannel,
                          name: str, topic: str, *,
                          cafe: Cafe | None = None,
                          key: str | None = None) -> discord.TextChannel:
    stored = None
    if cafe is not None and key:
        stored = cafe.store.config_get_int(guild.id, f"{key}_channel")
    ch = _find_text_channel(guild, name, stored)
    if ch is not None:
        if getattr(ch, "category_id", None) != category.id:
            try:
                await ch.edit(category=category, reason="메이드 카페 자동 세팅")
            except discord.HTTPException:
                pass
        if topic and not getattr(ch, "topic", None):
            try:
                await ch.edit(topic=topic, reason="메이드 카페 자동 세팅")
            except discord.HTTPException:
                pass
        return ch
    return await guild.create_text_channel(
        name=name, category=category, topic=topic, reason="메이드 카페 자동 세팅")


# ── 메이드 전용 수다방 권한 ──────────────────────────────────
def chatter_overwrites(*, everyone=None, guest_roles=(), maid_members=()):
    """수다방 덮어쓰기 — 손님(@everyone·등급 역할)은 보기·읽기만, 메이드 봇만 쓰기.

    돌려주는 dict 는 `{대상: discord.PermissionOverwrite}` 이며 그대로
    `channel.edit(overwrites=...)` 에 넘길 수 있습니다.
    """
    guest = discord.PermissionOverwrite(
        view_channel=True,
        read_message_history=True,
        send_messages=False,
        send_messages_in_threads=False,
        create_public_threads=False,
        create_private_threads=False,
        add_reactions=False,
        attach_files=False,
        embed_links=False,
        mention_everyone=False,
        use_application_commands=False,
    )
    maid = discord.PermissionOverwrite(
        view_channel=True,
        read_message_history=True,
        send_messages=True,
        send_messages_in_threads=True,
        create_public_threads=False,
        create_private_threads=False,
        add_reactions=True,
        attach_files=True,
        embed_links=True,
        manage_messages=True,
        use_application_commands=True,
    )
    out: dict = {}
    if everyone is not None:
        out[everyone] = guest
    for role in guest_roles or ():
        if role is not None:
            out[role] = guest
    for member in maid_members or ():
        if member is not None:
            out[member] = maid
    return out


def maid_members(guild: discord.Guild, cafe: Cafe | None) -> list:
    """서버 안의 메이드 봇 멤버 4명 (런타임 user id 우선, 없으면 닉네임으로)."""
    found: list = []
    for persona in ALL:
        runtime = getattr(cafe, "runtimes", {}).get(persona.key) if cafe is not None else None
        uid = getattr(runtime, "user_id", None)
        member = guild.get_member(int(uid)) if uid else None
        if member is None:
            member = discord.utils.find(
                lambda m: (getattr(m, "bot", False)
                           and persona.name in ((getattr(m, "nick", None)
                                                 or getattr(m, "name", "") or ""))),
                getattr(guild, "members", ()) or ())
        if member is not None and member not in found:
            found.append(member)
    return found


async def apply_chatter_permissions(cafe: Cafe, guild: discord.Guild,
                                    channel: discord.TextChannel) -> dict:
    """수다방을 '손님 읽기 전용 / 메이드 전용 쓰기'로 맞춘다. 결과 요약 반환."""
    maids = maid_members(guild, cafe)
    guests = [r for r in getattr(guild, "roles", ()) if r.name in GUEST_ROLE_NAMES]
    overwrites = chatter_overwrites(
        everyone=getattr(guild, "default_role", None),
        guest_roles=guests,
        maid_members=maids,
    )
    merged = dict(getattr(channel, "overwrites", {}) or {})
    merged.update(overwrites)
    await channel.edit(overwrites=merged, reason="메이드 전용 수다방 권한")
    everyone_view = channel.overwrites_for(guild.default_role) \
        if getattr(guild, "default_role", None) is not None else None
    info = {
        "channel": channel.name,
        "channel_id": channel.id,
        "maids": len(maids),
        "guest_roles": len(guests),
        "everyone_can_send": bool(getattr(everyone_view, "send_messages", None)),
        "locked": getattr(everyone_view, "send_messages", None) is False,
    }
    log.info("수다방 권한 적용: %s (메이드 %d명 · 손님 역할 %d개 · 잠김=%s)",
             channel.name, info["maids"], info["guest_roles"], info["locked"])
    return info


async def setup_guild(cafe: Cafe, guild: discord.Guild, *,
                      post_cards: bool = True) -> dict:
    """카테고리·채널·역할 생성 + 소개 카드 게시. 결과 요약 dict 반환."""
    summary: dict = {"guild": guild.name, "created": [], "existing": [], "roles": [],
                     "cards": 0, "errors": [], "chatter": None, "duplicates": []}

    if not guild.me.guild_permissions.manage_channels:
        raise PermissionError("채널 관리 권한이 없습니다. 봇 역할에 '채널 관리'를 켜 주세요.")

    category = discord.utils.get(guild.categories, name=CATEGORY_NAME)
    if category is None:
        category = await guild.create_category(CATEGORY_NAME, reason="메이드 카페 자동 세팅")
        summary["created"].append(CATEGORY_NAME)
    else:
        summary["existing"].append(CATEGORY_NAME)

    ids: dict[str, int] = {}
    for key, name, topic in CHANNELS:
        existed = _find_text_channel(
            guild, name, cafe.store.config_get_int(guild.id, f"{key}_channel")) is not None
        ch = await _ensure_channel(guild, category, name, topic, cafe=cafe, key=key)
        ids[key] = ch.id
        (summary["existing"] if existed else summary["created"]).append(name)
        cafe.store.config_set(guild.id, f"{key}_channel", ch.id)

    cafe.store.config_set(guild.id, "category", category.id)
    cafe.store.config_set(guild.id, "hall_channel", ids["hall"])
    cafe.store.config_set(guild.id, "lobby_channel", ids["lobby"])
    cafe.store.config_set(guild.id, "order_channel", ids["order"])
    cafe.store.config_set(guild.id, "chatter_channel", ids["chatter"])
    cafe.store.config_set(guild.id, "guestbook_channel", ids["guestbook"])
    cafe.store.config_set(guild.id, "profile_channel", ids["profile"])
    cafe.store.config_set(guild.id, "setup_done", "1")
    summary["duplicates"] = find_duplicate_channels(guild)

    # 메이드 전용 수다방 — 손님은 읽기만, 메이드 봇만 말하기
    chatter_channel = _as_text_channel(guild, ids["chatter"])
    if chatter_channel is not None:
        try:
            summary["chatter"] = await apply_chatter_permissions(cafe, guild, chatter_channel)
        except discord.HTTPException as exc:
            summary["errors"].append(f"수다방 권한: {exc}")
            summary["chatter"] = {"locked": False, "error": str(exc)}

    # 역할
    if guild.me.guild_permissions.manage_roles:
        for short, label in (("손님", "🎀 손님"), ("단골", "☕ 단골"),
                             ("VIP", "👑 VIP"), ("전설", "🌟 전설")):
            try:
                role = await _ensure_role(guild, label, ROLE_COLORS[short])
                cafe.store.config_set(guild.id, f"role_{short}", role.id)
                summary["roles"].append(label)
            except discord.HTTPException as exc:
                summary["errors"].append(f"역할 {label}: {exc}")

    # 메이드 소개 카드 (각자 자기 봇으로 자기 소개를 올린다)
    if post_cards:
        channel = guild.get_channel(ids["profile"])
        if isinstance(channel, discord.TextChannel):
            existing_pins = []
            try:
                existing_pins = await channel.pins()
            except (discord.HTTPException, AttributeError):
                pass
            if len(existing_pins) < len(ALL):
                try:
                    await channel.purge(limit=20, check=lambda m: m.author.bot and m.pinned is False)
                except (discord.HTTPException, AttributeError):
                    pass
                for p in ALL:
                    fans = cafe.store.top_fans(p.key, 1)
                    top = (fans[0].get("name") or "손님") if fans else ""
                    data = render.profile_card(p, fan_count=len(cafe.store.top_fans(p.key, 100)),
                                               top_fan=top)
                    embed = _card_embed(data, p)
                    ok = await _post_card(cafe, guild, channel, p, embed)
                    if ok:
                        summary["cards"] += 1
            # 환영 안내 (이미 올라가 있으면 중복 게시하지 않음)
            lobby = guild.get_channel(ids["lobby"])
            if isinstance(lobby, discord.TextChannel):
                has_welcome = False
                try:
                    async for msg in lobby.history(limit=5):
                        if msg.author.bot:
                            has_welcome = True
                            break
                except (discord.HTTPException, AttributeError):
                    pass
                if not has_welcome:
                    view = _menu_view(cafe)
                    try:
                        await lobby.send(
                            embed=_to_embed(render.help_embed()),
                            view=view, allowed_mentions=discord.AllowedMentions.none())
                    except discord.HTTPException:
                        pass

    # 서버 닉네임은 각 봇이 on_ready 에서 스스로 맞춥니다 (MaidClient.sync_nickname)
    return summary


def _to_embed(data: dict):
    from .ui import to_embed
    return to_embed(data)


def _menu_view(cafe: Cafe):
    from .ui import make_menu_view
    return make_menu_view(cafe)


def _card_embed(data: dict, p) -> discord.Embed:
    embed = _to_embed(data)
    if p.avatar_path.is_file():
        embed.set_image(url=f"attachment://{p.avatar}")
    return embed


async def _post_card(cafe: Cafe, guild: discord.Guild, channel: discord.TextChannel,
                     persona, embed: discord.Embed) -> bool:
    path = persona.avatar_path
    if not path.is_file():
        ok = bool(await cafe.say_as(persona.key, channel, embed=embed))
        return ok
    file = discord.File(str(path), filename=persona.avatar)
    msg = await cafe.say_as(persona.key, channel, embed=embed, file=file)
    if msg is None:
        try:
            msg = await channel.send(embed=embed, file=file,
                                     allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return False
    try:
        await msg.pin()
    except discord.HTTPException:
        pass
    return True


async def assign_rank_role(guild: discord.Guild, member: discord.Member,
                           rank_name: str, cafe: Cafe) -> None:
    """카페 랭크에 맞는 역할을 붙이고 나머지 랭크 역할은 뗍니다."""
    want = RANK_ROLES.get(rank_name)
    if not want:
        return
    roles = {r.name: r for r in guild.roles}
    target = roles.get(want)
    if target is None:
        return
    remove = [roles[name] for name in RANK_ROLES.values()
              if name != want and name in roles and roles[name] in member.roles]
    if remove:
        try:
            await member.remove_roles(*remove, reason="메이드 카페 랭크 변경")
        except discord.HTTPException:
            pass
    if target not in member.roles:
        try:
            await member.add_roles(target, reason="메이드 카페 랭크")
        except discord.HTTPException:
            pass


async def ensure_member_role(guild: discord.Guild, member: discord.Member, cafe: Cafe) -> None:
    guest = discord.utils.get(guild.roles, name="🎀 손님")
    if guest is None or guest in member.roles:
        return
    try:
        await member.add_roles(guest, reason="메이드 카페 입장")
    except discord.HTTPException:
        pass


def invite_url(client_id: int, perms: int) -> str:
    return discord.utils.oauth_url(client_id, permissions=discord.Permissions(perms),
                                   scopes=("bot", "applications.commands"))


REQUIRED_PERMS = discord.Permissions(
    manage_channels=True,
    manage_roles=True,
    manage_nicknames=True,
    send_messages=True,
    embed_links=True,
    attach_files=True,
    read_message_history=True,
    add_reactions=True,
    manage_messages=True,
    moderate_members=True,
).value
