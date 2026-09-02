"""Submódulo Benchmark Latência — RTT via requisição RPC (Módulos 1 e 2).

RTT = T_confirmacao - T_envio (Equação 1), em ms, com time.perf_counter().
Captura explícita do status HTTP: um 429 (rate limit) é registrado como
rejeição sob carga — métrica da curva de admissão do endpoint público.
"""
import asyncio
import time

import aiohttp

from . import config
from .storage import MetricLogger

# Operação pareada com a CEX: snapshot do livro de ordens do mesmo ativo
L2BOOK_PAYLOAD = {"type": "l2Book", "coin": config.COIN}


# Sem timeout explícito, o aiohttp usa 300 s. Uma conexão pendurada travaria o
# laço pareado por cinco minutos, interrompendo a coleta silenciosamente.
# 15 s é ~30x o P99 observado (~520 ms): generoso, mas limita o dano.
RPC_TIMEOUT = aiohttp.ClientTimeout(total=15)


async def measure_rtt(session: aiohttp.ClientSession) -> tuple[float, int]:
    """Dispara uma requisição l2Book e retorna (RTT em ms, status HTTP)."""
    t_envio = time.perf_counter()
    async with session.post(f"{config.TESTNET_API_URL}/info", json=L2BOOK_PAYLOAD,
                            timeout=RPC_TIMEOUT) as resp:
        await resp.read()
        t_confirmacao = time.perf_counter()
        return (t_confirmacao - t_envio) * 1000.0, resp.status


async def stress_burst(logger: MetricLogger, concurrency: int) -> dict:
    """Rajada de N requisições simultâneas; registra aceitas, rejeitadas e erros."""
    async with aiohttp.ClientSession() as session:
        tasks = [measure_rtt(session) for _ in range(concurrency)]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    accepted, rejected_429, errors = [], 0, 0
    mode = f"stress_{concurrency}"
    for r in results:
        if isinstance(r, Exception):
            errors += 1
            logger.log(source="hyperliquid_testnet", mode=mode,
                       rtt_ms="", http_status="", error=str(r))
        else:
            rtt, status = r
            if status == 200:
                accepted.append(rtt)
                logger.log(source="hyperliquid_testnet", mode=mode,
                           rtt_ms=round(rtt, 3), http_status=status)
            else:
                if status == 429:
                    rejected_429 += 1
                logger.log(source="hyperliquid_testnet", mode=mode,
                           rtt_ms="", http_status=status, error=f"HTTP {status}")

    summary = {"concurrency": concurrency, "accepted": len(accepted),
               "rejected_429": rejected_429, "errors": errors,
               "acceptance_rate": round(len(accepted) / concurrency, 4)}
    logger.log(source="hyperliquid_testnet", mode=f"admission_{concurrency}",
               rtt_ms="", http_status="", error="",
               accepted=len(accepted), rejected=rejected_429 + errors)
    return summary, accepted
