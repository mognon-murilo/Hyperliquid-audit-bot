"""Sinal de vida do BOT (camada 2 e 3 do watchdog).

Não confundir com bot/heartbeat.py, que monitora a REDE Hyperliquid.
Aqui o próprio coletor prova que continua produzindo dados:

  - grava um arquivo de liveness com timestamp e contadores;
  - opcionalmente pinga um dead man's switch externo (Healthchecks.io),
    que alerta o autor caso a VM inteira morra.

O sinal só é emitido se houve amostra nova desde a última checagem — assim
um processo vivo porém travado (zumbi) NÃO é confundido com saudável.
"""
import asyncio
import os
import time

import aiohttp
import ujson

from . import config


class LivenessBeacon:
    """Contador de amostras + emissor do sinal de vida."""

    def __init__(self):
        self.samples = 0
        self.started = time.time()
        self._last_reported = 0     # exige amostra REAL para se declarar saudável
        # Veredito e instante do ÚLTIMO ciclo do beacon. O endpoint HTTP deve
        # devolver exatamente estes valores, nunca recalcular por conta própria:
        # recalcular cria uma janela logo após cada tique em que o processo
        # saudável aparenta estar parado, e uma reserva consultando em fase com
        # esse ciclo promoveria a si mesma sem motivo (split-brain).
        self.healthy = True
        self.last_beat = self.started

    def record(self, n: int = 1):
        """Chamado pelos módulos de coleta a cada amostra gravada."""
        self.samples += n

    def _write(self, healthy: bool):
        os.makedirs(os.path.dirname(config.LIVENESS_FILE) or ".", exist_ok=True)
        payload = {
            "instance": config.INSTANCE_ID,
            "pid": os.getpid(),
            "ts": time.time(),
            "uptime_s": round(time.time() - self.started, 1),
            "samples_total": self.samples,
            "healthy": healthy,
        }
        tmp = config.LIVENESS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(ujson.dumps(payload))
        os.replace(tmp, config.LIVENESS_FILE)   # escrita atômica

    async def run(self):
        async with aiohttp.ClientSession() as session:
            while True:
                progrediu = self.samples > self._last_reported
                self._last_reported = self.samples
                self.healthy = progrediu          # veredito único do ciclo
                self.last_beat = time.time()
                self._write(progrediu)

                # Só pinga o switch externo se houve progresso real de coleta.
                if progrediu and config.HEALTHCHECK_URL:
                    try:
                        await session.post(config.HEALTHCHECK_URL,
                                           data=str(self.samples),
                                           timeout=aiohttp.ClientTimeout(total=10))
                    except Exception:
                        pass   # falha de ping nunca derruba a coleta
                await asyncio.sleep(config.LIVENESS_INTERVAL)


async def serve_liveness(beacon: "LivenessBeacon"):
    """Publica o estado em HTTP para a instância reserva consultar (camada 4)."""
    from aiohttp import web

    async def handler(_request):
        # Espelha o último ciclo do beacon — mesma fonte de verdade do arquivo
        # de liveness. `ts` é o instante daquele ciclo, não o de agora: assim,
        # se o beacon travar, o consumidor percebe pela idade do dado.
        return web.json_response({
            "instance": config.INSTANCE_ID,
            "ts": beacon.last_beat,
            "uptime_s": round(time.time() - beacon.started, 1),
            "samples_total": beacon.samples,
            "healthy": beacon.healthy
                       or (time.time() - beacon.started) < config.LIVENESS_GRACE,
        })

    app = web.Application()
    app.router.add_get("/liveness", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", config.LIVENESS_HTTP_PORT).start()
    while True:                      # mantém o servidor vivo junto das tarefas
        await asyncio.sleep(3600)


def read_liveness() -> dict | None:
    """Lê o arquivo de liveness (usado pelo watchdog externo)."""
    try:
        with open(config.LIVENESS_FILE, encoding="utf-8") as f:
            return ujson.loads(f.read())
    except Exception:
        return None
