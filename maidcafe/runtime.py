"""봇 런타임 — 메이드 한 명 = 디스코드 봇 하나.

· 각자 자기 이름·아바타·상태 메시지를 가짐
· `#카페-홀`(또는 이름으로 부르면 어디서든) 실시간 응답
· 4명이 동시에 답하지 않도록 Coordinator + SQLite 잠금으로 조율
· 가끔 다른 메이드가 옆에서 티키타카
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict, deque
from datetime import datetime

import discord
from discord.ext import commands, tasks

from . import engine as engine_mod
from . import menu, render
from .cafe import Cafe
from .personas import Persona
from .store import level_for
from .ui import to_embed

log = logging.getLogger("maidcafe.bot")


# ── 채널별 대화 기억 (AI 문맥·티키타카용) ────────────────────
class ChannelMemory:
    def __init__(self, size: int = 18):
        self.size = size
        self._data: dict[int, deque[tuple[str, str]]] = defaultdict(
            lambda: deque(maxlen=size))

    def add(self, channel_id: int, speaker: str, text: str) -> None:
        self._data[channel_id].append((speaker, text))

    def history(self, channel_id: int) -> list[tuple[str, str]]:
        return list(self._data[channel_id])


MEMORY = ChannelMemory()


class MaidClient(commands.Bot):
    def __init__(self, cafe: Cafe, persona: Persona, *, is_head: bool = False):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(
            command_prefix="!", intents=intents, help_command=None,
            activity=discord.CustomActivity(name=persona.statuses[0]),
            status=discord.Status.online,
        )
        self.cafe = cafe
        self.persona = persona
        self.is_head = is_head
        self._status_idx = 0
        self._ready_done = False

    # ── 준비 ────────────────────────────────────────────────
    async def setup_hook(self) -> None:
        from .ui import make_menu_view
        # 재시작해도 버튼이 동작하도록 persistent view 등록
        self.add_view(make_menu_view(self.cafe))
        if self.is_head:
            from .commands import register
            register(self.tree, self.cafe)
            self.tree.on_error = self.on_app_command_error

    async def on_ready(self) -> None:
        log.info("🎀 %s 로그인 완료 (%s / id=%s)", self.persona.name, self.user, self.user.id)
        if self._ready_done:
            return
        self._ready_done = True

        from .server_setup import REQUIRED_PERMS, invite_url
        log.info("   %s 초대 링크: %s", self.persona.name, invite_url(self.user.id, REQUIRED_PERMS))

        await self.sync_app_commands()
        await self.sync_nickname()
        await self.sync_avatar()
        if not self.status_loop.is_running():
            self.status_loop.start()
        if self.is_head:
            await self.maybe_auto_setup()
            await self.start_chatter()
            if not self.chatter_watchdog.is_running():
                self.chatter_watchdog.start()

    async def sync_app_commands(self) -> None:
        if not self.is_head:
            return
        try:
            if self.cafe.settings.head_guild_id:
                guild = discord.Object(id=self.cafe.settings.head_guild_id)
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
                log.info("슬래시 명령 %d개를 길드(%s)에 동기화",
                         len(self.tree.get_commands()), self.cafe.settings.head_guild_id)
            else:
                synced = await self.tree.sync()
                log.info("슬래시 명령 %d개를 전역 동기화 (반영까지 최대 1시간)", len(synced))
        except Exception:
            log.exception("슬래시 명령 동기화 실패")

    async def sync_nickname(self) -> None:
        for guild in self.guilds:
            try:
                await guild.me.edit(nick=f"{self.persona.emoji} {self.persona.name}")
            except discord.HTTPException:
                pass

    async def sync_avatar(self) -> None:
        """봇 아바타를 생성한 일러스트로 한 번만 설정 (디스코드 제한: 시간당 2회)."""
        if not self.cafe.settings.avatar_sync:
            return
        path = self.persona.avatar_path
        if not path.is_file():
            log.warning("%s 아바타 파일이 없습니다: %s", self.persona.name, path)
            return
        marker = self.cafe.settings.db_path.parent / f".avatar_synced_{self.persona.key}"
        if marker.exists():
            return
        try:
            await self.user.edit(avatar=path.read_bytes())
            marker.write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
            log.info("%s 아바타 설정 완료", self.persona.name)
        except discord.HTTPException as exc:
            log.warning("%s 아바타 설정 실패(%s). 디스코드 개발자 포털에서 직접 올려주세요.",
                        self.persona.name, exc)

    async def maybe_auto_setup(self) -> None:
        if not self.cafe.settings.auto_setup:
            return
        from .server_setup import setup_guild
        for guild in self.guilds:
            try:
                await setup_guild(self.cafe, guild)
                log.info("자동 세팅 완료: %s", guild.name)
            except Exception:
                log.exception("자동 세팅 실패: %s", getattr(guild, "name", guild.id))

    @tasks.loop(minutes=1)
    async def chatter_watchdog(self) -> None:
        """수다방 루프가 멈춰 있으면 다시 켠다 (1분마다 점검)."""
        try:
            room = self.cafe.ensure_chatter()
            if not room.alive():
                log.warning("수다방 루프가 멈춰 있어 다시 시작합니다")
                await room.start(client=self)
        except Exception:
            log.exception("수다방 감시 중 오류")

    async def start_chatter(self) -> None:
        """메이드 전용 수다방 — 켜지자마자 첫 대화를 올리고 이후 주기적으로 반복."""
        try:
            room = self.cafe.ensure_chatter()
            await room.start(client=self)
        except Exception:
            log.exception("수다방 시작 실패")

    # ── 상태 메시지 ─────────────────────────────────────────
    @tasks.loop(minutes=9)
    async def status_loop(self) -> None:
        statuses = self.persona.statuses or ("…",)
        self._status_idx = (self._status_idx + 1) % len(statuses)
        try:
            await self.change_presence(
                activity=discord.CustomActivity(name=statuses[self._status_idx]),
                status=discord.Status.online)
        except discord.HTTPException:
            pass

    # ── 메시지 ──────────────────────────────────────────────
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return
        try:
            await self.handle_message(message)
        except Exception:
            log.exception("메시지 처리 중 오류")
        try:
            await self.process_commands(message)
        except Exception:
            log.debug("prefix 명령 처리 실패", exc_info=True)

    def _is_hall(self, message: discord.Message) -> bool:
        if message.guild is None:
            return True
        cfg = self.cafe.hall_id(message.guild.id)
        if cfg:
            return message.channel.id == cfg
        name = getattr(message.channel, "name", "") or ""
        return name == self.cafe.settings.hall_channel or "카페-홀" in name

    async def handle_message(self, message: discord.Message) -> None:
        if getattr(message.author, "bot", False):
            return                      # 다른 메이드/봇의 말에는 반응하지 않는다
        content = (message.content or "").strip()
        mentioned = self.cafe.mentioned_keys(message.mentions or [])
        reply_key = await self._reply_target_key(message)
        if not content and not mentioned and not reply_key:
            return

        hall = self._is_hall(message)
        if not (hall or mentioned or reply_key):
            return

        channel_id = message.channel.id
        route = self.cafe.coordinator.route(
            content, mentioned=mentioned, reply_to=reply_key, channel_id=channel_id)
        if route.maid is None or route.maid.key != self.persona.key:
            return
        if not self.cafe.coordinator.can_speak(channel_id, self.persona.key):
            return

        scope = f"msg:{channel_id}:{message.id}"
        if not self.cafe.coordinator.claim(scope, self.persona):
            return                       # 다른 메이드가 이미 받았다

        name = getattr(message.author, "display_name", None) or message.author.name
        history = MEMORY.history(channel_id)
        ctx = self.cafe.context(message.author.id, name, self.persona.key,
                                history=history, hour=datetime.now().hour)
        text = content or "안녕하세요"

        try:
            async with message.channel.typing():
                reply = await self.cafe.engine.reply(self.persona, text, ctx)
        except Exception:
            reply = engine_mod.FallbackEngine().compose(
                self.persona, engine_mod.classify(text))

        await self._deliver(message, reply)
        self.cafe.coordinator.note(channel_id, self.persona.key)

        # 호감도 적립
        try:
            points, leveled = self.cafe.store.add_chat(message.author.id, self.persona.key)
            if leveled and message.guild is not None:
                _, lv_name = level_for(points)
                await self._safe_send(
                    message.channel, f"… 잠깐, {name}님. 제 마음 속 등급이 **{lv_name}**(으)로 올랐어요.")
        except Exception:
            log.debug("호감도 적립 실패", exc_info=True)

        # 채팅으로 주문한 경우
        item = menu.detect(text)
        if item is not None and engine_mod.classify(text) == "order":
            await self._take_chat_order(message, item, name)

        # 티키타카
        chime = self.cafe.coordinator.pick_chime(channel_id, self.persona)
        if chime is not None:
            asyncio.create_task(self._chime_later(message.channel, chime, reply))

    async def _reply_target_key(self, message: discord.Message) -> str | None:
        if message.reference is None:
            return None
        ref = message.reference.resolved
        if ref is None and message.reference.message_id:
            try:
                ref = await message.channel.fetch_message(message.reference.message_id)
            except (discord.NotFound, discord.HTTPException):
                return None
        if isinstance(ref, discord.Message) and ref.author.bot:
            return self.cafe.key_by_user_id(ref.author.id)
        return None

    async def _deliver(self, message: discord.Message, text: str) -> None:
        MEMORY.add(message.channel.id, self.persona.name, text)
        try:
            await message.reply(text, mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await self._safe_send(message.channel, text)

    async def _safe_send(self, channel, content: str = None, **kwargs) -> discord.Message | None:
        try:
            return await channel.send(content=content,
                                      allowed_mentions=discord.AllowedMentions.none(),
                                      **kwargs)
        except discord.HTTPException:
            log.warning("메시지 전송 실패", exc_info=True)
            return None

    async def say(self, channel, content: str = None, **kwargs) -> discord.Message | None:
        """다른 봇(메이드)이나 명령에서 이 봇으로 말을 걸 때 쓰는 공용 입구."""
        return await self._safe_send(channel, content, **kwargs)

    async def _take_chat_order(self, message: discord.Message, item: menu.MenuItem,
                               name: str) -> None:
        try:
            profile = self.cafe.store.profile(message.author.id, name)
            points = self.cafe.points_for(self.persona, item, profile)
            result = self.cafe.store.add_order(
                message.author.id, self.persona.key, item.name, item.price,
                points=points, stamps=1 + item.stamp_bonus, channel=message.channel.id)
            await self._safe_send(message.channel,
                                  embed=to_embed(render.receipt_embed(self.persona, item, result)))
        except Exception:
            log.exception("채팅 주문 처리 실패")

    async def _chime_later(self, channel, other: Persona, previous: str) -> None:
        await asyncio.sleep(self.cafe.coordinator.chime_delay())
        line = engine_mod.chime_line(other, previous)
        sent = await self.cafe.say_as(other.key, channel, content=line)
        if sent:
            MEMORY.add(getattr(channel, "id", 0), other.name, line)
            self.cafe.coordinator.note(getattr(channel, "id", 0), other.key)

    # ── 입장 ────────────────────────────────────────────────
    async def on_member_join(self, member: discord.Member) -> None:
        if not self.is_head or member.bot:
            return
        guild = member.guild
        maid = render.featured_maid()
        lobby = None
        cid = self.cafe.channel_id(guild.id, "lobby")
        if cid:
            lobby = guild.get_channel(cid)
        if lobby is None:
            lobby = discord.utils.get(guild.text_channels, name=self.cafe.settings.lobby_channel)
        if lobby is None:
            return
        profile = self.cafe.store.profile(member.id, member.display_name)
        embed = to_embed(render.welcome_embed(maid, member.display_name, profile, featured=True))
        await self.cafe.say_as(maid.key, lobby, embed=embed)
        try:
            from .server_setup import ensure_member_role
            await ensure_member_role(guild, member, self.cafe)
        except Exception:
            pass

    # ── 오류 ────────────────────────────────────────────────
    async def on_app_command_error(self, interaction: discord.Interaction,
                                  error: Exception) -> None:
        log.exception("슬래시 명령 오류", exc_info=error)
        msg = "죄송해요, 잠시 문제가 생겼어요. 조금 뒤에 다시 시도해 주세요."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            pass


class MaidRuntime:
    """메이드 한 명의 실행 단위."""

    def __init__(self, cafe: Cafe, persona: Persona, token: str, *, is_head: bool = False,
                 client: "MaidClient | None" = None):
        self.cafe = cafe
        self.persona = persona
        self.token = token
        self.is_head = is_head
        self.client = client or MaidClient(cafe, persona, is_head=is_head)

    @property
    def user_id(self) -> int | None:
        return self.client.user.id if self.client.user else None

    async def start(self) -> None:
        try:
            await self.client.start(self.token)
        except discord.LoginFailure:
            log.error("❌ %s: 봇 토큰이 올바르지 않습니다. (DISCORD_BOT_TOKEN_%d)",
                      self.persona.name, self.cafe.maids.index(self.persona) + 1)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("❌ %s 봇이 중단됐습니다", self.persona.name)
            await asyncio.sleep(1)
