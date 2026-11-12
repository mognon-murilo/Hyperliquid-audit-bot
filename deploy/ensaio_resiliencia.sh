#!/usr/bin/env bash
# Ensaios deliberados das camadas de resiliência (Subseção 3.3.4).
#
# A camada 1 disparou em produção duas vezes, em 21 e 24 de outubro. As
# camadas 2, 3 e 4 nunca foram exercidas: descrevê-las sem ensaio seria
# afirmar comportamento não observado. Cada ensaio aqui aplica um estímulo
# conhecido, cronometra a reação e grava a linha do tempo.
#
# Uso (na instância indicada):
#   primária:  bash deploy/ensaio_resiliencia.sh camada1
#              bash deploy/ensaio_resiliencia.sh camada2
#              bash deploy/ensaio_resiliencia.sh camada3e4
#              bash deploy/ensaio_resiliencia.sh restaurar
#   reserva:   bash deploy/ensaio_resiliencia.sh observar
#              bash deploy/ensaio_resiliencia.sh despromover
set -uo pipefail

cd "$(dirname "$0")/.."
APP_DIR="$(pwd)"
REGISTRO="${APP_DIR}/data/ensaios_resiliencia.log"
LIMITE=${LIMITE:-420}            # teto de espera, em segundos

agora() { date -u +%s.%N; }
iso()   { date -u -d "@${1%.*}" +%H:%M:%S; }

log() {
    local m="[$(date -u +%H:%M:%S)] $*"
    echo "$m"
    echo "$m" >> "${REGISTRO}"
}

decorrido() { echo "$1 $2" | awk '{printf "%.1f", $2 - $1}'; }

pid_bot() { systemctl show hyperliquid-bot -p MainPID --value 2>/dev/null; }

# ------------------------------------------------------------------ guardas
guardas() {
    if ! ls -d "${APP_DIR}"/data/logs_congelado_* >/dev/null 2>&1; then
        echo "ABORTADO: nao encontrei data/logs_congelado_*."
        echo "O conjunto da coleta precisa estar congelado ANTES dos ensaios,"
        echo "senao eles gravam amostras dentro da serie analisada."
        exit 1
    fi
    local n
    n=$(ls -1 "${APP_DIR}"/data/logs 2>/dev/null | wc -l)
    log "diretorio de ensaio: data/logs (${n} arquivos)"
}

# Espera uma condição virar verdadeira. Devolve o instante em que virou.
esperar() {
    local inicio="$1" cond="$2" t
    while :; do
        t=$(agora)
        if (( $(echo "$t $inicio $LIMITE" | awk '{print ($1-$2 > $3)}') )); then
            echo "ESTOUROU"; return 1
        fi
        if eval "$cond"; then echo "$t"; return 0; fi
        sleep 1
    done
}

cabecalho() {
    echo
    log "=============================================================="
    log "ENSAIO: $1"
    log "=============================================================="
}

# ---------------------------------------------------- camada 1: terminação
camada1() {
    guardas
    cabecalho "camada 1 — terminacao do processo (SIGKILL)"
    local p0 t0 t1
    p0=$(pid_bot)
    [ "${p0:-0}" = "0" ] && { log "bot nao esta ativo; inicie-o antes"; exit 1; }
    log "pid antes do estimulo: ${p0}"
    log "esperado: systemd reinicia em ~10 s (RestartSec=10, sem limite de tentativas)"

    t0=$(agora)
    sudo kill -9 "${p0}"
    log "t0 $(iso "$t0") — SIGKILL enviado ao pid ${p0}"

    t1=$(esperar "$t0" '[ "$(pid_bot)" != "0" ] && [ "$(pid_bot)" != "'"${p0}"'" ]') || {
        log "FALHOU: processo nao voltou em ${LIMITE} s"; exit 1; }
    log "t1 $(iso "$t1") — ativo de novo, pid $(pid_bot)"
    log "RECUPERACAO: $(decorrido "$t0" "$t1") s"
}

# ----------------------------------------------------- camada 2: estagnação
camada2() {
    guardas
    cabecalho "camada 2 — processo estagnado (SIGSTOP)"
    local p0 t0 t1
    p0=$(pid_bot)
    [ "${p0:-0}" = "0" ] && { log "bot nao esta ativo; inicie-o antes"; exit 1; }

    # SIGSTOP congela o processo sem termina-lo: o systemd continua vendo a
    # unidade como ativa e NAO reinicia. E exatamente a condicao que a
    # Subsecao 3.3.4 descreve — em execucao, porem estagnado — e que so o
    # criterio de progresso distingue de funcionamento normal.
    log "pid antes do estimulo: ${p0}"
    log "esperado: liveness congela, watchdog detecta apos 180 s e reinicia"
    log "          (deteccao em ate 180 + 60 = 240 s)"

    t0=$(agora)
    sudo kill -STOP "${p0}"
    log "t0 $(iso "$t0") — SIGSTOP enviado ao pid ${p0}"
    log "    systemd ve a unidade como: $(systemctl is-active hyperliquid-bot)"

    t1=$(esperar "$t0" '[ "$(pid_bot)" != "0" ] && [ "$(pid_bot)" != "'"${p0}"'" ]') || {
        log "FALHOU: watchdog nao reiniciou em ${LIMITE} s"
        log "liberando o processo congelado"; sudo kill -CONT "${p0}" 2>/dev/null; exit 1; }
    log "t1 $(iso "$t1") — reiniciado, pid $(pid_bot)"
    log "DETECCAO E RECUPERACAO: $(decorrido "$t0" "$t1") s"
    echo
    log "o que o watchdog registrou:"
    tail -5 "${APP_DIR}"/data/logs/watchdog_*.csv 2>/dev/null | tee -a "${REGISTRO}"
}

# ------------------------------------------ camadas 3 e 4: perda da instância
camada3e4() {
    guardas
    cabecalho "camadas 3 e 4 — perda da instancia primaria"
    log "Para o coletor E o watchdog: nada mais reinicia o bot localmente,"
    log "e o endpoint de liveness na porta 8787 deixa de responder."
    log "esperado na reserva: 10 falhas consecutivas a cada 30 s -> promocao em ~5 min"
    log "esperado no switch externo: alerta apos o periodo de carencia configurado"
    echo
    # A observacao ao vivo e dispensavel: o failover_*.csv da reserva carimba
    # cada decisao, e e dele que sai a linha do tempo. A confirmacao so existe
    # para o uso interativo; atraves de ssh --command nao ha quem responda.
    if [ "${SEM_CONFIRMAR:-0}" != "1" ]; then
        log "Para acompanhar ao vivo, rode na reserva, em outro terminal:"
        log "    bash deploy/ensaio_resiliencia.sh observar"
        echo
        read -r -p "Prosseguir e derrubar a primaria? [s/N] " r
        [ "${r,,}" = "s" ] || { log "cancelado"; exit 0; }
    fi

    local t0
    t0=$(agora)
    sudo systemctl stop hyperliquid-watchdog hyperliquid-bot
    log "t0 $(iso "$t0") — coletor e watchdog parados"
    log "    bot=$(systemctl is-active hyperliquid-bot) watchdog=$(systemctl is-active hyperliquid-watchdog)"
    log "    porta 8787: $(curl -s -o /dev/null -w '%{http_code}' -m 5 http://127.0.0.1:8787/liveness || echo inacessivel)"
    echo
    log "A primaria esta morta a partir de $(iso "$t0") UTC."
    log "Anote esse instante: e o t0 das camadas 3 e 4."
    log "Quando terminar, rode:  bash deploy/ensaio_resiliencia.sh restaurar"
}

# -------------------------------------------------- observação (na reserva)
observar() {
    cabecalho "observador — acompanhando a decisao da reserva"
    log "standby=$(systemctl is-active hyperliquid-standby)"
    log "aguardando eventos de failover (Ctrl-C para sair)"
    echo
    local arq
    arq=$(ls -1t "${APP_DIR}"/data/logs/failover_*.csv 2>/dev/null | head -1)
    if [ -z "${arq}" ]; then
        log "nenhum failover_*.csv ainda; acompanhando o journal"
        sudo journalctl -u hyperliquid-standby -f --no-pager
    else
        log "acompanhando ${arq}"
        tail -f "${arq}" | tee -a "${REGISTRO}"
    fi
}

# ------------------------------------------------------------- restauração
restaurar() {
    cabecalho "restauracao"
    sudo systemctl start hyperliquid-bot hyperliquid-watchdog 2>/dev/null
    # O servidor de liveness leva mais que tres segundos para ligar na 8787;
    # consultar antes disso devolve "inacessivel" e sugere falha onde nao ha.
    sleep 25
    for u in hyperliquid-bot hyperliquid-watchdog; do
        log "$(printf '%-24s %s' "$u" "$(systemctl is-active $u)")"
    done
    log "liveness: $(curl -s -m 5 http://127.0.0.1:8787/liveness || echo inacessivel)"
}

despromover() {
    cabecalho "despromocao da reserva (volta manual, por projeto)"
    log "A reserva NAO retorna sozinha ao modo de prontidao: a volta e manual"
    log "e deliberada, para que a troca de ponto de observacao fique registrada."
    # Promovida, a reserva coleta DENTRO da unidade hyperliquid-standby:
    # standby.py retorna de vigiar() e chama run_collect no mesmo processo.
    # Por isso `start` numa unidade ja ativa nao despromove nada — e preciso
    # reiniciar, para que o processo volte a nascer em modo de vigilancia.
    sudo systemctl stop hyperliquid-bot 2>/dev/null
    sudo systemctl restart hyperliquid-standby
    sleep 12
    log "bot=$(systemctl is-active hyperliquid-bot) standby=$(systemctl is-active hyperliquid-standby)"
    log "modo atual, pelo journal:"
    sudo journalctl -u hyperliquid-standby -n 4 --no-pager | tail -3
}

case "${1:-}" in
    camada1)     camada1 ;;
    camada2)     camada2 ;;
    camada3e4)   camada3e4 ;;
    observar)    observar ;;
    restaurar)   restaurar ;;
    despromover) despromover ;;
    *) sed -n '2,18p' "$0" | sed 's/^# \?//' ;;
esac
