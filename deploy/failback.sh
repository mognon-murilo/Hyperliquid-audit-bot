#!/usr/bin/env bash

set -e
# Caminho relativo ao próprio script — funciona em qualquer usuário/VM
cd "$(dirname "$0")/.."

case "${1:-}" in
  parar_reserva)
      echo "==> [1/3] Parando coleta na RESERVA"
      systemctl stop hyperliquid-standby
      n=$(($(cat data/logs/latency_*.csv 2>/dev/null | wc -l) - 1))
      echo "    reserva coletou ${n} amostras durante a promocao"
      echo "    (preserve data/logs — sao dados validos do periodo)"
      ;;

  subir_primaria)
      echo "==> [2/3] Devolvendo coleta a PRIMARIA"
      systemctl start hyperliquid-bot hyperliquid-watchdog
      for _ in $(seq 1 20); do
          ss -tln 2>/dev/null | grep -q 8787 && break
          sleep 3
      done
      systemctl is-active hyperliquid-bot hyperliquid-watchdog
      ss -tln 2>/dev/null | grep -q 8787 \
          && echo "    endpoint 8787 publicado — pronta para ser vigiada" \
          || echo "    !! endpoint nao subiu; verifique journalctl -u hyperliquid-bot"
      ;;

  revigiar)
      echo "==> [3/3] Reserva volta ao papel de vigia"
      rm -f data/liveness.json          # descarta estado da promocao
      systemctl start hyperliquid-standby
      sleep 20
      journalctl -u hyperliquid-standby -n 4 --no-pager -o cat
      ;;

  *)
      echo "uso: failback.sh {parar_reserva|subir_primaria|revigiar}"
      exit 1
      ;;
esac
