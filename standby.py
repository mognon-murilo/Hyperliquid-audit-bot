"""Instância RESERVA — camada 4 da estratégia de resiliência.

Fica ociosa consultando a primária. Só inicia a coleta quando a
indisponibilidade for CONFIRMADA (N falhas consecutivas), evitando
split-brain: duas instâncias coletando ao mesmo tempo contaminariam os
dados, pois medem por caminhos de rede diferentes.

Uma vez promovida, NÃO retorna sozinha ao modo reserva — a volta é manual
e deliberada, para que a troca de ponto de observação fique registrada e
apareça claramente na análise (coluna `instance` de cada amostra).

Uso:
    PRIMARY_URL=http://<ip-privado-primaria>:8787/liveness python standby.py
"""
import asyncio
import sys
import time

import aiohttp

from bot import config
from bot.storage import MetricLogger
from main import run_collect


async def tenho_rede(session) -> bool:
    """Testemunha: a reserva consegue falar com a Hyperliquid?

    Distingue 'a primária caiu' de 'eu é que estou isolada'. Sem esse teste,
    uma partição de rede faria a reserva promover a si mesma enquanto a
    primária segue coletando normalmente — split-brain com dados duplicados.
    """
    try:
        async with session.post(config.WITNESS_URL, json={"type": "meta"},
                                timeout=aiohttp.ClientTimeout(total=10)) as r:
            return r.status == 200
    except Exception:
        return False


async def pingar_proprio_switch(session):
    """Prova externa de que a reserva está viva e de prontidão."""
    if not config.STANDBY_HEALTHCHECK_URL:
        return
    try:
        await session.post(config.STANDBY_HEALTHCHECK_URL, data="standby-idle",
                           timeout=aiohttp.ClientTimeout(total=10))
    except Exception:
        pass


async def primaria_saudavel(session) -> tuple[bool, str]:
    """Decide se a primária está VIVA — não se está coletando bem.

    Distinção deliberada: um endpoint que responde prova que o processo existe
    e executa seu laço de eventos. Ele pode estar temporariamente sem produzir
    amostras (uma requisição lenta, um pico de latência), e tratar isso como
    morte levaria a reserva a assumir enquanto a primária segue coletando —
    split-brain, com dados de dois caminhos de rede e ordens assinadas em
    conflito pela mesma chave.

    A divisão de responsabilidades é: 'viva porém parada' é competência do
    watchdog local, que reinicia o serviço na própria máquina; 'inalcançável ou
    congelada' é competência da reserva, que assume a coleta.
    """
    try:
        async with session.get(config.PRIMARY_URL,
                               timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status != 200:
                return False, f"HTTP {r.status}"
            d = await r.json()
            idade = time.time() - float(d.get("ts", 0))
            if idade > config.LIVENESS_MAX_AGE:
                # Responde, mas o sinal de vida congelou: processo travado.
                return False, f"liveness congelado ha {idade:.0f}s"
            if not d.get("healthy"):
                # Viva e respondendo. NÃO promove — o watchdog local trata.
                return True, f"viva porem sem amostras (watchdog local trata)"
            return True, f"ok amostras={d.get('samples_total')}"
    except Exception as e:
        return False, f"inacessivel: {e}"


async def vigiar():
    logger = MetricLogger("failover", ["event", "detail", "falhas_consecutivas"])
    falhas = 0
    print(f"Reserva ativa (instancia={config.INSTANCE_ID}).")
    print(f"Vigiando primaria em {config.PRIMARY_URL}")
    print(f"Promocao apos {config.STANDBY_FAILURES_TO_PROMOTE} falhas consecutivas "
          f"(~{config.STANDBY_FAILURES_TO_PROMOTE * config.STANDBY_POLL // 60} min).")

    async with aiohttp.ClientSession() as session:
        while True:
            await pingar_proprio_switch(session)   # "estou viva e de prontidão"
            ok, detalhe = await primaria_saudavel(session)
            if ok:
                if falhas:
                    logger.log(event="primaria_recuperada", detail=detalhe,
                               falhas_consecutivas=falhas)
                    print(f"[+] Primaria recuperada apos {falhas} falhas.")
                falhas = 0
            else:
                falhas += 1
                logger.log(event="falha_primaria", detail=detalhe,
                           falhas_consecutivas=falhas)
                print(f"[!] {falhas}/{config.STANDBY_FAILURES_TO_PROMOTE} — {detalhe}")
                if falhas >= config.STANDBY_FAILURES_TO_PROMOTE:
                    if not await tenho_rede(session):
                        logger.log(event="isolamento_detectado",
                                   detail="reserva sem acesso a Hyperliquid — "
                                          "promocao ABORTADA (provavel particao)",
                                   falhas_consecutivas=falhas)
                        print("[X] Eu e que estou isolada. Promocao abortada.")
                        await asyncio.sleep(config.STANDBY_POLL)
                        continue    # segue tentando, sem assumir

                    logger.log(event="PROMOVIDA", falhas_consecutivas=falhas,
                               detail=f"assumindo coleta como {config.INSTANCE_ID}")
                    print("=" * 60)
                    print(f"PROMOCAO: {config.INSTANCE_ID} assume a coleta.")
                    print("Ponto de observacao MUDOU — registrado na coluna 'instance'.")
                    print("=" * 60)
                    return
            await asyncio.sleep(config.STANDBY_POLL)


async def main():
    if not config.PRIMARY_URL:
        print("[X] Defina PRIMARY_URL (ex.: http://10.0.0.5:8787/liveness).")
        sys.exit(1)
    await vigiar()
    await run_collect()      # assume a coleta após a promoção


if __name__ == "__main__":
    asyncio.run(main())
