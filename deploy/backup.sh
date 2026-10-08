#!/usr/bin/env bash
set -uo pipefail

cd "$(dirname "$0")/.."
APP_DIR="$(pwd)"
DATA_DIR="${APP_DIR}/data/logs"
STAMP="$(date +%Y%m%d_%H%M%S)"
HOST="$(hostname)"
INST="${INSTANCE_ID:-${HOST}}"
NOME="backup_${INST}_${STAMP}"
TMP="/tmp/${NOME}.tar.gz"

BACKUP_LOCAL_DIR="${BACKUP_LOCAL_DIR:-${APP_DIR}/data/backups}"
BACKUP_PEER="${BACKUP_PEER:-}"
BACKUP_GIT_REMOTE="${BACKUP_GIT_REMOTE:-}"
BACKUP_GIT_MANTER="${BACKUP_GIT_MANTER:-5}"   # pacotes mantidos por instancia
BACKUP_HEALTHCHECK_URL="${BACKUP_HEALTHCHECK_URL:-}"

log() { echo "[$(date +%H:%M:%S)] $*"; }
falhas=0

# ---------------------------------------------------------------- verificação
if [ "${1:-}" = "--verify" ]; then
    log "Verificando integridade dos backups em ${BACKUP_LOCAL_DIR}"
    ok=0; ruim=0
    for sha in "${BACKUP_LOCAL_DIR}"/*.sha256; do
        [ -e "$sha" ] || { log "nenhum backup encontrado"; exit 1; }
        if (cd "${BACKUP_LOCAL_DIR}" && sha256sum -c "$(basename "$sha")" >/dev/null 2>&1); then
            ok=$((ok+1))
        else
            ruim=$((ruim+1)); log "CORROMPIDO: $(basename "$sha")"
        fi
    done
    log "integros: ${ok} | corrompidos: ${ruim}"
    [ "$ruim" -eq 0 ] || exit 1
    exit 0
fi

# ------------------------------------------------------------------ empacota
if [ ! -d "${DATA_DIR}" ] || [ -z "$(ls -A "${DATA_DIR}" 2>/dev/null)" ]; then
    # Situação NORMAL na instância reserva: enquanto ociosa, ela não coleta.
    # Sai com sucesso e sinaliza saúde — do contrário o timer falharia todas
    # as noites e dispararia alarme falso no dead man's switch.
    log "Nenhum dado a preservar (instancia ociosa) — nada a fazer."
    [ -n "${BACKUP_HEALTHCHECK_URL}" ] && \
        curl -fsS -m 15 --data "ocioso: sem dados" "${BACKUP_HEALTHCHECK_URL}" >/dev/null 2>&1
    exit 0
fi

log "Empacotando ${DATA_DIR}"
tar -czf "${TMP}" -C "${APP_DIR}/data" logs
TAM=$(du -h "${TMP}" | cut -f1)
SHA=$(sha256sum "${TMP}" | cut -d' ' -f1)
N_ARQ=$(tar -tzf "${TMP}" | grep -c '\.csv$' || true)
log "pacote: ${TAM}, ${N_ARQ} CSVs, sha256=${SHA:0:16}..."

# -------------------------------------------------------------- destino local
mkdir -p "${BACKUP_LOCAL_DIR}"
cp "${TMP}" "${BACKUP_LOCAL_DIR}/${NOME}.tar.gz"
echo "${SHA}  ${NOME}.tar.gz" > "${BACKUP_LOCAL_DIR}/${NOME}.sha256"
if (cd "${BACKUP_LOCAL_DIR}" && sha256sum -c "${NOME}.sha256" >/dev/null 2>&1); then
    log "OK local: ${BACKUP_LOCAL_DIR}/${NOME}.tar.gz (verificado)"
else
    log "FALHA local: checksum nao confere"; falhas=$((falhas+1))
fi
# mantém os 10 backups mais recentes
ls -1t "${BACKUP_LOCAL_DIR}"/*.tar.gz 2>/dev/null | tail -n +11 | while read -r f; do
    rm -f "$f" "${f%.tar.gz}.sha256"
done

# --------------------------------------------------------------- destino peer
if [ -n "${BACKUP_PEER}" ]; then
    log "Enviando para ${BACKUP_PEER}"
    if rsync -q -e "ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20" \
             "${TMP}" "${BACKUP_LOCAL_DIR}/${NOME}.sha256" "${BACKUP_PEER}/" 2>/dev/null; then
        destino_host="${BACKUP_PEER%%:*}"; destino_path="${BACKUP_PEER#*:}"
        remoto=$(ssh -o ConnectTimeout=20 "${destino_host}" \
                 "sha256sum '${destino_path}/${NOME}.tar.gz' 2>/dev/null | cut -d' ' -f1" || true)
        if [ "${remoto}" = "${SHA}" ]; then
            log "OK peer: checksum confere no destino"
        else
            log "FALHA peer: checksum divergente (local=${SHA:0:12} remoto=${remoto:0:12})"
            falhas=$((falhas+1))
        fi
    else
        log "FALHA peer: rsync nao completou"; falhas=$((falhas+1))
    fi
fi

# ---------------------------------------------------------------- destino git
if [ -n "${BACKUP_GIT_REMOTE}" ]; then
    REPO="${APP_DIR}/data/backup_git"
    log "Versionando em ${BACKUP_GIT_REMOTE}"
    if [ ! -d "${REPO}/.git" ]; then
        git clone -q "${BACKUP_GIT_REMOTE}" "${REPO}" 2>/dev/null || {
            mkdir -p "${REPO}"; (cd "${REPO}" && git init -q); }
    fi
    # O remote é sempre reafirmado: uma execução anterior com URL incorreta
    # deixaria o repositório local apontando para o destino errado.
    (cd "${REPO}" && git remote remove origin 2>/dev/null; \
                     git remote add origin "${BACKUP_GIT_REMOTE}")

    # Sincroniza com o remoto ANTES de adicionar o novo pacote. As duas
    # instâncias enviam para o mesmo repositório; sem isto, a segunda a
    # empurrar é rejeitada por non-fast-forward e o backup falha em silêncio
    # até alguém investigar. Os nomes de arquivo incluem instância e horário,
    # então não há colisão de conteúdo — apenas de histórico.
    (cd "${REPO}" && git fetch -q origin main 2>/dev/null && \
                     git reset -q --hard FETCH_HEAD 2>/dev/null) || true

    cp "${TMP}" "${REPO}/${NOME}.tar.gz"
    cp "${BACKUP_LOCAL_DIR}/${NOME}.sha256" "${REPO}/"

    # Poda. Cada pacote empacota TODOS os registros acumulados, de modo que os
    # antigos sao subconjuntos estritos do mais recente: guardar dezenas e
    # guardar o mesmo conjunto aninhado dezenas de vezes. Sem poda o
    # repositorio chegou a 1,9 GB em 34 dias. Mantem-se os N mais recentes
    # POR INSTANCIA, para que uma nao apague os pacotes da outra.
    ls -1t "${REPO}"/backup_${INST}_*.tar.gz 2>/dev/null \
    | tail -n +$((BACKUP_GIT_MANTER + 1)) \
    | while read -r antigo; do
        rm -f "${antigo}" "${antigo%.tar.gz}.sha256"
      done
    saida=$( (cd "${REPO}" && git add -A && \
              git -c user.email=bot@tcc -c user.name="coletor" \
                  commit -qm "backup ${INST} ${STAMP}" && \
              git push origin HEAD:main) 2>&1 )
    if [ $? -eq 0 ]; then
        log "OK git: commit enviado"
    else
        # Erro completo no log — sem isto, a causa da falha fica invisível.
        log "FALHA git: $(echo "${saida}" | tail -3 | tr '\n' ' ')"
        falhas=$((falhas+1))
    fi
fi

rm -f "${TMP}"

# ------------------------------------------------------------- sinal de saúde
if [ "${falhas}" -eq 0 ] && [ -n "${BACKUP_HEALTHCHECK_URL}" ]; then
    curl -fsS -m 15 --data "${NOME} ${TAM} sha=${SHA:0:16}" \
         "${BACKUP_HEALTHCHECK_URL}" >/dev/null 2>&1 || true
fi

if [ "${falhas}" -gt 0 ]; then
    log "CONCLUIDO COM ${falhas} FALHA(S)"
    exit 1
fi
log "Backup concluido e verificado."
