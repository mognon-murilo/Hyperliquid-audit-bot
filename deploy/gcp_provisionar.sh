#!/usr/bin/env bash
# Provisionamento das duas VMs no Google Cloud.
# Executar no CLOUD SHELL do GCP (gcloud já autenticado).
#
#   bash gcp_provisionar.sh
#
# Cria: 2 instâncias e2-small (Ubuntu 24.04 LTS), regra de firewall para o
# endpoint de liveness, e imprime os IPs necessários para a configuração.
set -euo pipefail

# ---------------------------------------------------------------- parâmetros
REGIAO="${REGIAO:-southamerica-east1}"      # São Paulo — menor latência p/ Brasil
ZONA="${ZONA:-${REGIAO}-a}"
TIPO="${TIPO:-e2-small}"                    # 2 vCPU compartilhada, 2 GB
DISCO="${DISCO:-20GB}"
IMAGEM_FAMILIA="ubuntu-2404-lts-amd64"
IMAGEM_PROJETO="ubuntu-os-cloud"
TAG="coletor-tcc"

PROJETO="$(gcloud config get-value project 2>/dev/null)"
echo "==> Projeto: ${PROJETO}"
echo "==> Região:  ${REGIAO} / Zona: ${ZONA}"
echo "==> Tipo:    ${TIPO} (${DISCO})"
echo

# ----------------------------------------------------------------- APIs
# Em projeto novo o Compute Engine vem desabilitado; sem isto, tanto o
# firewall quanto as instâncias falham com PERMISSION_DENIED/SERVICE_DISABLED.
if gcloud services list --enabled --filter="config.name:compute.googleapis.com" \
       --format="value(config.name)" 2>/dev/null | grep -q compute; then
    echo "==> Compute Engine API ja habilitada"
else
    echo "==> Habilitando Compute Engine API (leva 1-2 min)"
    gcloud services enable compute.googleapis.com --quiet
    echo "    aguardando propagacao..."
    for i in $(seq 1 20); do
        if gcloud compute zones describe "${ZONA}" &>/dev/null; then
            echo "    API disponivel"
            break
        fi
        sleep 15
    done
fi

# ------------------------------------------------------------------ firewall
# A VPC default já permite tráfego interno, mas criamos regra explícita para
# a porta do endpoint de liveness — documentada e independente da default.
if gcloud compute firewall-rules describe "${TAG}-liveness" &>/dev/null; then
    echo "==> Regra de firewall ja existe"
else
    echo "==> Criando regra de firewall (porta 8787 entre as instancias)"
    gcloud compute firewall-rules create "${TAG}-liveness" \
        --direction=INGRESS \
        --action=ALLOW \
        --rules=tcp:8787 \
        --source-tags="${TAG}" \
        --target-tags="${TAG}" \
        --description="Endpoint de liveness entre coletor primario e reserva" \
        --quiet
fi

# ----------------------------------------------------------------- instâncias
criar_vm() {
    local nome="$1"
    if gcloud compute instances describe "${nome}" --zone="${ZONA}" &>/dev/null; then
        echo "==> ${nome} ja existe — pulando"
        return
    fi
    echo "==> Criando ${nome}"
    gcloud compute instances create "${nome}" \
        --zone="${ZONA}" \
        --machine-type="${TIPO}" \
        --image-family="${IMAGEM_FAMILIA}" \
        --image-project="${IMAGEM_PROJETO}" \
        --boot-disk-size="${DISCO}" \
        --boot-disk-type=pd-balanced \
        --tags="${TAG}" \
        --scopes=cloud-platform \
        --metadata=enable-oslogin=TRUE \
        --quiet
}

criar_vm "coletor-primaria"
criar_vm "coletor-reserva"

# --------------------------------------------------------------------- saída
echo
echo "=========================================================="
echo "INSTANCIAS CRIADAS"
echo "=========================================================="
gcloud compute instances list --filter="tags.items=${TAG}" \
    --format="table(name,zone,machineType.basename(),status,networkInterfaces[0].networkIP:label=IP_INTERNO,networkInterfaces[0].accessConfigs[0].natIP:label=IP_EXTERNO)"

IP_PRIMARIA=$(gcloud compute instances describe coletor-primaria --zone="${ZONA}" \
    --format='get(networkInterfaces[0].networkIP)')

echo
echo "IP INTERNO DA PRIMARIA: ${IP_PRIMARIA}"
echo
echo "Use este valor ao provisionar a reserva:"
echo "  sudo bash deploy/setup_vm.sh reserva http://${IP_PRIMARIA}:8787/liveness"
echo
echo "Conectar via SSH:"
echo "  gcloud compute ssh coletor-primaria --zone=${ZONA}"
echo "  gcloud compute ssh coletor-reserva  --zone=${ZONA}"
echo
echo "AO FINAL DA COLETA, destrua as instancias (disco parado tambem custa):"
echo "  gcloud compute instances delete coletor-primaria coletor-reserva --zone=${ZONA}"
