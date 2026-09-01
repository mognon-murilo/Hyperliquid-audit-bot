"""Módulo 3 — Pareamento de baseline com CEX (Binance via CCXT).

Papel: APENAS baseline de RTT (o slippage NÃO é calculado na CEX).
Requisições EQUIVALENTES (snapshot do livro de ordens de ETH) disparadas
na MESMA janela temporal para os dois sistemas, isolando a rede local.
"""
import asyncio
import time

import aiohttp
import ccxt.async_support as ccxt

from . import config, latency
from .storage import MetricLogger


async def _cex_rtt(exchange) -> tuple[float, int]:
    t0 = time.perf_counter()
    await exchange.fetch_order_book(config.CEX_SYMBOL, limit=20)
    return (time.perf_counter() - t0) * 1000.0, 200


async def paired_loop(logger: MetricLogger):
    """Janela pareada: mesma operação, mesmo instante, nos dois sistemas."""
    exchange = getattr(ccxt, config.CEX_ID)({"enableRateLimit": True})
    try:
        await exchange.load_markets()          # handshake fora da medição
        async with aiohttp.ClientSession() as session:
            await latency.measure_rtt(session)  # aquecimento da conexão HL
            while True:
                hl_res, cex_res = await asyncio.gather(
                    latency.measure_rtt(session), _cex_rtt(exchange),
                    return_exceptions=True)
                for source, res in (("hyperliquid_testnet", hl_res),
                                    (config.CEX_ID, cex_res)):
                    if isinstance(res, Exception):
                        logger.log(source=source, mode="passive", rtt_ms="",
                                   http_status="", error=str(res))
                    else:
                        rtt, status = res
                        logger.log(source=source, mode="passive",
                                   rtt_ms=round(rtt, 3), http_status=status)
                await asyncio.sleep(config.LATENCY_INTERVAL)
    finally:
        await exchange.close()
