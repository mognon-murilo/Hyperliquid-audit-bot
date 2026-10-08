#!/usr/bin/env bash
# Uso:
#   sudo bash deploy/setup_vm.sh primaria
#   sudo bash deploy/setup_vm.sh reserva http://10.0.0.5:8787/liveness
set -euo pipefail

PAPEL="${1:-primaria}"
PRIMARY_URL_ARG="${2:-}"
APP_USER="${SUDO_USER:-$(whoami)}"
# Diretório do projeto deduzido da localização deste script — independe do
# nome da pasta criada pelo git clone (que segue a capitalização do repositório).
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
export DEBIAN_FRONTEND=noninteractive

echo "==> Provisionando papel: ${PAPEL}  (usuario: ${APP_USER})"

# --- 1. systemd disponível? (no WSL2 exige habilitação explícita) ----------
# /run/systemd/system é a deteccao canonica — `pidof systemd` falha em imagens
# enxutas (sem procps) e nao localiza o PID 1 em algumas distribuicoes.
if [ ! -d /run/systemd/system ]; then
    echo "!! systemd nao esta ativo."
    if grep -qi microsoft /proc/version 2>/dev/null; then
        echo "   Detectado WSL2 — habilitando systemd em /etc/wsl.conf"
        printf '[boot]\nsystemd=true\n' > /etc/wsl.conf
        echo "   >>> Rode no PowerShell:  wsl --shutdown"
        echo "   >>> Depois reabra a distro e execute este script novamente."
        exit 1
    fi
    echo "   Ambiente sem systemd — abortando."
    exit 1
fi

# --- 2. Dependências de sistema ------------------------------------------
echo "==> Instalando pacotes base"
apt-get update -qq
apt-get install -y -qq python3-venv python3-pip git curl >/dev/null

# --- 3. Ambiente virtual e bibliotecas -----------------------------------
if [ ! -d "${APP_DIR}" ]; then
    echo "!! ${APP_DIR} nao existe. Copie o projeto para la antes de rodar."
    exit 1
fi
cd "${APP_DIR}"
echo "==> Criando ambiente virtual"
sudo -u "${APP_USER}" python3 -m venv .venv
sudo -u "${APP_USER}" .venv/bin/pip install -q --upgrade pip
sudo -u "${APP_USER}" .venv/bin/pip install -q -r requirements.txt
echo "    $(.venv/bin/python --version) com $(.venv/bin/pip list 2>/dev/null | wc -l) pacotes"

# --- 4. Credenciais -------------------------------------------------------
if [ ! -f "${APP_DIR}/.env" ]; then
    echo "!! ATENCAO: .env ausente. Crie-o com HL_PRIVATE_KEY e HL_ACCOUNT_ADDRESS."
    sudo -u "${APP_USER}" cp .env.example .env
fi
chmod 600 "${APP_DIR}/.env"

# --- 4b. Propriedade dos arquivos ----------------------------------------
# O script roda sob sudo, mas os serviços rodam como ${APP_USER}. Sem isto,
# qualquer diretório criado por root aqui impede o coletor de gravar
# (PermissionError ao abrir os CSVs) e o serviço entra em ciclo de reinício.
mkdir -p "${APP_DIR}/data/logs" "${APP_DIR}/data/backups"
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"
echo "==> Propriedade ajustada para ${APP_USER}"

# --- 5. Serviços systemd --------------------------------------------------
echo "==> Instalando unidades systemd"
gerar_unidade() {
    local nome="$1" desc="$2" exec="$3" extra_env="$4" usuario="$5"
    cat > "/etc/systemd/system/${nome}.service" <<EOF
[Unit]
Description=${desc}
After=network-online.target
Wants=network-online.target
# Desabilita o limitador de reinicios. Sem isto o systemd desiste apos 5
# falhas rapidas e deixa o servico parado — inaceitavel numa coleta de
# semanas. Estas chaves pertencem a [Unit] nas versoes recentes do systemd.
StartLimitIntervalSec=0
StartLimitBurst=0

[Service]
Type=simple
User=${usuario}
WorkingDirectory=${APP_DIR}
Environment=PYTHONUNBUFFERED=1
${extra_env}
ExecStart=${APP_DIR}/.venv/bin/python ${exec}
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
}

if [ "${PAPEL}" = "primaria" ]; then
    gerar_unidade "hyperliquid-bot" "Coletor Hyperliquid (primaria)" "main.py run" \
        "Environment=INSTANCE_ID=vm-primaria" "${APP_USER}"
    gerar_unidade "hyperliquid-watchdog" "Watchdog do Coletor (camada 2)" "watchdog_service.py" \
        "Environment=SERVICE_NAME=hyperliquid-bot
Environment=LIVENESS_FILE=${APP_DIR}/data/liveness.json" "root"
    SERVICOS="hyperliquid-bot hyperliquid-watchdog"
else
    if [ -z "${PRIMARY_URL_ARG}" ]; then
        echo "!! Papel 'reserva' exige a URL da primaria como 2o argumento."
        exit 1
    fi
    gerar_unidade "hyperliquid-standby" "Reserva do Coletor (camada 4)" "standby.py" \
        "Environment=INSTANCE_ID=vm-reserva
Environment=PRIMARY_URL=${PRIMARY_URL_ARG}" "${APP_USER}"
    SERVICOS="hyperliquid-standby"

    # --- Ensaio de estresse (curva de admissão) ---------------------------
    # Vive na reserva de propósito: o limite de taxa incide por endereço de
    # origem, e aplicar carga a partir da primária degradaria as leituras
    # passivas medidas no mesmo instante. Duas execuções diárias cobrem
    # janelas de mercado distintas — 04h UTC em período ocioso e 15h30 UTC
    # com a bolsa norte-americana aberta.
    #
    # O horário foge de propósito das 03h, quando roda o backup: o ensaio leva
    # uns seis minutos e empacotar arquivos em escrita produz a advertência
    # "file changed as we read it", com a última linha possivelmente truncada
    # no pacote.
    cat > /etc/systemd/system/hyperliquid-estresse.service <<EOF
[Unit]
Description=Ensaio de estresse — curva de admissao do endpoint publico
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=${APP_USER}
WorkingDirectory=${APP_DIR}
Environment=PYTHONUNBUFFERED=1
# Sem sobrescrever INSTANCE_ID: a maquina e a mesma, e a coluna de modo
# (stress_/admission_) ja distingue o ensaio de qualquer outro dado. Dois
# rotulos para uma so instancia apenas criam risco de a analise filtrar por
# um deles e perder o resto.
ExecStart=/bin/bash ${APP_DIR}/deploy/rodar_estresse.sh
StandardOutput=journal
StandardError=journal
EOF

    cat > /etc/systemd/system/hyperliquid-estresse.timer <<'EOF'
[Unit]
Description=Dispara o ensaio de estresse em duas janelas de mercado por dia

[Timer]
OnCalendar=*-*-* 04:00:00
OnCalendar=*-*-* 15:30:00
Persistent=true
RandomizedDelaySec=300

[Install]
WantedBy=timers.target
EOF
fi

# --- 6. Backup verificado (ambos os papéis) -------------------------------
# Instalado em toda instância: a reserva também coleta quando promovida,
# e esses dados precisam da mesma proteção.
echo "==> Instalando backup diario"
# Preserva os destinos configurados a mao. Reexecutar este script regenera o
# arquivo de servico do zero, e sem esta salvaguarda a configuracao manual e
# apagada em silencio: foi o que ocorreu na reserva em 08/10/2026, deixando os
# dados sem copia externa ate alguem perceber.
BACKUP_ENV_EXISTENTE=""
if [ -f /etc/systemd/system/hyperliquid-backup.service ]; then
    BACKUP_ENV_EXISTENTE=$(grep '^Environment=BACKUP_' \
        /etc/systemd/system/hyperliquid-backup.service 2>/dev/null || true)
    [ -n "${BACKUP_ENV_EXISTENTE}" ] && \
        echo "    preservando $(echo "${BACKUP_ENV_EXISTENTE}" | wc -l) destino(s) ja configurado(s)"
fi
cat > /etc/systemd/system/hyperliquid-backup.service <<EOF
[Unit]
Description=Backup verificado dos dados coletados
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=${APP_USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=-${APP_DIR}/.env
# Destinos externos — descomente ao menos UM antes da coleta oficial.
# Sem eles o backup nao sai da instancia e nao protege contra perde-la.
# Environment=BACKUP_PEER=usuario@IP_PRIVADO_DA_OUTRA_VM:/home/usuario/backups
# Environment=BACKUP_GIT_REMOTE=git@github.com:usuario/repositorio-privado.git
# Environment=BACKUP_HEALTHCHECK_URL=https://hc-ping.com/uuid-do-backup
${BACKUP_ENV_EXISTENTE}
ExecStart=/bin/bash ${APP_DIR}/deploy/backup.sh
StandardOutput=journal
StandardError=journal
EOF

cat > /etc/systemd/system/hyperliquid-backup.timer <<'EOF'
[Unit]
Description=Dispara o backup diario dos dados coletados

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
RandomizedDelaySec=300

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
for s in ${SERVICOS}; do systemctl enable "$s" >/dev/null 2>&1; done
# --now: `enable` sozinho so agenda para o proximo boot. Sem isto o timer
# fica habilitado porem INATIVO ate a VM reiniciar — e o backup nunca roda.
systemctl enable --now hyperliquid-backup.timer >/dev/null 2>&1
if [ "${PAPEL}" = "reserva" ]; then
    systemctl enable --now hyperliquid-estresse.timer >/dev/null 2>&1
fi

if ! grep -q '^Environment=BACKUP_' /etc/systemd/system/hyperliquid-backup.service; then
    echo
    echo "    !! ATENCAO: nenhum destino externo de backup configurado."
    echo "       Edite /etc/systemd/system/hyperliquid-backup.service e"
    echo "       descomente BACKUP_PEER ou BACKUP_GIT_REMOTE antes da coleta."
fi

echo
echo "==> Provisionamento concluido. Servicos: ${SERVICOS} + hyperliquid-backup.timer"
echo "    Iniciar:  sudo systemctl start ${SERVICOS}"
echo "    Status :  systemctl status hyperliquid-bot"
echo "    Logs   :  journalctl -u hyperliquid-bot -f"
