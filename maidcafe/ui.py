"""디스코드 UI — 메뉴 셀렉트·버튼·방명록 모달.

persistent view(custom_id 고정)로 등록해 두어 봇을 재시작해도 버튼이 살아 있습니다.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Iterable

import discord

from . import menu, render
from .cafe import Cafe
from .personas import Persona

log = logging.getLogger("maidcafe.ui")


# ── 임베드 변환 ─────────────────────────────────────────────
def to_embed(data: dict) -> discord.Embed:
    embed = discord.Embed(
        title=data.get("title"),
        description=data.get("description"),
        color=discord.Color(data.get("color", 0xF8935F)),
    )
    if data.get("author"):
        embed.set_author(name=data["author"]["name"])
    for f in data.get("fields", []):
        embed.add_field(name=f["name"], value=f["value"], inline=f.get("inline", False))
    if data.get("thumbnail"):
        embed.set_thumbnail(url=data["thumbnail"]["url"])
    if data.get("footer"):
        embed.set_footer(text=data["footer"]["text"])
    return embed


# ── 주문 처리 (셀렉트·슬래시 공용) ───────────────────────────
async def take_order(cafe: Cafe, interaction: discord.Interaction,
                     preferred: Persona | None, item: menu.MenuItem) -> None:
    if not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True)

    uid = interaction.user.id
    name = getattr(interaction.user, "display_name", None) or interaction.user.name
    profile = cafe.store.profile(uid, name)
    maid = cafe.order_maid(profile, item, preferred)
    points = cafe.points_for(maid, item, profile)
    stamps = 1 + item.stamp_bonus

    result = cafe.store.add_order(
        uid, maid.key, item.name, item.price,
        points=points, stamps=stamps, channel=interaction.channel_id,
    )
    ctx = cafe.context(uid, name, maid.key)
    line = await cafe.engine.reply(maid, f"{item.name} 주문할게요", ctx)
    receipt = to_embed(render.receipt_embed(maid, item, result))

    sent = False
    if interaction.channel is not None:
        sent = bool(await cafe.say_as(maid.key, interaction.channel, content=line))
        if sent:
            await cafe.say_as(maid.key, interaction.channel, embed=receipt)
            await interaction.followup.send(f"{maid.emoji} {maid.name}에게 주문을 전달했어요!", ephemeral=True)
    if not sent:
        await interaction.followup.send(content=line, embed=receipt)

    if interaction.guild is not None:
        role = result.rank
        try:
            from .server_setup import assign_rank_role
            await assign_rank_role(interaction.guild, interaction.user, role, cafe)
        except Exception:                    # 권한 없음 등은 조용히 무시
            log.debug("랭크 역할 지급 실패", exc_info=True)


# ── 셀렉트 / 버튼 ───────────────────────────────────────────
class OrderSelect(discord.ui.Select):
    def __init__(self, cafe: Cafe):
        self.cafe = cafe
        options = []
        for m in menu.MENU:
            owner = next((p for p in cafe.maids if p.key == m.maid), None)
            options.append(discord.SelectOption(
                label=m.name,
                value=m.key,
                emoji=m.emoji,
                description=f"{m.price:,}원 · {owner.name if owner else '담당'} 담당",
            ))
        super().__init__(
            placeholder="🍰 주문할 메뉴를 골라 주세요",
            min_values=1, max_values=1, options=options,
            custom_id="maidcafe:order",
        )

    async def callback(self, interaction: discord.Interaction):
        item = menu.get(self.values[0])
        if item is None:
            await interaction.response.send_message("메뉴를 찾지 못했어요…", ephemeral=True)
            return
        await take_order(self.cafe, interaction, None, item)


class TodayButton(discord.ui.Button):
    def __init__(self, cafe: Cafe):
        self.cafe = cafe
        super().__init__(label="오늘의 메이드", emoji="⭐", style=discord.ButtonStyle.secondary,
                         custom_id="maidcafe:today", row=1)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            embed=to_embed(render.featured_embed()), ephemeral=True)


class AffectionButton(discord.ui.Button):
    def __init__(self, cafe: Cafe):
        self.cafe = cafe
        super().__init__(label="내 호감도", emoji="💗", style=discord.ButtonStyle.primary,
                         custom_id="maidcafe:affection", row=1)

    async def callback(self, interaction: discord.Interaction):
        profile = self.cafe.store.profile(
            interaction.user.id, getattr(interaction.user, "display_name", "") or "")
        await interaction.response.send_message(
            embed=to_embed(render.affection_embed(profile)), ephemeral=True)


class MenuView(discord.ui.View):
    def __init__(self, cafe: Cafe):
        super().__init__(timeout=None)
        self.cafe = cafe
        self.add_item(OrderSelect(cafe))
        self.add_item(TodayButton(cafe))
        self.add_item(AffectionButton(cafe))


def make_menu_view(cafe: Cafe) -> MenuView:
    return MenuView(cafe)


# ── 방명록 모달 ─────────────────────────────────────────────
class GuestbookModal(discord.ui.Modal, title="📖 메이드 방명록"):
    entry = discord.ui.TextInput(
        label="남기고 싶은 말",
        style=discord.TextStyle.paragraph,
        placeholder="오늘의 메이드에게 한마디… (300자까지)",
        max_length=300,
        required=True,
    )

    def __init__(self, cafe: Cafe):
        super().__init__(timeout=None)
        self.cafe = cafe

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True, ephemeral=True)
        text = str(self.entry.value).strip()
        name = getattr(interaction.user, "display_name", None) or interaction.user.name
        profile = self.cafe.store.profile(interaction.user.id, name)
        maid = self.cafe.persona(profile.get("favorite") or "") or render.featured_maid()

        self.cafe.store.guestbook_add(interaction.user.id, name, text, maid.key)
        channel = None
        if interaction.guild is not None:
            gid = interaction.guild.id
            cid = self.cafe.channel_id(gid, "guestbook")
            channel = interaction.guild.get_channel(cid) if cid else None
            if channel is None:
                channel = discord.utils.get(
                    interaction.guild.text_channels,
                    name=self.cafe.settings.guestbook_channel)
        entry = {"content": text, "name": name}
        embed = to_embed(render.guestbook_embed(entry, maid))
        said = False
        if channel is not None:
            said = bool(await self.cafe.say_as(maid.key, channel, embed=embed))
        if not said:
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.followup.send("방명록에 남겼어요 ♡", ephemeral=True)
