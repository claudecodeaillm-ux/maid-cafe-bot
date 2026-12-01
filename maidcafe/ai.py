"""NVIDIA NIM (무료) — OpenAI 호환 chat/completions 클라이언트.

API 키가 없으면 이 모듈은 쓰이지 않고 로컬 대사 엔진으로 동작합니다.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Sequence

DEFAULT_MODEL = "meta/llama-3.1-8b-instruct"
DEFAULT_BASE = "https://integrate.api.nvidia.com/v1"


class NvidiaError(RuntimeError):
    pass


@dataclass
class NvidiaChat:
    api_key: str
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE
    timeout: float = 12.0
    max_tokens: int = 180
    temperature: float = 0.9
    max_concurrency: int = 3

    def __post_init__(self) -> None:
        self.base_url = (self.base_url or DEFAULT_BASE).rstrip("/")
        self._session = None
        self._sem = asyncio.Semaphore(max(1, self.max_concurrency))

    # ── 요청 본문 (테스트용으로 분리) ─────────────────────────
    def build_payload(self, messages: Sequence[dict[str, str]],
                      *, temperature: float | None = None,
                      max_tokens: int | None = None) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "temperature": self.temperature if temperature is None else temperature,
            "top_p": 0.95,
            "max_tokens": self.max_tokens if max_tokens is None else max_tokens,
            "stream": False,
        }

    @property
    def url(self) -> str:
        return f"{self.base_url}/chat/completions"

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    # ── 실제 호출 ───────────────────────────────────────────
    async def _ensure_session(self):
        if self._session is None or self._session.closed:
            try:
                import aiohttp
            except ImportError as exc:      # pragma: no cover
                raise NvidiaError("aiohttp 가 필요합니다: pip install aiohttp") from exc
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout)
            )
        return self._session

    async def complete(self, messages: Sequence[dict[str, str]], *,
                       temperature: float | None = None,
                       max_tokens: int | None = None) -> str:
        payload = self.build_payload(messages, temperature=temperature, max_tokens=max_tokens)
        async with self._sem:
            session = await self._ensure_session()
            try:
                async with session.post(self.url, json=payload, headers=self.headers) as resp:
                    if resp.status == 429:
                        raise NvidiaError("rate_limited")
                    if resp.status >= 400:
                        body = await resp.text()
                        raise NvidiaError(f"HTTP {resp.status}: {body[:200]}")
                    data = await resp.json()
            except asyncio.TimeoutError as exc:
                raise NvidiaError("timeout") from exc
        return extract_content(data)

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None


def extract_content(data: Any) -> str:
    """OpenAI 호환 응답에서 텍스트만 뽑습니다."""
    try:
        choice = data["choices"][0]
        msg = choice.get("message") or {}
        text = msg.get("content")
        if not text and choice.get("text"):
            text = choice["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise NvidiaError(f"응답 형식이 예상과 다릅니다: {str(data)[:200]}") from exc
    if not isinstance(text, str) or not text.strip():
        raise NvidiaError("빈 응답")
    return text.strip()


def make_ai(api_key: str, model: str = DEFAULT_MODEL, base_url: str = DEFAULT_BASE,
            **kwargs) -> NvidiaChat | None:
    if not api_key:
        return None
    return NvidiaChat(api_key=api_key, model=model, base_url=base_url, **kwargs)
