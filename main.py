"""Artefato de auditoria — Hyperliquid L1 TestNet vs CEX (baseline).

Uso:
    python main.py run      # coleta contínua (pareado + heartbeat + auditor L2
                            #  + ordens assinadas/userFills se HL_PRIVATE_KEY definida)
    python main.py verify   # diagnóstico: chave, agent, saldo e ordem-teste
    python main.py stress   # estresse ativo: 10/50/100/200/500/1000 requisições
    python main.py report   # estatísticas: latência, slippage, uptime, admissão
"""
import asyncio
import sys

from bot import cex_baseline, config, heartbeat, latency, orders, stats
from bot.l2_auditor import L2Auditor
from bot.liveness import LivenessBeacon, serve_liveness
from bot.storage import MetricLogger


def make_loggers():
    return {
        "latency": MetricLogger("latency", ["source", "mode", "rtt_ms",
                                            "http_status", "error"]),
        "heartbeat": MetricLogger("heartbeat", ["event", "gap_ms", "chain_time",
                                                "detail"]),
        "slippage": MetricLogger("slippage", ["coin", "side", "exec_px", "ref_px",
                                              "slippage_pct", "channel", "error"]),
    }


async def run_collect():
    lg = make_loggers()
    beacon = LivenessBeacon()
    for logger in lg.values():
        logger.beacon = beacon          # cada amostra gravada alimenta o sinal de vida
    auditor = L2Auditor(lg["slippage"])
    tasks = [
        cex_baseline.paired_loop(lg["latency"]),
        heartbeat.watchdog(lg["heartbeat"]),
        auditor.run(),
        beacon.run(),
        serve_liveness(beacon),          # endpoint p/ a instância reserva
    ]
    if config.HL_PRIVATE_KEY:
        tasks += [
            orders.order_rtt_loop(lg["latency"]),
            orders.user_fills_loop(lg["slippage"], auditor.public_ref),
            orders.controlled_fill_loop(lg["slippage"], auditor.public_ref),
        ]
        print("Carteira TestNet detectada: RTT de ordem assinada + userFills ATIVOS.")
    else:
        print("Sem HL_PRIVATE_KEY: rodando apenas métricas públicas.")
    print(f"Instância: {config.INSTANCE_ID} | liveness: {config.LIVENESS_FILE}"
          + (" | dead man's switch ATIVO" if config.HEALTHCHECK_URL else ""))
    print(f"Coleta contínua iniciada (TestNet, coin={config.COIN}). Ctrl+C para parar.")
    await asyncio.gather(*tasks)


async def run_stress():
    lg = make_loggers()
    for i, n in enumerate(config.STRESS_LEVELS):
        print(f"Estresse ativo: {n} requisições simultâneas...")
        summary, accepted = await latency.stress_burst(lg["latency"], n)
        print(f"  admissão: {summary}")
        if accepted:
            print(f"  latência: {stats.summarize(accepted)}")
        if i < len(config.STRESS_LEVELS) - 1:
            print(f"  aguardando {config.STRESS_PAUSE}s (janela de recuperação)...")
            await asyncio.sleep(config.STRESS_PAUSE)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        asyncio.run(run_collect())
    elif cmd == "stress":
        asyncio.run(run_stress())
    elif cmd == "verify":
        orders.verify_setup()
    elif cmd == "dump":
        orders.dump_state()
    elif cmd == "report":
        for title, res in (("LATÊNCIA (RTT, ms)", stats.report_latency()),
                           ("CURVA DE ADMISSÃO", stats.report_admission()),
                           ("SLIPPAGE (%)", stats.report_slippage()),
                           ("UPTIME", stats.report_uptime())):
            print(f"\n=== {title} ===")
            if hasattr(res, "empty"):
                print(res.to_string(index=False) if not res.empty else "sem dados")
            else:
                print(res if res else "sem dados")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
