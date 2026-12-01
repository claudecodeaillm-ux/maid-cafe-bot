"""NVIDIA NIM (무료) — OpenAI 호환 chat/completions 클라이언트.

API 키가 없으면 이 모듈은 쓰이지 않고 로컬 대사 엔진으로 동작합니다.

NIM 카탈로그는 수시로 바뀝니다(모델 단종 = HTTP 410). 그래서 모델 하나를
고정하지 않고 **후보 목록**을 순서대로 시도합니다. 설정한 모델이 단종되면
자동으로 다음 모델로 넘어가고, 성공한 모델은 그 프로세스 동안 계속 씁니다.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Sequence

log = logging.getLogger("maidcafe.ai")

# 2026-12-01 기준 hostded 카탈로그(GET /v1/models)에서 확인한 챗 모델들
DEFAULT_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
FALLBACK_MODELS: tuple[str, ...] = (
    "nvidia/nemotron-3.5-lightning-30b-a3b",   # 30B A3B — 실서버에서 응답 확인됨 (가장 빠름)
    "nvidia/nemotron-3.5-bolt-e4b",
    "z-ai/glm-5.3-flash",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
    "minimaxai/minimax-m3.1-flash",
    "mistralai/mistral-large-4-1t-a52b",
    "moonshotai/kimi-k3.1-pro",
    "nvidia/nemotron-3-ultra-550b-a55b",
    "google/gemma-3-4b-it",
)
# 수다방은 대화 품질 위주 — 큰 모델을 먼저 시도하고, 느리면 빠른 모델로 내려온다
CHATTER_MODELS: tuple[str, ...] = (
    "z-ai/glm-5.3-flash",
    "mistralai/mistral-large-4-1t-a52b",
    "moonshotai/kimi-k3.1-pro",
    "nvidia/nemotron-3-ultra-550b-a55b",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
)
DEFAULT_BASE = "https://integrate.api.nvidia.com/v1"

# 추론(reasoning) 모델은 "생각"에 토큰을 써서 대사(content)가 비어 나온다.
# 이 모델들은 엔드포인트에서 생각을 끌 수 있는 옵션을 함께 보낸다.
THINKING_MODELS: tuple[str, ...] = (
    "nvidia/nemotron",
    "z-ai/glm",
    "moonshotai/kimi",
    "minimaxai/minimax",
    "stepfun-ai/step",
)


class NvidiaError(RuntimeError):
    pass


def model_unavailable(exc: BaseException) -> bool:
    """모델 자체가 사라진 오류(단종 410·없는 모델 404·잘못된 모델명 400)."""
    text = str(exc).lower()
    return any(token in text for token in (
        "http 410", "http 404", "end of life", "no longer available",
        "model not found", "invalid model", "unknown model",
    ))


def empty_output(exc: BaseException) -> bool:
    """모델이 대사 없이 빈 응답만 준 경우 (추론 모델이 생각만 하다 끝난 경우 등)."""
    return "빈 응답" in str(exc)


def payload_extras(model: str) -> dict[str, Any]:
    """모델별 추가 필드 — 추론 모델은 생각 끄기."""
    if model.startswith(THINKING_MODELS):
        return {"chat_template_kwargs": {"enable_thinking": False}}
    return {}


@dataclass
class NvidiaChat:
    api_key: str
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE
    timeout: float = 15.0
    max_tokens: int = 180
    temperature: float = 0.9
    max_concurrency: int = 3
    fallback_models: tuple[str, ...] = FALLBACK_MODELS

    def __post_init__(self) -> None:
        self.base_url = (self.base_url or DEFAULT_BASE).rstrip("/")
        self._session = None
        self._sem = asyncio.Semaphore(max(1, self.max_concurrency))
        self._bad_models: set[str] = set()
        self._timeouts: dict[str, int] = {}

    # ── 설정 ────────────────────────────────────────────────
    def candidates(self) -> list[str]:
        out = [self.model]
        for model in self.fallback_models:
            if model and model not in out:
                out.append(model)
        usable = [m for m in out if m not in self._bad_models]
        return usable or out

    # ── 요청 본문 (테스트용으로 분리) ─────────────────────────
    def build_payload(self, messages: Sequence[dict[str, str]], *,
                      temperature: float | None = None,
                      max_tokens: int | None = None,
                      model: str | None = None) -> dict[str, Any]:
        chosen = model or self.model
        payload: dict[str, Any] = {
            "model": chosen,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "temperature": self.temperature if temperature is None else temperature,
            "top_p": 0.95,
            "max_tokens": self.max_tokens if max_tokens is None else max_tokens,
            "stream": False,
        }
        payload.update(payload_extras(chosen))
        return payload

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

    async def _request(self, model: str, messages: Sequence[dict[str, str]], *,
                       temperature: float | None = None,
                       max_tokens: int | None = None) -> str:
        payload = self.build_payload(messages, temperature=temperature,
                                     max_tokens=max_tokens, model=model)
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

    async def complete(self, messages: Sequence[dict[str, str]], *,
                       temperature: float | None = None,
                       max_tokens: int | None = None) -> str:
        last_error: NvidiaError | None = None
        for model in self.candidates():
            try:
                text = await self._request(model, messages, temperature=temperature,
                                           max_tokens=max_tokens)
            except NvidiaError as exc:
                reason = str(exc)
                if model_unavailable(exc) or empty_output(exc):
                    last_error = exc
                    self._bad_models.add(model)
                    log.warning("NIM 모델 건너뜀(%s) → 다음 모델: %s", model, reason[:120])
                    continue
                if reason == "timeout":
                    last_error = exc
                    self._timeouts[model] = self._timeouts.get(model, 0) + 1
                    if self._timeouts[model] >= 2:
                        self._bad_models.add(model)
                    log.warning("NIM 모델 응답 지연(%s) → 다음 모델로 넘어갑니다", model)
                    continue
                raise
            if model != self.model:
                log.info("NIM 모델을 %s 로 교체했습니다.", model)
                self.model = model
            return text
        raise last_error or NvidiaError("사용 가능한 NIM 모델이 없습니다.")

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
