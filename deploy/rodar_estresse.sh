#!/usr/bin/env bash
# Ensaio de estresse pontual — levanta a curva de admissão do endpoint público.
#
# Executado SOMENTE a partir de instância que não esteja coletando. O limite de
# taxa da Hyperliquid incide também por endereço de origem: aplicar carga a
# partir do mesmo host que roda a coleta contínua degradaria as leituras
# passivas medidas no mesmo instante — o instrumento interferiria na grandeza
# que pretende medir. Por isso o ensaio vive na reserva, que fica ociosa.
#
# Se a reserva tiver sido promovida, ela passa a coletar e o ensaio se suspende
# sozinho. A verificação não olha o nome do serviço (que muda conforme o papel),
# e sim o fato observável: existem amostras passivas recentes neste host?
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
LOGS="$(pwd)/data/logs"
AGORA=$(date +%s)

if ls "$LOGS"/latency_*.csv >/dev/null 2>&1; then
    pas=$(awk -F, -v t="$((AGORA-300))" \
          '{gsub(/\r/,"")} $1>t && $5=="passive" {n++} END{print n+0}' \
          "$LOGS"/latency_*.csv)
    if [ "${pas:-0}" -gt 0 ]; then
        echo "[$(date -u '+%F %T')] ${pas} amostras passivas nos ultimos 5 min:"
        echo "                      esta instancia esta coletando — ensaio SUSPENSO."
        exit 0
    fi
fi

echo "[$(date -u '+%F %T')] iniciando ensaio de estresse (instancia ociosa)"
exec .venv/bin/python main.py stress
