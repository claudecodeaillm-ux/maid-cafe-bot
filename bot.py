#!/usr/bin/env python3
"""🎀 메이드 카페 — 메이드 4명(봇 4개)을 한 번에 실행합니다.

    python bot.py

.env 에 DISCORD_BOT_TOKEN_1 ~ 4 를 넣고 실행하면
시로·리코·포포·루나가 각자의 봇으로 동시에 접속합니다.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from maidcafe import __version__
from maidcafe.ai import CHATTER_MODELS, make_ai
from maidcafe.cafe import Cafe
from maidcafe.config import Settings
from maidcafe.coordinator import Coordinator
from maidcafe.engine import FallbackEngine, ReplyEngine
from maidcafe.personas import ALL, avatar_missing
from maidcafe.runtime import MaidRuntime
from maidcafe.store import Store

log = logging.getLogger("maidcafe")

BANNER = r"""
   🎀  M A I D   C A F E  🎀
   시로 · 리코 · 포포 · 루나
"""


def build_cafe(settings: Settings) -> Cafe:
    store = Store(settings.db_path)
    ai = make_ai(settings.nvidia_api_key, settings.nvidia_model, settings.nvidia_base_url) \
        if settings.has_ai else None
    engine = ReplyEngine(ai=ai, fallback=FallbackEngine())
    coordinator = Coordinator(
        store=store,
        chat_cooldown=settings.chat_cooldown,
        chime_chance=settings.chime_chance,
    )
    cafe = Cafe(settings=settings, store=store, engine=engine, coordinator=coordinator)
    if settings.has_ai:
        # 수다방은 더 큰 모델을 우선 쓰고(느리면 자동으로 빠른 모델로), 홀 응답은 빠른 모델 유지
        cafe.chatter_ai = make_ai(settings.nvidia_api_key, settings.chatter_model,
                                  settings.nvidia_base_url, timeout=25.0,
                                  fallback_models=CHATTER_MODELS)
    return cafe


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("discord").setLevel(logging.WARNING)
    logging.getLogger("discord.http").setLevel(logging.WARNING)


def self_check(settings: Settings) -> int:
    """토큰/아바타/파일 점검만 하고 종료."""
    ok = True
    print(BANNER)
    print(f"버전 {__version__}")
    for i, p in enumerate(ALL, start=1):
        tok = (settings.tokens[i - 1] or "").strip()
        avatar = "✅" if p.avatar_path.is_file() else "❌ 없음"
        print(f"  {i}. {p.emoji} {p.name:<3} ({p.title}) — 토큰 {'✅' if tok else '❌ 비어 있음'} · "
              f"아바타 {avatar}")
        ok = ok and bool(tok) and p.avatar_path.is_file()
    print(f"  AI: {'✅ NVIDIA NIM (' + settings.nvidia_model + ')' if settings.has_ai else '➖ 로컬 대사 엔진'}")
    print(f"  DB: {settings.db_path}")
    for w in settings.warnings():
        print(f"  ⚠️  {w}")
        ok = False
    return 0 if ok else 1


async def run_all(settings: Settings) -> int:
    print(BANNER)
    for w in settings.warnings():
        log.warning(w)

    pairs = settings.chat_tokens()
    if not pairs:
        log.error("토큰이 없습니다. .env.example 을 .env 로 복사한 뒤 "
                  "DISCORD_BOT_TOKEN_1 ~ 4 를 채워 주세요.")
        return 2

    missing = avatar_missing()
    if missing:
        log.warning("아바타 파일이 없는 메이드: %s (avatars/ 폴더 확인)", ", ".join(missing))

    cafe = build_cafe(settings)
    runtimes: list[MaidRuntime] = []
    for idx, token in pairs:
        persona = ALL[idx]
        runtime = MaidRuntime(cafe, persona, token, is_head=(not runtimes))
        cafe.runtimes[persona.key] = runtime
        runtimes.append(runtime)

    skipped = [p.name for i, p in enumerate(ALL) if not (settings.tokens[i] or "").strip()]
    if skipped:
        log.warning("토큰이 없어서 참여하지 않는 메이드: %s", ", ".join(skipped))
    log.info("메이드 %d명 시작: %s", len(runtimes),
             ", ".join(p.name for p in (rt.persona for rt in runtimes)))
    log.info("AI 대사: %s", "NVIDIA NIM" if settings.has_ai else "로컬 대사 엔진 (무료·키 불필요)")
    if settings.chatter_enabled:
        log.info("메이드 수다방: 켜짐 · 약 %d분마다 한 세션 (3~4마디)",
                 max(1, int(settings.chatter_interval // 60)))

    try:
        health_server = None
        port_raw = os.environ.get("PORT", "").strip()
        if port_raw.isdigit():
            async def _handle_health(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    await reader.read(1024)
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                    await writer.drain()
                except Exception:
                    pass
                finally:
                    writer.close()

            health_server = await asyncio.start_server(_handle_health, "0.0.0.0", int(port_raw))
            log.info("헬스체크 서버 대기 중 (PORT=%s)", port_raw)

        await asyncio.gather(*(rt.start() for rt in runtimes))
    except asyncio.CancelledError:
        pass
    finally:
        if health_server is not None:
            health_server.close()
            try:
                await health_server.wait_closed()
            except Exception:
                pass
        for rt in runtimes:
            try:
                await rt.client.close()
            except Exception:
                pass
        if getattr(cafe, "chatter", None) is not None:
            try:
                await cafe.chatter.stop()
            except Exception:
                pass
        for ai in (cafe.engine.ai, getattr(cafe, "chatter_ai", None)):
            if ai is not None:
                try:
                    await ai.close()
                except Exception:
                    pass
        cafe.store.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="메이드 카페 디스코드 봇 4명 실행")
    parser.add_argument("--check", action="store_true", help="설정·아바타 점검만 하고 종료")
    parser.add_argument("--verbose", "-v", action="store_true", help="자세한 로그")
    parser.add_argument("--env", default=None, help="불러올 .env 경로")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    settings = Settings.from_env(env_file=args.env)

    if args.check:
        return self_check(settings)

    try:
        return asyncio.run(run_all(settings))
    except KeyboardInterrupt:
        print("\n🎀 카페 문 닫습니다. 안녕히 가세요!")
        return 0


if __name__ == "__main__":
    sys.exit(main())
