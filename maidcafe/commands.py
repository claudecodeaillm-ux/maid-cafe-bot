"""슬래시 명령 — 대표 메이드(첫 번째 봇)가 등록합니다."""
from __future__ import annotations

import asyncio
import logging

import discord
from discord import app_commands

from . import menu, render
from .cafe import Cafe
from .personas import ALL, Persona
from .ui import GuestbookModal, make_menu_view, to_embed, take_order

log = logging.getLogger("maidcafe.commands")

MAID_CHOICES = [app_commands.Choice(name=f"{p.emoji} {p.name} · {p.title}", value=p.key)
                for p in ALL]
ITEM_CHOICES = [app_commands.Choice(name=f"{m.emoji} {m.name} ({m.price:,}원)", value=m.key)
                for m in menu.MENU]


def register(tree: app_commands.CommandTree, cafe: Cafe) -> None:
    def add(cmd):
        tree.add_command(cmd)
        return cmd

    # ── /입장 ───────────────────────────────────────────────
    @add
    @app_commands.command(name="입장", description="카페에 입장하고 오늘의 도장을 받습니다")
    async def enter(interaction: discord.Interaction):
        await interaction.response.defer()
        name = interaction.user.display_name
        profile_before = cafe.store.profile(interaction.user.id, name)
        cafe.store.add_visit(interaction.user.id, name)
        maid = cafe.persona(profile_before.get("favorite") or "") or render.featured_maid()
        cafe.store.add_points(interaction.user.id, maid.key, 2)
        profile = cafe.store.profile(interaction.user.id, name)

        if interaction.guild is not None:
            try:
                from .server_setup import ensure_member_role
                await ensure_member_role(interaction.guild, interaction.user, cafe)
            except Exception:
                pass

        embed = to_embed(render.welcome_embed(
            maid, interaction.user.display_name, profile,
            featured=(maid.key == render.featured_maid().key)))
        said = False
        if interaction.channel is not None:
            said = bool(await cafe.say_as(maid.key, interaction.channel, embed=embed))
        if not said:
            await interaction.followup.send(embed=embed)
        await interaction.followup.send(
            f"🎫 **{maid.name}**에게서 도장 1개를 받았어요! "
            f"(방문 {profile['visits']}회 · {maid.name} 호감도 "
            f"{next((r['points'] for r in profile['maids'] if r['maid'] == maid.key), 0)}p)",
            ephemeral=True)

    # ── /메뉴 ───────────────────────────────────────────────
    @add
    @app_commands.command(name="메뉴", description="메뉴판을 보고 바로 주문합니다")
    async def show_menu(interaction: discord.Interaction):
        profile = cafe.store.profile(interaction.user.id, interaction.user.display_name)
        await interaction.response.send_message(
            embed=to_embed(render.menu_embed(profile)), view=make_menu_view(cafe))

    # ── /주문 ───────────────────────────────────────────────
    @add
    @app_commands.command(name="주문", description="메이드에게 메뉴를 주문합니다")
    @app_commands.describe(메뉴="주문할 메뉴", 메이드="주문을 받을 메이드 (비우면 담당 메이드가 받아요)")
    @app_commands.choices(메이드=MAID_CHOICES, 메뉴=ITEM_CHOICES)
    async def order(interaction: discord.Interaction,
                    메뉴: app_commands.Choice[str],
                    메이드: app_commands.Choice[str] | None = None):
        item = menu.get(메뉴.value)
        if item is None:
            await interaction.response.send_message("그 메뉴는 없어요…", ephemeral=True)
            return
        maid = cafe.persona(메이드.value) if 메이드 else None
        await take_order(cafe, interaction, maid, item)

    # ── /호감도 ─────────────────────────────────────────────
    @add
    @app_commands.command(name="호감도", description="메이드별 호감도와 도장을 봅니다")
    async def affection(interaction: discord.Interaction):
        profile = cafe.store.profile(interaction.user.id, interaction.user.display_name)
        await interaction.response.send_message(
            embed=to_embed(render.affection_embed(profile)), ephemeral=True)

    # ── /프로필 ─────────────────────────────────────────────
    @add
    @app_commands.command(name="프로필", description="내 카페 프로필을 봅니다")
    async def my_profile(interaction: discord.Interaction):
        profile = cafe.store.profile(interaction.user.id, interaction.user.display_name)
        await interaction.response.send_message(
            embed=to_embed(render.profile_embed(profile)), ephemeral=True)

    # ── /오늘의메이드 ───────────────────────────────────────
    @add
    @app_commands.command(name="오늘의메이드", description="오늘의 메이드와 스페셜 메뉴")
    async def today(interaction: discord.Interaction):
        await interaction.response.send_message(embed=to_embed(render.featured_embed()))

    # ── /최애 ───────────────────────────────────────────────
    @add
    @app_commands.command(name="최애", description="최애 메이드를 정합니다")
    @app_commands.describe(메이드="최애로 정할 메이드")
    @app_commands.choices(메이드=MAID_CHOICES)
    async def favorite(interaction: discord.Interaction, 메이드: app_commands.Choice[str]):
        maid = cafe.persona(메이드.value)
        if maid is None:
            await interaction.response.send_message("그런 메이드는 없어요…", ephemeral=True)
            return
        cafe.store.set_favorite(interaction.user.id, maid.key)
        await interaction.response.defer()
        line = await cafe.engine.reply(
            maid, "내 최애가 너야", cafe.context(interaction.user.id, interaction.user.display_name, maid.key))
        said = False
        if interaction.channel is not None:
            said = bool(await cafe.say_as(maid.key, interaction.channel, content=line))
        if not said:
            await interaction.followup.send(line)
        await interaction.followup.send(f"♥ 최애 메이드를 **{maid.name}**(으)로 정했어요.", ephemeral=True)

    # ── /방명록 ─────────────────────────────────────────────
    @add
    @app_commands.command(name="방명록", description="메이드 방명록에 한마디 남깁니다")
    async def guestbook(interaction: discord.Interaction):
        await interaction.response.send_modal(GuestbookModal(cafe))

    # ── /쿠폰 ───────────────────────────────────────────────
    @add
    @app_commands.command(name="쿠폰", description="도장 10개를 무료 음료 쿠폰으로 교환합니다")
    async def coupon(interaction: discord.Interaction):
        ok = cafe.store.redeem_ticket(interaction.user.id)
        profile = cafe.store.profile(interaction.user.id, interaction.user.display_name)
        if not ok:
            stamps = max((r["stamps"] for r in profile["maids"]), default=0)
            await interaction.response.send_message(
                f"아직 쿠폰이 없어요. 도장을 10개 모으면 무료 음료 한 잔! (지금 최고 {stamps}/10)",
                ephemeral=True)
            return
        maid = cafe.persona(profile.get("favorite") or "") or render.featured_maid()
        await interaction.response.defer(thinking=True)
        line = f"쿠폰 확인했어요. 원하는 음료 말씀해 주세요, {maid.honorific}."
        said = False
        if interaction.channel is not None:
            said = bool(await cafe.say_as(maid.key, interaction.channel, content=line))
        if not said:
            await interaction.followup.send(line)
        await interaction.followup.send(
            f"🎫 무료 음료 쿠폰을 사용했어요. 남은 쿠폰 **{profile['tickets']}장**.", ephemeral=True)

    # ── /도움말 ─────────────────────────────────────────────
    @add
    @app_commands.command(name="도움말", description="메이드 카페 사용법")
    async def help_cmd(interaction: discord.Interaction):
        await interaction.response.send_message(embed=to_embed(render.help_embed()), ephemeral=True)

    # ── /수다 (관리자: 지금 바로 한 세션) ───────────────────
    @add
    @app_commands.command(name="수다", description="[관리자] 메이드 전용 수다방에 지금 대화 한 세트를 올립니다")
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    async def chatter_now(interaction: discord.Interaction):
        await interaction.response.defer(thinking=True, ephemeral=True)
        room = cafe.ensure_chatter()
        try:
            await room.start(client=getattr(cafe.head(), "client", None))
            asyncio.create_task(room.post_session(guild=interaction.guild))
        except Exception:
            log.exception("수다 즉시 실행 실패")
            await interaction.followup.send("⚠️ 수다를 시작하지 못했어요. 로그를 확인해 주세요.",
                                            ephemeral=True)
            return
        await interaction.followup.send(
            "💬 수다방에 대화 한 세트를 올릴게요. (약 15초 걸려요)", ephemeral=True)

    # ── /카페세팅 ───────────────────────────────────────────
    @add
    @app_commands.command(name="카페세팅", description="[관리자] 메이드 카페 채널과 역할을 자동으로 만듭니다")
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    async def cafe_setup(interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        from .server_setup import setup_guild
        try:
            summary = await setup_guild(cafe, interaction.guild)
        except PermissionError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        lines = ["🎀 **메이드 카페 세팅 완료!**", ""]
        if summary["created"]:
            lines.append("새로 만든 것: " + ", ".join(summary["created"]))
        if summary["existing"]:
            lines.append("이미 있던 것: " + ", ".join(summary["existing"]))
        lines.append(f"메이드 소개 카드 {summary['cards']}장 · 역할 {len(summary['roles'])}개")
        chatter = summary.get("chatter") or {}
        if chatter.get("locked"):
            lines.append(f"🔒 `{chatter.get('channel', '메이드-수다방')}` — 손님은 읽기만, "
                         f"메이드 {chatter.get('maids', 0)}명만 말하기")
        elif chatter:
            lines.append("⚠️ 수다방 권한을 확인해 주세요: " + str(chatter.get("error") or chatter))
        if summary.get("duplicates"):
            lines.append("⚠️ 이름이 겹치는 채널: "
                         + " / ".join(", ".join(g) for g in summary["duplicates"]))
        lines.append("")
        lines.append("이제 `#카페-홀`에서 메이드 이름을 불러 보세요. `/메뉴` 로 주문도 할 수 있어요.")
        if summary["errors"]:
            lines.append("\n⚠️ " + " / ".join(summary["errors"]))
        await interaction.followup.send("\n".join(lines))

        # 세팅 직후 수다방에서 바로 메이드들이 대화를 시작한다
        try:
            room = cafe.ensure_chatter()
            await room.start(client=getattr(cafe.head(), "client", None))
            asyncio.create_task(room.post_session(guild=interaction.guild))
        except Exception:
            log.exception("수다방 대화 시작 실패")
