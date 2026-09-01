"""Submódulo Heartbeat Watchdog — uptime de blocos via WebSocket (Módulos 1, 2 e 4).

Assina o feed público da TestNet e monitora a chegada contínua de mensagens.
Registra falhas de conectividade, gaps e executa reconexão automática.
"""
import asyncio
import time

import ujson
import websockets

from . import config
from .storage import MetricLogger


async def watchdog(logger: MetricLogger):
    attempt = 0
    while True:
        try:
            async with websockets.connect(config.TESTNET_WS_URL, ping_interval=20) as ws:
                sub = {"method": "subscribe",
                       "subscription": {"type": "l2Book", "coin": config.COIN}}
                await ws.send(ujson.dumps(sub))
                logger.log(event="connected", detail=config.TESTNET_WS_URL)
                attempt = 0
                last_msg = time.perf_counter()
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=config.HEARTBEAT_TIMEOUT)
                        now = time.perf_counter()
                        gap_ms = (now - last_msg) * 1000.0
                        last_msg = now
                        msg = ujson.loads(raw)
                        ts_chain = msg.get("data", {}).get("time", "")
                        logger.log(event="beat", gap_ms=round(gap_ms, 3), chain_time=ts_chain)
                    except asyncio.TimeoutError:
                        logger.log(event="stall",
                                   gap_ms=config.HEARTBEAT_TIMEOUT * 1000,
                                   chain_time="")
        except Exception as e:
            backoff = config.RECONNECT_BACKOFF[min(attempt, len(config.RECONNECT_BACKOFF) - 1)]
            logger.log(event="disconnect", detail=f"{e!r}; retry in {backoff}s")
            attempt += 1
            await asyncio.sleep(backoff)
