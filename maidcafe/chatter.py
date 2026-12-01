"""메이드 전용 수다방 — 손님 없이 메이드끼리 실제로 주고받는 대화.

`#💬-메이드-수다방` 은 손님이 글을 쓸 수 없는 채널입니다. 그래서 이 채널의
대화는 손님 메시지에 대한 응답이 아니라, 메이드들이 스스로 주제를 꺼내고
앞사람 말에 이어서 받아치는 **오케스트레이터 루프**로 만들어집니다.

  · 한 세션 = 3~4마디, 2~4명의 메이드가 번갈아 말함
  · 마디 사이 3~5초 간격 (`say_as` 로 각자 봇 계정에서 발화)
  · NVIDIA NIM 이 있으면 각자의 말투로 AI 생성, 실패하면 로컬 대사로 폴백
  · `on_message` 와 무관하게 동작하므로 봇끼리 무한 루프가 생기지 않음
"""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
from typing import Sequence

from .engine import clean_reply
from .personas import ALL, BY_KEY, Persona

log = logging.getLogger("maidcafe.chatter")

# 수다방 채널 이름 (디스코드는 공백을 `-` 로 바꿔 저장합니다)
CHATTER_CHANNEL_NAME = "💬 메이드 수다방"
CHATTER_CHANNEL_SLUG = "메이드-수다방"


# ────────────────────────────────────────────────────────────
# 주제 — 각 주제는 그 주제를 자연스럽게 꺼내는 메이드(owner)를 가진다
# ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Topic:
    key: str
    title: str                    # AI 프롬프트용 한 줄 설명
    owner: str                    # 이 주제를 먼저 꺼내는 메이드 key
    openers: tuple[str, ...]      # 폴백 첫마디 ({peer} 치환)


TOPICS: tuple[Topic, ...] = (
    Topic("latte", "오늘 라떼아트가 자꾸 기울어서 속상하다", "shiro",
          ("오늘 라떼 하트가 자꾸 기울어서요. {peer} 씨, 잠깐만 봐 줄래요?",
           "새 원두가 들어왔어요. 향이 좋아서 {peer} 씨한테 먼저 보여주고 싶었어요.")),
    Topic("parfait", "딸기 파르페 크림이 잘 안 굳는다", "riko",
          ("…이번 파르페, 딸기를 너무 많이 넣은 것 같아. {peer}, 한번 봐봐.",
           "…크림이 안 굳어서 두 번 다시 만들었어. {peer}, 어디가 문제인지 알겠어?")),
    Topic("tray", "트레이에 컵을 쌓다가 흘릴 뻔했다", "popo",
          ("{peer} 언니!! 나 오늘 트레이 안 흘렸어!! 진짜야!!",
           "앗, 컵이 세 개 남았어… {peer} 언니, 하나만 같이 날라줘!!")),
    Topic("night", "새벽 손님이 없어서 카페가 조용하다", "luna",
          ("…이 시간엔 손님이 없네. {peer}, 되게 조용하지.",
           "달이 밝아서 잠이 안 와. {peer}는 안 졸려?")),
    Topic("floor", "바닥이 미끄러워서 안내문을 붙일지 고민", "shiro",
          ("바닥이 조금 미끄러워요. {peer} 씨, 안내문을 붙이는 게 좋을까요?",
           "홀 정리를 했는데 먼지가 계속 나와요. {peer} 씨 쪽은 어때요?")),
    Topic("sugar", "신메뉴 설탕 양을 줄일지 말지", "riko",
          ("…신메뉴, 설탕을 줄이는 게 낫지 않아? {peer} 생각은 어때.",
           "…이번 시럽, 너무 달아. {peer}, 손님들이 싫어할까 봐.")),
    Topic("music", "카페 배경음악을 바꾸고 싶다", "popo",
          ("{peer} 언니!! 카페 음악 바꿔도 돼? 이거 너무 조용해!!",
           "히히, 나 신나는 노래 찾았어!! {peer} 언니도 들어볼래?")),
    Topic("cat", "창가에 고양이가 또 와서 앉아 있다", "luna",
          ("창가에 고양이가 또 앉았어. {peer}, 봤어?",
           "고양이가 문 앞에서 안 가. {peer}… 뭐 좀 줘볼까.")),
    Topic("guest", "오늘 손님 표정이 유난히 좋아 보였다", "shiro",
          ("오늘 손님 표정이 참 좋아 보이셨어요. {peer} 씨도 그렇게 느꼈죠?",
           "오늘 오신 손님이 제 라떼를 알아보셨어요. {peer} 씨, 기분 좋지 않아요?")),
    Topic("apron", "앞치마 끈이 자수 나서 바늘이 필요하다", "riko",
          ("…앞치마 끈이 자수 났어. {peer}, 바늘 있어?",
           "…단추가 떨어졌어. {peer}, 나중에 좀 꿰매 줄 수 있어?")),
    Topic("oven", "오븐에서 이상한 소리가 난다", "popo",
          ("오븐 소리가 이상해!! {peer} 언니, 이거 원래 이런 소리야?",
           "케이크가 안 부풀었어… {peer} 언니, 나 뭐 잘못한 거 아니지?")),
    Topic("rain", "비가 와서 손님이 안 올 것 같다", "luna",
          ("비 소리 들려. {peer}… 우산은 챙겼어?",
           "비 오는 날엔 손님이 적어. {peer}는 이런 날 좋아해?")),
    Topic("tip", "손님이 팁을 두고 갔다", "riko",
          ("…손님이 팁을 두고 갔어. {peer}, 이거 어떻게 하는 게 맞아?",
           "…영수증 위에 쪽지가 있었어. {peer}, 이런 거 처음이라.")),
    Topic("closing", "오늘 마감을 누가 할지", "shiro",
          ("{peer} 씨, 오늘 마감은 제가 할게요. 내일 일찍 오시죠.",
           "마감 청소가 남았어요. {peer} 씨, 저랑 반씩 나눌래요?")),
)

TOPIC_BY_KEY = {t.key: t for t in TOPICS}


@dataclass(frozen=True)
class Turn:
    speaker: str      # 메이드 이름
    text: str


# ────────────────────────────────────────────────────────────
# 세션 설계 (순수 함수 — 테스트 대상)
# ────────────────────────────────────────────────────────────
def cast_for(topic: Topic, rng: random.Random, maids: Sequence[Persona] = ALL,
             size: int | None = None) -> list[str]:
    """주제를 꺼낸 메이드를 맨 앞에 두고, 2~4명의 출연진을 뽑는다."""
    keys = [p.key for p in maids]
    if not keys:
        return []
    owner = topic.owner if topic.owner in keys else keys[0]
    max_size = min(4, len(keys))
    want = size if size else rng.randint(2, max_size)
    want = max(1, min(int(want), max_size))
    others = [k for k in keys if k != owner]
    rng.shuffle(others)
    return [owner] + others[: want - 1]


def plan_session(rng: random.Random, maids: Sequence[Persona] = ALL,
                 size: int | None = None) -> tuple[Topic, list[str]]:
    topic = rng.choice(TOPICS)
    return topic, cast_for(topic, rng, maids, size)


def session_turns(cast: Sequence[str], count: int) -> list[str]:
    """출연진을 번갈아 돌면서 count 개의 말 순서를 만든다 (첫 마디는 주제를 꺼낸 메이드)."""
    if not cast:
        return []
    count = max(1, int(count))
    return [cast[i % len(cast)] for i in range(count)]


def fallback_turn(persona: Persona, topic: Topic, transcript: Sequence[Turn],
                  rng: random.Random, peers: Sequence[str] = (),
                  used: set[str] | None = None) -> str:
    """NIM 없이도 자연스러운 티키타카를 만드는 로컬 대사."""
    used = used if used is not None else set()
    prev = transcript[-1].speaker if transcript else ""
    peer = ""
    if peers:
        candidates = [p for p in peers if p != persona.name and p != prev]
        peer = rng.choice(candidates or list(peers))

    if not transcript and persona.key == topic.owner:
        pool = list(topic.openers)
    else:
        pool = list(persona.banks.get("chatter") or ())
        if not pool:
            pool = ["…{prev} 말, 나쁘지 않네."]
    fresh = [line for line in pool if line not in used]
    if not fresh:
        used.clear()
        fresh = pool
    line = rng.choice(fresh)
    used.add(line)
    return line.replace("{prev}", prev or "다들").replace("{peer}", peer or "다들")


def chatter_messages(persona: Persona, topic: Topic,
                     transcript: Sequence[Turn]) -> list[dict[str, str]]:
    """메이드끼리 수다용 chat/completions 메시지."""
    rules = (
        "\n\n[수다방 규칙]\n"
        "- 지금은 손님 없이 메이드끼리 쉬는 시간에 수다를 떠는 중입니다.\n"
        f"- 지금 주제: {topic.title}\n"
        "- 앞사람의 말을 짧게 받아서 자연스럽게 이어가세요. 혼잣말이 아니라 대화입니다.\n"
        "- 1문장, 70자 이내. 이름표·따옴표·설명 없이 대사만 씁니다.\n"
        "- AI·모델·프롬프트 같은 말은 절대 하지 않고, 카페 밖 설정도 언급하지 않습니다.\n"
        f"- 다른 메이드: {', '.join(p.name for p in ALL if p.key != persona.key)}."
    )
    msgs: list[dict[str, str]] = [
        {"role": "system", "content": persona.ai_system.strip() + rules}
    ]
    for turn in list(transcript)[-6:]:
        if turn.speaker == persona.name:
            msgs.append({"role": "assistant", "content": turn.text})
        else:
            msgs.append({"role": "user", "content": f"[{turn.speaker}] {turn.text}"})
    ask = (f"이제 {persona.name}(으)로서 다음 한마디만 하세요. 주제: {topic.title}"
           if transcript else
           f"먼저 {persona.name}(으)로서 수다를 시작하세요. 주제: {topic.title}")
    msgs.append({"role": "user", "content": ask})
    return msgs


# ────────────────────────────────────────────────────────────
# 수다방 운영 — 실제로 채널에 올리는 쪽
# ────────────────────────────────────────────────────────────
class ChatterRoom:
    def __init__(self, cafe, *, interval: float = 420.0, min_gap: float = 3.0,
                 max_gap: float = 5.0, turns: tuple[int, int] = (3, 4),
                 rng: random.Random | None = None, startup_delay: float = 6.0,
                 maids: Sequence[Persona] = ALL):
        self.cafe = cafe
        self.interval = max(60.0, float(interval))
        self.min_gap = max(0.0, float(min_gap))
        self.max_gap = max(self.min_gap, float(max_gap))
        self.turns = turns
        self.rng = rng or random.Random()
        self.startup_delay = max(0.0, float(startup_delay))
        self.maids = tuple(maids)
        self._client = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._perms_ready: set[int] = set()
        self.last_session: tuple[str, list[Turn]] | None = None

    # ── 채널 찾기 ───────────────────────────────────────────
    def pick_guild(self, client=None):
        client = client or self._client
        guilds = list(getattr(client, "guilds", []) or [])
        if not guilds:
            return None
        wanted = getattr(self.cafe.settings, "head_guild_id", None)
        if wanted:
            for guild in guilds:
                if getattr(guild, "id", None) == wanted:
                    return guild
        for guild in guilds:
            if self.cafe.channel_id(guild.id, "chatter"):
                return guild
        return guilds[0]

    def channel_for(self, guild):
        if guild is None:
            return None
        cid = self.cafe.channel_id(guild.id, "chatter")
        channel = None
        if cid:
            channel = guild.get_channel(cid)
        if channel is None:
            for ch in getattr(guild, "text_channels", []) or []:
                if CHATTER_CHANNEL_SLUG in (getattr(ch, "name", "") or ""):
                    channel = ch
                    break
        return channel

    def next_delay(self) -> float:
        return max(60.0, self.interval * self.rng.uniform(0.85, 1.15))

    def gap(self) -> float:
        return self.rng.uniform(self.min_gap, self.max_gap)

    async def pause(self, seconds: float) -> None:
        """마디 사이 간격 (테스트에서 0으로 바꿀 수 있게 분리)."""
        if seconds > 0:
            await asyncio.sleep(seconds)

    async def ensure_permissions(self, guild, channel) -> None:
        """네 메이드 봇의 쓰기 권한을 한 번 더 맞춘다.

        자동 세팅이 먼저 돌면 아직 로그인하지 않은 메이드가 빠질 수 있어서,
        첫 수다 직전(모두 접속한 뒤)에 다시 적용한다. 네 명이 다 확인되어야
        완료로 기록하고, 아니면 다음 세션에 또 시도한다.
        """
        gid = getattr(guild, "id", None)
        if gid is not None and gid in self._perms_ready:
            return
        try:
            from .server_setup import apply_chatter_permissions
            info = await apply_chatter_permissions(self.cafe, guild, channel)
        except Exception:                      # noqa: BLE001 — 권한 보정 실패해도 대화는 시도
            log.debug("수다방 권한 재적용 실패", exc_info=True)
            return
        expected = len(getattr(self.cafe, "runtimes", {}) or {}) or len(self.maids)
        if gid is not None and info.get("maids", 0) >= expected and info.get("locked"):
            self._perms_ready.add(gid)

    # ── 한 세션 ─────────────────────────────────────────────
    async def post_session(self, guild=None, *, client=None,
                           turns: int | None = None) -> list[Turn]:
        guild = guild or self.pick_guild(client)
        if guild is None:
            log.warning("수다방: 서버를 찾지 못했습니다.")
            return []
        channel = self.channel_for(guild)
        if channel is None:
            log.warning("수다방: `%s` 채널이 없습니다. /카페세팅 으로 만들어 주세요.",
                        CHATTER_CHANNEL_NAME)
            return []
        await self.ensure_permissions(guild, channel)

        topic, cast = plan_session(self.rng, self.maids)
        count = turns if turns else self.rng.randint(*self.turns)
        keys = session_turns(cast, count)

        transcript: list[Turn] = []
        used: set[str] = set()
        for key in keys:
            persona = self.cafe.persona(key) or BY_KEY.get(key)
            if persona is None:
                continue
            text = await self.line_for(persona, topic, transcript, used)
            if not text:
                continue
            sent = await self.cafe.say_as(key, channel, content=text)
            if sent is None:
                log.warning("수다방: %s 발화 실패 (%s)", persona.name, topic.key)
                break
            transcript.append(Turn(speaker=persona.name, text=text))
            if len(transcript) < len(keys):
                await self.pause(self.gap())

        self.last_session = (topic.key, transcript)
        log.info("수다방 대화 %d마디 (%s): %s", len(transcript), topic.key,
                 " / ".join(f"{t.speaker}: {t.text[:24]}" for t in transcript))
        return transcript

    async def line_for(self, persona: Persona, topic: Topic,
                       transcript: Sequence[Turn], used: set[str]) -> str:
        ai = getattr(getattr(self.cafe, "engine", None), "ai", None)
        if ai is not None:
            try:
                raw = await ai.complete(chatter_messages(persona, topic, transcript))
                out = clean_reply(raw, persona, limit=160)
                if len(out) >= 2 and out not in {t.text for t in transcript}:
                    return out
            except Exception:                      # noqa: BLE001 — AI 실패는 로컬 대사로
                log.debug("수다방 AI 발화 실패 → 로컬 대사", exc_info=True)
        peers = [p.name for p in self.maids if p.key != persona.key]
        return fallback_turn(persona, topic, transcript, self.rng, peers=peers, used=used)

    # ── 루프 ────────────────────────────────────────────────
    async def start(self, client=None) -> None:
        if client is not None:
            self._client = client
        if not getattr(self.cafe.settings, "chatter_enabled", True):
            log.info("수다방: CHATTER_ENABLED=false 로 꺼져 있습니다.")
            return
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name="maidcafe-chatter")

    async def _run(self) -> None:
        try:
            await self.pause(self.startup_delay)
            while not self._stopping:
                try:
                    await self.post_session()
                except asyncio.CancelledError:
                    raise
                except Exception:                  # noqa: BLE001
                    log.exception("수다방 대화 중 오류")
                await self.pause(self.next_delay())
        except asyncio.CancelledError:
            pass

    async def stop(self) -> None:
        self._stopping = True
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except (asyncio.CancelledError, Exception):   # noqa: BLE001
            pass
        self._task = None
