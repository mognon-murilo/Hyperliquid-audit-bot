"""Watchdog do BOT — processo independente que vigia o coletor.

Camada 2 da estratégia de resiliência. Roda como serviço separado, para que
uma falha do coletor não o derrube junto.

Verifica, a cada ciclo:
  1. Vivacidade  — o arquivo de liveness está fresco? (detecta processo zumbi)
  2. Ambiente    — há espaço em disco para continuar gravando?
Escalada: reinicia o serviço; após N tentativas sem sucesso, para de reiniciar
e apenas registra/alerta, evitando um laço de reinício infinito.

Uso:
    python watchdog_service.py            # laço contínuo
    python watchdog_service.py --once     # uma verificação (para cron)
"""
import shutil
import subprocess
import sys
import time

from bot import config
from bot.liveness import read_liveness
from bot.storage import MetricLogger

DISK_MIN_FREE_GB = 1.0


def log_event(logger, **kw):
    row = logger.log(**kw)
    print(f"[{time.strftime('%H:%M:%S')}] {kw}")
    return row


def restart_service() -> tuple[bool, str]:
    """Tenta reiniciar via systemd (Linux). Em outros SOs, apenas reporta."""
    if not shutil.which("systemctl"):
        return False, "systemctl indisponivel (fora do Linux)"
    try:
        r = subprocess.run(["systemctl", "restart", config.SERVICE_NAME],
                           capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            return True, "restart ok"
        return False, f"rc={r.returncode} {r.stderr.strip()[:200]}"
    except Exception as e:
        return False, str(e)


def check_disk() -> tuple[bool, float]:
    free_gb = shutil.disk_usage(".").free / (1024 ** 3)
    return free_gb >= DISK_MIN_FREE_GB, round(free_gb, 2)


def check_once(logger, failures: int) -> int:
    """Uma rodada de verificação. Devolve o novo contador de falhas."""
    ok_disk, free_gb = check_disk()
    if not ok_disk:
        log_event(logger, event="disk_low", detail=f"{free_gb} GB livres",
                  action="none", instancia_alvo=config.INSTANCE_ID)

    estado = read_liveness()
    if estado is None:
        log_event(logger, event="liveness_missing",
                  detail=config.LIVENESS_FILE, action="restart",
                  instancia_alvo=config.INSTANCE_ID)
        idade = None
    else:
        idade = time.time() - float(estado.get("ts", 0))
        # Carência: recém-iniciado ainda não produziu amostras — não é travamento.
        partindo = float(estado.get("uptime_s", 0)) < config.LIVENESS_GRACE
        saudavel = idade <= config.LIVENESS_MAX_AGE and (
            bool(estado.get("healthy")) or partindo)
        if saudavel:
            if failures:
                log_event(logger, event="recovered", detail=f"idade={idade:.0f}s",
                          action="none", instancia_alvo=estado.get("instance", ""))
            else:
                log_event(logger, event="ok",
                          detail=f"idade={idade:.0f}s amostras={estado.get('samples_total')}",
                          action="none", instancia_alvo=estado.get("instance", ""))
            return 0
        log_event(logger, event="stalled",
                  detail=f"idade={idade:.0f}s healthy={estado.get('healthy')}",
                  action="restart", instancia_alvo=estado.get("instance", ""))

    failures += 1
    if failures > config.WATCHDOG_MAX_RESTARTS:
        log_event(logger, event="escalated",
                  detail=f"{failures} falhas consecutivas — intervencao manual necessaria",
                  action="alert", instancia_alvo=config.INSTANCE_ID)
        return failures

    ok, detalhe = restart_service()
    log_event(logger, event="restart_attempt", detail=detalhe,
              action="ok" if ok else "falhou", instancia_alvo=config.INSTANCE_ID)
    return failures


def main():
    logger = MetricLogger("watchdog", ["event", "detail", "action", "instancia_alvo"])
    once = "--once" in sys.argv
    failures = 0
    print(f"Watchdog iniciado (alvo={config.SERVICE_NAME}, "
          f"max_age={config.LIVENESS_MAX_AGE}s). Ctrl+C para parar.")
    while True:
        failures = check_once(logger, failures)
        if once:
            return
        time.sleep(config.WATCHDOG_INTERVAL)


if __name__ == "__main__":
    main()
