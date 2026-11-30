"""대사 엔진 — NVIDIA NIM(무료) AI 가 있으면 AI, 없으면 로컬 대사 뱅크.

로컬 엔진은 4명의 말투를 각각 유지하면서도 같은 대사가 반복되지 않도록
'최근 사용 대사'를 기억하고, 대사 + 마무리 문장을 조합합니다.
"""
from __future__ import annotations

import random
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from . import menu
from .personas import Persona

INTENTS = ("order", "affection", "sad", "thanks", "warm", "compliment", "goodbye",
           "greet", "joke", "question", "idle")

_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("order", ("주문", "주세요", "갖다", "먹을래", "시킬", "한 잔", "한잔", "메뉴", "추천",
               "리필", "포장", "결제", "계산", "달라", "줘")),
    ("affection", ("좋아해", "사랑", "결혼", "반했", "최애", "심장", "설렘", "보고싶", "보고 싶")),
    ("sad", ("힘들", "우울", "슬퍼", "피곤", "짜증", "스트레스", "시험", "숙제", "울고", "외로",
             "지쳐", "잠이 안", "불안", "화나", "속상")),
    ("thanks", ("고마워", "고맙", "감사", "땡큐", "thanks")),
    ("warm", ("좋다", "좋네", "좋아", "낫네", "나아졌", "행복", "기뻐", "신나", "즐거", "다행")),
    ("compliment", ("예뻐", "예쁘", "귀여", "잘하", "최고", "멋지", "대단", "훌륭", "사랑스",
                    "딱이야", "완벽")),
    ("goodbye", ("잘가", "바이", "안녕히", "갈게", "이만", "굿밤", "잘자", "잘 자", "들어갈",
                 "퇴근", "낼 봐", "내일 봐")),
    ("greet", ("안녕", "하이", "ㅎㅇ", "왔어", "출근", "어서", "반가", "다녀왔", "갔다왔")),
    ("joke", ("ㅋㅋ", "ㅎㅎ", "놀", "장난", "바보", "웃기", "개그", "드립")),
)

_QWORDS = ("뭐야", "뭐지", "왜", "어떻게", "누구", "언제", "어디", "몇", "무슨", "맞아", "있어", "줄래")


def classify(text: str) -> str:
    """문장 → 의도. 메뉴가 명확히 잡히면 order."""
    t = (text or "").strip().lower()
    if not t:
        return "idle"
    if menu.detect(t):
        return "order"
    flat = "".join(t.split())
    for intent, words in _RULES:
        if any((w in t) or (w.replace(" ", "") in flat) for w in words):
            return intent
    if "?" in t or "？" in t or any(w in t for w in _QWORDS):
        return "question"
    return "idle"


def sanitize(text: str, limit: int = 320) -> str:
    """사용자/AI 텍스트 정리 — 멘션·초대링크·과한 공백 제거."""
    t = text or ""
    t = re.sub(r"@(everyone|here)", "", t)
    t = re.sub(r"<@[!&]?\d+>", "", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        for mark in (". ", "! ", "? ", "…"):
            idx = cut.rfind(mark)
            if idx > limit * 0.5:
                return cut[: idx + len(mark)].strip()
        return cut.rstrip() + "…"
    return t


def clean_reply(text: str, persona: Persona, limit: int = 300) -> str:
    """AI 응답 후처리 — 이름 접두어, 따옴표, 메타 발언, 길이."""
    t = (text or "").strip()
    t = re.sub(rf"^\s*(\*\*)?{re.escape(persona.name)}(\*\*)?\s*[:：]\s*", "", t)
    t = re.sub(r"^\s*\[?[^\]]{0,12}\]\s*[:：]\s*", "", t, count=1) if t.startswith("[") else t
    t = t.strip().strip('"“”\'').strip()
    t = sanitize(t, limit)
    # AI 티가 나는 메타 발언 차단
    t = re.sub(r"(?i)\b(as an ai|i am an ai|language model|프롬프트|모델로서)\b[^.。!?]*[.。!?]?", "", t).strip()
    return t or "…"


# ────────────────────────────────────────────────────────────
# 로컬 대사 엔진
# ────────────────────────────────────────────────────────────
class FallbackEngine:
    """API 키 없이도 캐릭터가 살아 있게 만드는 대사 조합기."""

    def __init__(self, rng: random.Random | None = None, memory: int = 3):
        self.rng = rng or random.Random()
        self.memory = memory
        self._recent: dict[tuple[str, str], deque[str]] = defaultdict(
            lambda: deque(maxlen=memory)
        )

    def _pick(self, persona: Persona, intent: str) -> str:
        pool = list(persona.banks.get(intent) or persona.banks.get("idle") or ("…",))
        mem = self._recent[(persona.key, intent)]
        fresh = [line for line in pool if line not in mem]
        if not fresh:                      # 다 썼으면 기억을 비우고 다시
            mem.clear()
            fresh = pool
        line = self.rng.choice(fresh)
        mem.append(line)
        return line

    def compose(self, persona: Persona, intent: str, item: str | None = None) -> str:
        item = item or (menu.get(persona.signature_item).name
                        if menu.get(persona.signature_item) else "시그니처 메뉴")
        line = self._pick(persona, intent)
        if "{item}" in line:
            line = line.replace("{item}", item)
        # 가끔 마무리 한마디를 붙여 자연스럽게
        if persona.tails and intent in ("greet", "idle"):
            if self.rng.random() < 0.55:
                tail = self.rng.choice(persona.tails)
                if not line.endswith(tail):
                    line = f"{line} {tail}"
        if self.rng.random() < 0.18 and intent in ("greet", "order", "affection"):
            line = f"{line} {persona.emoji}"
        return line

    def fill_from_chat(self, persona: Persona, text: str) -> str:
        """문장 속에서 메뉴를 찾아 이름을 치환하는 용도."""
        found = menu.detect(text)
        return found.name if found else ""


# ────────────────────────────────────────────────────────────
# AI 프롬프트
# ────────────────────────────────────────────────────────────
def time_phrase(hour: int) -> str:
    if hour < 5:
        return "새벽"
    if hour < 11:
        return "아침"
    if hour < 15:
        return "점심"
    if hour < 19:
        return "오후"
    if hour < 23:
        return "저녁"
    return "밤"


def build_state_line(level_name: str, points: int, stamps: int, orders: int,
                     hour: int, favorite: bool = False) -> str:
    bits = [f"지금 시각은 {time_phrase(hour)}", f"이 손님과의 관계는 '{level_name}'({points}p)"]
    if orders:
        bits.append(f"지금까지 {orders}번 주문함")
    if stamps:
        bits.append(f"도장 {stamps}/10")
    if favorite:
        bits.append("이 손님의 최애 메이드다")
    return " · ".join(bits)


def build_messages(persona: Persona, user_text: str, *,
                   state: str = "", history: Sequence[tuple[str, str]] = (),
                   extra: str = "") -> list[dict[str, str]]:
    """OpenAI 호환 chat/completions 메시지 배열."""
    system = persona.ai_system.strip()
    rules = (
        f"\n\n[카페 규칙]\n"
        f"- 너는 '{persona.name}', {persona.title}. 시그니처 메뉴는 "
        f"{menu.get(persona.signature_item).name if menu.get(persona.signature_item) else '시그니처'}.\n"
        f"- 다른 메이드: 시로(치프·다정·존댓말), 리코(츤데레·새침), 포포(막내·덜렁이), 루나(밤·나른함).\n"
        f"- 손님을 부르는 호칭: {persona.honorific}.\n"
        f"- 메뉴판: {', '.join(m.name for m in menu.MENU)}.\n"
        f"- 모르는 것은 아는 척하지 말고, 카페 안에서 답할 수 있는 선에서 말한다.\n"
        f"- AI/모델/프롬프트/시스템 같은 말은 절대 하지 않는다. 이모지·이모티콘은 절제.\n"
        f"- 출력은 대사만. 이름표나 따옴표로 감싸지 않는다."
    )
    if state:
        rules += f"\n- 현재 상황: {state}."
    if extra:
        rules += f"\n- {extra}"
    msgs: list[dict[str, str]] = [{"role": "system", "content": system + rules}]
    for speaker, text in list(history)[-10:]:
        if speaker == persona.name:
            msgs.append({"role": "assistant", "content": text})
        else:
            msgs.append({"role": "user", "content": f"[{speaker}] {text}"})
    msgs.append({"role": "user", "content": sanitize(user_text, 400)})
    return msgs


# ────────────────────────────────────────────────────────────
# 통합 엔진
# ────────────────────────────────────────────────────────────
@dataclass
class ChatContext:
    uid: int | None = None
    user_name: str = ""
    level_name: str = "견습 손님"
    points: int = 0
    stamps: int = 0
    orders: int = 0
    favorite: bool = False
    hour: int = 21
    history: Sequence[tuple[str, str]] = field(default_factory=tuple)


class ReplyEngine:
    def __init__(self, ai=None, fallback: FallbackEngine | None = None):
        self.ai = ai                      # NvidiaChat | None
        self.fallback = fallback or FallbackEngine()

    @property
    def ai_ready(self) -> bool:
        return self.ai is not None

    async def reply(self, persona: Persona, text: str, ctx: ChatContext | None = None) -> str:
        ctx = ctx or ChatContext()
        intent = classify(text)
        if self.ai is not None:
            try:
                state = build_state_line(ctx.level_name, ctx.points, ctx.stamps,
                                         ctx.orders, ctx.hour, ctx.favorite)
                msgs = build_messages(persona, text, state=state, history=ctx.history)
                raw = await self.ai.complete(msgs)
                out = clean_reply(raw, persona)
                if len(out) >= 2:
                    return out
            except Exception:              # 네트워크/한도/형식 오류 → 로컬 대사로
                pass
        found = menu.detect(text)
        return self.fallback.compose(persona, intent, found.name if found else None)

    def reply_sync(self, persona: Persona, text: str, item: str | None = None) -> str:
        """AI 없이 즉시 (테스트·웰컴 문구 등)."""
        return self.fallback.compose(persona, classify(text), item)


def chime_line(persona: Persona, previous: str, rng: random.Random | None = None) -> str:
    """다른 메이드가 옆에서 한마디 거드는 대사 (티키타카)."""
    rng = rng or random.Random()
    bank = list(persona.banks.get("chime") or ("…",))
    return rng.choice(bank)
