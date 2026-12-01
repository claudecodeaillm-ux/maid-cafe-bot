"""메이드 전용 수다방 — 손님 없이 메이드끼리 실제로 주고받는 대화.

`#💬-메이드-수다방` 은 손님이 글을 쓸 수 없는 채널입니다. 그래서 이 채널의
대화는 손님 메시지에 대한 응답이 아니라, 메이드들이 스스로 주제를 꺼내고
앞사람 말에 이어서 받아치는 **오케스트레이터 루프**로 만들어집니다.

문맥이 어긋나지 않도록 세 가지를 지킵니다.
  · 주제마다 **세트 대본**(3~4마디)이 있어, AI가 실패해도 같은 주제 안에서 이어진다
  · 직전 대사가 메이드 이름을 부르면 그 메이드가 다음에 말한다 (`addressed_key`)
  · 프롬프트에 직전 대사 원문 + 이 방에서 최근에 오간 대화를 함께 넣는다
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import dataclass
from typing import Iterable, Sequence

from .engine import clean_reply, sanitize
from .personas import ALL, BY_KEY, Persona

log = logging.getLogger("maidcafe.chatter")

# 수다방 채널 이름 (디스코드는 공백을 `-` 로 바꿔 저장합니다)
CHATTER_CHANNEL_NAME = "💬 메이드 수다방"
CHATTER_CHANNEL_SLUG = "메이드-수다방"

# 대본 길이 (마디 수)
MAX_TURNS = 4

# 메이드별 말투 고정 지침 — AI가 극존칭·오타·반말/존대 혼동을 하지 않게
SPEECH_GUIDE: dict[str, str] = {
    "shiro": "부드러운 존댓말(~요, ~세요). 동료는 '리코 씨'처럼 '~씨'로 부른다. "
             "동료에게 '~께서', '~하셨군요' 같은 극존칭은 쓰지 않는다.",
    "riko": "퉁명스러운 반말. 문장을 짧게 끊고 '…'을 자주 쓴다. '흥'은 가끔만. "
            "동료는 '시로 언니'처럼 이름을 부른다. 애교·감탄사는 쓰지 않는다.",
    "popo": "신나고 들뜬 반말. '!!'와 '히히'를 자주 쓴다. 동료는 '시로 언니'처럼 '이름+언니'. "
            "'~께서', '~하셨군요' 같은 극존칭은 절대 쓰지 않는다. 맞춤법을 틀리지 않는다.",
    "luna": "나른하고 느린 반말. '…'을 자주 쓰고 '후암—', '후훗'을 가끔. 동료는 이름만 부른다.",
}
STYLE_EXAMPLE: dict[str, str] = {
    "shiro": "포포 씨, 그럼 안내문은 노란색으로 붙여 주세요.",
    "riko": "…그거, 내가 그릴게. 손대지 마.",
    "popo": "히히, 그럼 포포가 귀여운 걸로 그려볼게!!",
    "luna": "…그럼, 나는 음악을 느리게 틀어둘게.",
}


# ────────────────────────────────────────────────────────────
# 주제 — 주제마다 그 주제를 자연스럽게 꺼내는 메이드와 세트 대본
# ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Topic:
    key: str
    title: str                                  # AI 프롬프트용 한 줄 설명
    owner: str                                  # 이 주제를 먼저 꺼내는 메이드 key
    script: tuple[tuple[str, str], ...]         # ((메이드 key, 대사), ...) — 티키타카 대본


TOPICS: tuple[Topic, ...] = (
    Topic("latte", "오늘 라떼아트 하트가 자꾸 기울어진다", "shiro", (
        ("shiro", "오늘 라떼 하트가 자꾸 기울어서요. 리코 씨, 한번 봐 줄래요?"),
        ("riko", "…하트가 아니라 하트를 그리다 만 거잖아. 손목을 붙여."),
        ("shiro", "아, 손목이군요. …이번엔 제대로 된 것 같아요. 어떤가요?"),
        ("riko", "…흥. 그 정도면 봐줄 만해."),
    )),
    Topic("parfait", "딸기 파르페 크림이 잘 안 굳는다", "riko", (
        ("riko", "…이번 파르페, 딸기를 너무 많이 넣은 것 같아. 시로 언니, 봐봐."),
        ("shiro", "정말 많네요. 대신 크림을 조금 단단하게 올리면 균형이 맞을 거예요."),
        ("riko", "…그렇게 하는 거였어? 알았어, 한 번 더 만들어 볼게."),
        ("shiro", "이번엔 꼭대기에 민트 하나 올려 보세요. 손님이 먼저 알아볼 거예요."),
    )),
    Topic("tray", "트레이에 컵을 쌓다가 흘릴 뻔했다", "popo", (
        ("popo", "루나 언니!! 나 오늘 트레이 안 흘렸어!! 진짜야!!"),
        ("luna", "…응, 봤어. 컵이 안 흔들리더라."),
        ("popo", "히히히!! 칭찬이다!! 그럼 내일은 네 개 들고 와도 돼?!"),
        ("luna", "…그건 안 돼. 두 개부터."),
    )),
    Topic("night", "새벽 손님이 없어 카페가 조용하다", "luna", (
        ("luna", "…이 시간엔 손님이 없네. 시로, 되게 조용하지."),
        ("shiro", "그러네요. 이럴 때일수록 홀 불빛을 조금 낮춰 둘까요?"),
        ("luna", "…좋다. 그럼 음악도 느린 걸로 바꿔 줘."),
        ("shiro", "네, 제가 찾아볼게요. 루나 씨는 잠깐 앉아 있어요."),
    )),
    Topic("floor", "바닥이 미끄러워 안내문을 붙일지 고민", "shiro", (
        ("shiro", "바닥이 조금 미끄러워요. 포포 씨, 안내문을 붙이는 게 좋을까요?"),
        ("popo", "응!! 내가 귀여운 걸로 그려도 돼?!"),
        ("shiro", "그럼요. 다만 '미끄럼 주의'라는 글씨는 꼭 넣어 주세요."),
        ("popo", "알겠어!! 노란색으로 크게 쓸 거야!!"),
    )),
    Topic("sugar", "신메뉴 설탕 양을 줄일지 말지", "riko", (
        ("riko", "…신메뉴, 설탕을 줄이는 게 낫지 않아? 시로 언니 생각은 어때."),
        ("shiro", "저도 조금 줄이는 쪽이 좋다고 봐요. 손님들이 끝까지 드시니까요."),
        ("riko", "…그럼 시럽은 반으로 줄이고, 대신 딸기를 더 얹을게."),
        ("shiro", "좋은 생각이에요. 시식은 제가 해 볼게요."),
    )),
    Topic("music", "카페 배경음악을 바꾸고 싶다", "popo", (
        ("popo", "루나 언니!! 카페 음악 바꿔도 돼? 이거 너무 조용해!!"),
        ("luna", "…조용한 게 좋은데. …어떤 걸로 바꿀 건데?"),
        ("popo", "이거!! 신나는 거!! 들으면 발이 움직여!!"),
        ("luna", "…한 곡만. 그다음엔 다시 느린 걸로."),
    )),
    Topic("cat", "창가에 고양이가 또 와서 앉아 있다", "luna", (
        ("luna", "창가에 고양이가 또 앉았어. 리코, 봤어?"),
        ("riko", "…봤어. 어제도 왔더라."),
        ("luna", "…뭐 좀 줘볼까. 우유는 안 되겠지?"),
        ("riko", "…물은 괜찮아. 내가 작은 그릇 갖다 줄게."),
    )),
    Topic("guest", "오늘 손님 표정이 유난히 좋아 보였다", "shiro", (
        ("shiro", "오늘 손님 표정이 참 좋아 보이셨어요. 리코 씨도 그렇게 느꼈죠?"),
        ("riko", "…딱히. …근데 웃으면서 나갔어."),
        ("shiro", "그거면 충분해요. 우리 라떼가 통한 거겠죠."),
        ("riko", "…흥. 다음엔 하트를 더 예쁘게 그려."),
    )),
    Topic("apron", "앞치마 끈이 자수 나서 바늘이 필요하다", "riko", (
        ("riko", "…앞치마 끈이 자수 났어. 시로 언니, 바늘 있어?"),
        ("shiro", "있어요. 잠깐만, 실 색은 분홍으로 할까요?"),
        ("riko", "…아무거나. …아니, 분홍이 낫겠다."),
        ("shiro", "네, 제가 꿰매 드릴게요. 벗어서 이리 주세요."),
    )),
    Topic("oven", "오븐에서 이상한 소리가 나고 케이크가 안 부풀었다", "popo", (
        ("popo", "루나 언니!! 오븐 소리가 이상해!! 이거 원래 이런 소리야?"),
        ("luna", "…아니. …잠깐, 온도가 너무 높아."),
        ("popo", "그럼 케이크는?! 내가 30분이나 기다렸는데!!"),
        ("luna", "…괜찮아. 불만 줄이면 다시 부풀어. …내가 옆에 있을게."),
    )),
    Topic("rain", "비가 와서 손님이 적다", "luna", (
        ("luna", "비 소리 들려. 시로, 우산은 챙겼어?"),
        ("shiro", "네, 로비에 두 개 놓아 뒀어요. 손님들도 쓰실 수 있게요."),
        ("luna", "…역시 꼼꼼하네. 나는 하나도 안 챙겼는데."),
        ("shiro", "그럼 제 걸 쓰세요. 저는 마감이 늦으니까요."),
    )),
    Topic("tip", "손님이 팁을 두고 갔다", "riko", (
        ("riko", "…손님이 팁을 두고 갔어. 시로 언니, 이거 어떻게 하는 게 맞아?"),
        ("shiro", "저희는 팁을 받지 않기로 했으니, 다음 방문 때 쿠폰으로 돌려 드려요."),
        ("riko", "…그게 낫겠다. …쪽지도 같이 넣을까?"),
        ("shiro", "네, 손글씨로 한 장 넣어 주세요."),
    )),
    Topic("closing", "오늘 마감을 누가 할지", "shiro", (
        ("shiro", "마감 청소가 남았어요. 리코 씨, 저랑 반씩 나눌래요?"),
        ("riko", "…나는 홀 할게. 언니는 주방."),
        ("shiro", "좋아요. 그럼 30분 뒤에 차 한잔하고 마무리해요."),
        ("riko", "…딱히 기다린 건 아니야. …빨리 해."),
    )),
)

TOPIC_BY_KEY = {t.key: t for t in TOPICS}


@dataclass(frozen=True)
class Turn:
    speaker: str      # 메이드 이름
    text: str


# ────────────────────────────────────────────────────────────
# 세션 설계 (순수 함수 — 테스트 대상)
# ────────────────────────────────────────────────────────────
def topic_for(rng: random.Random, recent: Iterable[str] = ()) -> Topic:
    """최근에 쓴 주제는 살짝 피해서 고른다."""
    recent = set(recent or ())
    fresh = [t for t in TOPICS if t.key not in recent]
    return rng.choice(fresh or list(TOPICS))


def available(maids: Sequence[Persona] = ALL) -> list[str]:
    return [p.key for p in maids]


def script_lines(topic: Topic, maids: Sequence[Persona] = ALL,
                 count: int | None = None) -> list[tuple[str, str]]:
    """대본에서 (말할 메이드 key, 대사) 목록. 접속하지 않은 메이드의 마디는 건너뛴다."""
    keys = set(available(maids))
    lines = [(k, text) for k, text in topic.script if k in keys]
    if not lines:
        lines = list(topic.script)
    n = MAX_TURNS if count is None else max(1, min(int(count), MAX_TURNS))
    return lines[:n]


def cast_for(topic: Topic, rng: random.Random, maids: Sequence[Persona] = ALL,
             size: int | None = None) -> list[str]:
    """대본에 나오는 메이드를 말하는 순서대로 (중복 제거)."""
    cast: list[str] = []
    for key, _text in topic.script:
        if key not in cast and (not maids or key in available(maids)):
            cast.append(key)
    if not cast:
        cast = [p.key for p in maids][:1]
    if size:
        cast = cast[: max(1, min(int(size), 4))]
    return cast


def addressed_key(text: str, candidates: Iterable[str] = ()) -> str | None:
    """대사 안에서 불린 메이드 key (별칭 포함, 가장 앞에 나온 이름)."""
    low = (text or "").lower()
    best: tuple[int, str] | None = None
    for key in candidates:
        persona = BY_KEY.get(key)
        if persona is None:
            continue
        for alias in persona.aliases:
            pos = low.find(alias.lower())
            if pos >= 0 and (best is None or pos < best[0]):
                best = (pos, key)
    return best[1] if best else None


def reorder_for_answer(remaining: list[tuple[str, str]], text: str) -> list[tuple[str, str]]:
    """방금 대사가 어떤 메이드를 불렀으면 그 메이드가 다음에 말하도록 순서를 바꾼다."""
    keys = [k for k, _ in remaining]
    called = addressed_key(text, keys[1:] if len(keys) > 1 else keys)
    if called is None or not remaining:
        return remaining
    if remaining[0][0] == called:
        return remaining
    idx = next((i for i, (k, _t) in enumerate(remaining) if k == called), None)
    if idx is None:
        return remaining
    first = remaining.pop(idx)
    return [first] + remaining


# 반말 캐릭터에 존댓말이 섞이면 대본으로 돌린다
FORMAL_MARKERS: tuple[str, ...] = ("께서", "하셨", "습니다", "입니다", "세요", "시죠")


def style_problem(persona: Persona, text: str) -> str | None:
    """캐릭터 말투에서 벗어난 AI 대사를 걸러내는 검사 (문제가 있으면 이유 문자열)."""
    t = (text or "").strip()
    if not t:
        return "빈 대사"
    if len(t) > 95:
        return "너무 긴 대사"
    if persona.speech == "반말" and any(mark in t for mark in FORMAL_MARKERS):
        return "반말 캐릭터에 존댓말"
    if re.search(r"[A-Za-z]{3,}", t):
        return "영문 단어 섞임"
    limit = 2 if persona.key == "popo" else 1      # 포포는 원래 느낌표를 두 번 쓴다
    if t.count("!!") > limit:
        return "느낌표 반복"
    if persona.key == "popo" and t.count("히히") > 1:
        return "감탄사 반복"
    return None


def chatter_messages(persona: Persona, topic: Topic,
                     transcript: Sequence[Turn] = (),
                     history: Sequence[Turn] = (),
                     hint: str = "") -> list[dict[str, str]]:
    """메이드끼리 수다용 chat/completions 메시지.

    `hint` 는 이번 마디에서 전할 내용(대본)입니다. AI는 말투만 자기 것으로 바꾸고
    **내용은 이번 주제 안에 머물게** 합니다. 방 기록(`history`)은 참고용일 뿐,
    첫 마디에서는 그 대화에 답하지 않고 새 주제를 꺼내도록 지시합니다.
    """
    rules = (
        "\n\n[수다방 규칙]\n"
        "- 지금은 손님 없이 메이드끼리 쉬는 시간에 수다를 떠는 중입니다.\n"
        f"- 지금 주제: {topic.title}\n"
        f"- 너의 말투(반드시 지킬 것): {SPEECH_GUIDE.get(persona.key, persona.speech)}\n"
        f"- 말투 예시: \"{STYLE_EXAMPLE.get(persona.key, '')}\"\n"
        "- 앞사람의 말에 **직접** 반응하세요. 질문이면 그 질문에 답하고, "
        "누군가 자기 이름을 불렀으면 그 이름에 맞장구치세요.\n"
        "- 직전 대화에 나온 단어의 뜻을 바꾸거나 새로운 사건을 만들지 마세요. "
        "(예: '안내문'을 '바닥 미끄럼'으로 바꾸거나, '케이크'를 '라떼'로 바꾸지 않는다)\n"
        "- 이번 주제 밖 이야기는 꺼내지 마세요. 방금 나온 단어를 그대로 이어받으세요.\n"
        "- 1문장, 70자 이내. 이름표·따옴표·설명 없이 대사만 씁니다.\n"
        "- AI·모델·프롬프트 같은 말은 절대 하지 않고, 카페 밖 설정도 언급하지 않습니다.\n"
        f"- 다른 메이드: {', '.join(p.name for p in ALL if p.key != persona.key)}."
    )
    if history:
        recent = "\n".join(f"{t.speaker}: {t.text}" for t in list(history)[-4:])
        rules += ("\n- 아래는 이 방에서 **이미 끝난** 대화입니다. 배경으로만 참고하고, "
                  "그 대화에 답하거나 이어가지 마세요.\n" + recent)
    msgs: list[dict[str, str]] = [
        {"role": "system", "content": persona.ai_system.strip() + rules}
    ]
    for turn in list(transcript)[-MAX_TURNS:]:
        if turn.speaker == persona.name:
            msgs.append({"role": "assistant", "content": turn.text})
        else:
            msgs.append({"role": "user", "content": f"[{turn.speaker}] {turn.text}"})

    if transcript:
        previous = transcript[-1]
        ask = (f"방금 [{previous.speaker}]가 \"{sanitize(previous.text, 120)}\"라고 했습니다. "
               f"그 말에 직접 답하거나 맞장구치면서, {persona.name}(으)로서 다음 한마디만 하세요.")
    else:
        ask = (f"지금부터 새 주제를 꺼낼게요. 이전 대화에 답하지 말고, {persona.name}(으)로서 "
               f"첫마디를 하세요. 주제: {topic.title}")
    if hint:
        ask += (f" 이번 마디에서 전할 내용: '{hint}'. 이 내용을 네 말투로 한 문장으로 바꿔 말하세요.")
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
        self._recent_topics: list[str] = []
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

    # ── 방의 최근 대화 읽기 ─────────────────────────────────
    async def channel_history(self, channel, limit: int = 8) -> list[Turn]:
        """이 방에서 이미 오간 메이드 대화 (AI 프롬프트·이어가기용)."""
        out: list[Turn] = []
        history = getattr(channel, "history", None)
        if history is None:
            return out
        try:
            async for msg in history(limit=limit):
                text = (getattr(msg, "content", "") or "").strip()
                author = getattr(msg, "author", None)
                if not text or author is None or not getattr(author, "bot", False):
                    continue
                key = self.cafe.key_by_user_id(getattr(author, "id", None))
                name = (self.cafe.persona(key).name if key else
                        (getattr(author, "display_name", None) or getattr(author, "name", "")))
                out.append(Turn(speaker=name, text=text))
        except Exception:                      # noqa: BLE001
            log.debug("수다방 기록 읽기 실패", exc_info=True)
        return list(reversed(out))

    # ── 한 세션 ─────────────────────────────────────────────
    def online_maids(self) -> list[Persona]:
        runtimes = getattr(self.cafe, "runtimes", {}) or {}
        if not runtimes:
            return list(self.maids)
        picked = [p for p in self.maids if p.key in runtimes]
        return picked or list(self.maids)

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

        maids = self.online_maids()
        topic = topic_for(self.rng, self._recent_topics)
        count = turns or self.rng.randint(*self.turns)
        plan = script_lines(topic, maids, count)
        log.info("수다방 세션 시작: 주제=%s · 출연=%s · %d마디",
                 topic.key, ", ".join(BY_KEY[k].name for k, _t in plan), len(plan))
        history = await self.channel_history(channel)

        transcript: list[Turn] = []
        used: set[str] = set()
        while plan:
            key, script_text = plan[0]
            persona = self.cafe.persona(key) or BY_KEY.get(key)
            if persona is None:
                plan.pop(0)
                continue
            text = await self.line_for(persona, topic, transcript, history, script_text, used)
            sent = await self.cafe.say_as(key, channel, content=text) if text else None
            if sent is None:
                log.warning("수다방: %s 발화 실패 (%s)", persona.name, topic.key)
                break
            transcript.append(Turn(speaker=persona.name, text=text))
            plan.pop(0)
            if plan:
                plan = reorder_for_answer(plan, text)
                await self.pause(self.gap())

        self._recent_topics = (self._recent_topics + [topic.key])[-5:]
        self.last_session = (topic.key, transcript)
        log.info("수다방 대화 %d마디 (%s): %s", len(transcript), topic.key,
                 " / ".join(f"{t.speaker}: {t.text[:24]}" for t in transcript))
        return transcript

    async def line_for(self, persona: Persona, topic: Topic,
                       transcript: Sequence[Turn], history: Sequence[Turn] = (),
                       script_text: str = "", used: set[str] | None = None) -> str:
        ai = getattr(getattr(self.cafe, "engine", None), "ai", None)
        ai = getattr(self.cafe, "chatter_ai", None) or ai
        if ai is not None:
            for attempt in (1, 2):
                try:
                    raw = await ai.complete(
                        chatter_messages(persona, topic, transcript, history, hint=script_text),
                        temperature=0.7, max_tokens=200)
                    out = clean_reply(raw, persona, limit=160)
                    if len(out) < 2 or out in {t.text for t in transcript}:
                        log.info("수다방 AI 응답 부적합(%s, 시도 %d): %r",
                                 persona.name, attempt, out[:40])
                    else:
                        problem = style_problem(persona, out)
                        if problem is None:
                            return out
                        log.info("수다방 AI 말투 검사 탈락(%s): %s — %r",
                                 persona.name, problem, out[:40])
                except Exception as exc:       # noqa: BLE001 — 실패 원인을 로그로 남긴다
                    log.warning("수다방 AI 발화 실패(%s, 시도 %d): %s",
                                persona.name, attempt, exc)
                if attempt == 1:
                    await self.pause(1.5)
        # 폴백: 주제 대본의 그 순서 대사 — 앞뒤 문맥이 어긋나지 않는다
        line = script_text
        if not line:
            topic_lines = [t for _k, t in topic.script]
            line = topic_lines[0] if topic_lines else "…"
        return line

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
        self._task.add_done_callback(self._on_task_done)

    def _on_task_done(self, task: asyncio.Task) -> None:
        """루프가 끝나면 이유를 남긴다 (멈춤 원인 추적용)."""
        if task.cancelled():
            log.warning("수다방 루프 취소됨")
            return
        exc = task.exception()
        if exc is not None:
            log.warning("수다방 루프 종료 — 원인: %r", exc)
        else:
            log.warning("수다방 루프 종료 (정상 반환)")

    def alive(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _run(self) -> None:
        try:
            await self.pause(self.startup_delay)
            while not self._stopping:
                try:
                    await asyncio.wait_for(self.post_session(), timeout=300)
                except asyncio.TimeoutError:
                    log.warning("수다방 세션 300초 초과 — 다음 주기로 넘깁니다")
                except asyncio.CancelledError:
                    log.info("수다방 루프 취소됨")
                    raise
                except Exception:                  # noqa: BLE001
                    log.exception("수다방 대화 중 오류")
                delay = self.next_delay()
                log.info("다음 수다까지 %.0f초", delay)
                await self.pause(delay)
        except asyncio.CancelledError:
            pass
        finally:
            log.info("수다방 루프 종료 (stopping=%s)", self._stopping)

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
