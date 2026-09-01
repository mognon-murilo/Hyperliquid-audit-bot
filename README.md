# Artefato de Auditoria — Hyperliquid L1 (TestNet)

Robô de telemetria do TCC *"Avaliação de Desempenho e Transparência em
Infraestruturas DeFi"* (UPF, 2026). Coleta métricas de latência (RTT),
transparência do orderbook (slippage) e disponibilidade (uptime) na
**TestNet** da Hyperliquid, com baseline de RTT em CEX (Binance via CCXT).

## Estrutura (mapeada à proposta, §4.2)

| Arquivo | Papel |
|---|---|
| `bot/latency.py` | Benchmark Latência — RTT + status HTTP (429 = curva de admissão) |
| `bot/orders.py` | RTT de ordem assinada (Eq. 1 literal) + canal privado userFills |
| `bot/l2_auditor.py` | Auditor L2 Book — slippage feed público vs execução |
| `bot/heartbeat.py` | Heartbeat Watchdog — uptime via WebSocket + reconexão |
| `bot/cex_baseline.py` | Módulo 3 — RTT pareado (mesma operação, mesma janela) na Binance |
| `bot/storage.py` | Módulo 4 — logs JSONL + CSV com etiqueta de regime de mercado |
| `bot/stats.py` | Latência, curva de admissão, slippage e % de uptime |

## Resiliência (4 camadas)

| Camada | Detecta | Componente |
|---|---|---|
| 1 | Processo morreu | `systemd` `Restart=always` (`deploy/*.service`) |
| 2 | Processo vivo mas travado | `bot/liveness.py` + `watchdog_service.py` |
| 3 | VM inteira morreu | Dead man's switch externo (`HEALTHCHECK_URL`) |
| 4 | Falha prolongada | Instância reserva (promoção manual) |

Toda amostra carrega a coluna `instance` — se a reserva assumir, o caminho de
rede muda e o RTT deixa de ser comparável; a análise precisa saber a origem.

```bash
python watchdog_service.py          # laço contínuo
python watchdog_service.py --once   # verificação única (cron)
```

## Carteira de TestNet (opcional)

Habilita o RTT de ordem assinada e o cruzamento público × privado:

```
set HL_PRIVATE_KEY=0x...   # chave de carteira EXCLUSIVA de TestNet
```

Nunca usar uma chave que controle fundos reais na MainNet.

## Uso

```bash
pip install -r requirements.txt
python main.py run      # coleta contínua 24/7 (passivo + heartbeat + auditor)
python main.py stress   # estresse ativo: 10/50/100/1000 requisições
python main.py report   # estatísticas consolidadas por fonte/modo
```

Os dados ficam em `data/logs/` (um par `.jsonl`/`.csv` por métrica por dia).
