#!/usr/bin/env python3
"""서버 세팅만 한 번 실행하고 종료하는 도우미.

    python setup_server.py

봇을 초대한 뒤 이걸 한 번 돌리면 카테고리·채널·역할·메이드 소개 카드가 만들어집니다.
(`/카페세팅` 명령과 같은 일을 합니다)
"""
from __future__ import annotations

import asyncio
import logging
import sys

from bot import build_cafe, setup_logging
from maidcafe.config import Settings
from maidcafe.personas import ALL
from maidcafe.runtime import MaidClient, MaidRuntime
from maidcafe.server_setup import setup_guild

log = logging.getLogger("maidcafe.setup")


class SetupClient(MaidClient):
    async def on_ready(self) -> None:      # noqa: D401
        log.info("세팅 시작: %s", self.user)
        for guild in self.guilds:
            if guild.me.guild_permissions.manage_channels is False:
                log.error("%s: 채널 관리 권한이 없습니다.", guild.name)
                continue
            try:
                summary = await setup_guild(self.cafe, guild)
                log.info("✅ %s — 생성 %s / 기존 %s / 카드 %d장",
                         guild.name, summary["created"] or "없음",
                         summary["existing"] or "없음", summary["cards"])
            except Exception:
                log.exception("❌ %s 세팅 실패", guild.name)
        await self.close()


async def main() -> int:
    settings = Settings.from_env()
    pairs = settings.chat_tokens()
    if not pairs:
        log.error("토큰이 없습니다. .env 에 DISCORD_BOT_TOKEN_1 부터 채워 주세요.")
        return 2

    cafe = build_cafe(settings)
    # 첫 번째 토큰(대표 메이드)으로 접속
    idx, token = pairs[0]
    client = SetupClient(cafe, ALL[idx], is_head=True)
    runtime = MaidRuntime(cafe, ALL[idx], token, is_head=True, client=client)
    cafe.runtimes[ALL[idx].key] = runtime

    try:
        await client.start(token)
    except Exception:
        log.exception("세팅용 접속 실패")
        return 1
    finally:
        cafe.store.close()
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(asyncio.run(main()))
