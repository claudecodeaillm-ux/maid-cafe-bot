"""설정 로딩 — .env 파일과 환경변수를 읽습니다.

토큰은 절대 코드에 넣지 않습니다. .env / 환경변수에서만 읽습니다.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

ROOT = Path(__file__).resolve().parent.parent
AVATAR_DIR = ROOT / "avatars"

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$")


def load_env_file(path: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """아주 작은 .env 파서 (외부 패키지 없이 동작).

    - `#` 으로 시작하는 줄과 빈 줄은 무시
    - KEY=VALUE, 앞뒤 공백 제거, 감싼 따옴표 제거
    - 이미 있는 환경변수를 덮어쓰지는 않음
    """
    path = Path(path) if path else ROOT / ".env"
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LINE.match(raw)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        values[key] = val
    return values


def merged_env(env_file: str | os.PathLike[str] | None = None,
               environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """.env 를 먼저 읽고, 실제 환경변수가 있으면 그것이 이깁니다."""
    environ = dict(os.environ if environ is None else environ)
    base = load_env_file(env_file)
    base.update({k: v for k, v in environ.items() if v is not None})
    return base


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on", "켜", "온"}


def _as_float(value: str | None, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _as_int(value: str | None) -> int | None:
    try:
        return int(str(value).strip()) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


@dataclass
class Settings:
    tokens: list[str]
    nvidia_api_key: str = ""
    nvidia_model: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    chatter_model: str = "z-ai/glm-5.3-flash"
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    db_path: Path = field(default_factory=lambda: ROOT / "data" / "maidcafe.sqlite3")
    hall_channel: str = "카페-홀"
    lobby_channel: str = "입구-로비"
    order_channel: str = "주문-카운터"
    chatter_channel: str = "메이드-수다방"
    guestbook_channel: str = "메이드-방명록"
    profile_channel: str = "메이드-소개"
    auto_setup: bool = False
    avatar_sync: bool = True
    head_guild_id: int | None = None
    chat_cooldown: float = 2.5
    chime_chance: float = 0.22
    ai_enabled: bool = True
    chatter_enabled: bool = True
    chatter_interval: float = 420.0        # 수다방 대화 주기(초) — 기본 7분

    # ── 편의 ────────────────────────────────────────────────
    @property
    def has_ai(self) -> bool:
        return bool(self.ai_enabled and self.nvidia_api_key)

    def chat_tokens(self) -> list[tuple[int, str]]:
        """(메이드 번호, 토큰) — 비어 있지 않은 토큰만."""
        out: list[tuple[int, str]] = []
        for idx, tok in enumerate(self.tokens):
            tok = (tok or "").strip()
            if tok:
                out.append((idx, tok))
        return out

    def warnings(self) -> list[str]:
        w: list[str] = []
        seen: dict[str, int] = {}
        for idx, tok in enumerate(self.tokens):
            tok = (tok or "").strip()
            if not tok:
                continue
            if tok in seen:
                w.append(f"DISCORD_BOT_TOKEN_{seen[tok] + 1} 와 DISCORD_BOT_TOKEN_{idx + 1} 가 "
                         "같은 토큰입니다. 메이드마다 다른 봇 토큰이어야 합니다.")
            else:
                seen[tok] = idx
        if not self.chat_tokens():
            w.append("토큰이 하나도 없습니다. .env 에 DISCORD_BOT_TOKEN_1 ~ 4 를 채워 주세요.")
        return w

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None,
                 env_file: str | os.PathLike[str] | None = None) -> "Settings":
        env = merged_env(env_file, env) if env is not None or env_file else merged_env()
        tokens = [env.get(f"DISCORD_BOT_TOKEN_{i}", "") for i in range(1, 5)]
        db = env.get("MAIDCAFE_DB", "").strip()
        return cls(
            tokens=tokens,
            nvidia_api_key=env.get("NVIDIA_API_KEY", "").strip(),
            nvidia_model=(env.get("NVIDIA_MODEL") or "nvidia/nemotron-3.5-lightning-30b-a3b").strip(),
            chatter_model=(env.get("CHATTER_MODEL") or "z-ai/glm-5.3-flash").strip(),
            nvidia_base_url=(env.get("NVIDIA_BASE_URL")
                             or "https://integrate.api.nvidia.com/v1").strip().rstrip("/"),
            db_path=Path(db) if db else ROOT / "data" / "maidcafe.sqlite3",
            hall_channel=(env.get("HALL_CHANNEL") or "카페-홀").strip(),
            lobby_channel=(env.get("LOBBY_CHANNEL") or "입구-로비").strip(),
            order_channel=(env.get("ORDER_CHANNEL") or "주문-카운터").strip(),
            chatter_channel=(env.get("CHATTER_CHANNEL") or "메이드-수다방").strip(),
            guestbook_channel=(env.get("GUESTBOOK_CHANNEL") or "메이드-방명록").strip(),
            profile_channel=(env.get("PROFILE_CHANNEL") or "메이드-소개").strip(),
            auto_setup=_as_bool(env.get("AUTO_SETUP"), False),
            avatar_sync=_as_bool(env.get("AVATAR_SYNC"), True),
            head_guild_id=_as_int(env.get("HEAD_GUILD_ID")),
            chat_cooldown=_as_float(env.get("CHAT_COOLDOWN"), 2.5),
            chime_chance=min(0.6, max(0.0, _as_float(env.get("CHIME_CHANCE"), 0.22))),
            ai_enabled=_as_bool(env.get("AI_ENABLED"), True),
            chatter_enabled=_as_bool(env.get("CHATTER_ENABLED"), True),
            chatter_interval=max(60.0, _as_float(env.get("CHATTER_INTERVAL_MIN"), 7.0) * 60.0),
        )


def system_prompt_note() -> str:
    return ("토큰은 .env 파일에만 두세요. 코드/깃허브에 올리면 즉시 재발급이 필요합니다.")
