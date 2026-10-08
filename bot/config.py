"""Configurações centrais do artefato de auditoria (TestNet apenas)."""
import os
from pathlib import Path

from dotenv import load_dotenv

# Carrega .env da raiz do projeto (nunca versionado — ver .gitignore).
# Variáveis já exportadas no ambiente têm precedência sobre o arquivo.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

# Endpoints oficiais da TestNet da Hyperliquid
TESTNET_API_URL = "https://api.hyperliquid-testnet.xyz"
TESTNET_WS_URL = "wss://api.hyperliquid-testnet.xyz/ws"

# Ativo monitorado (par líquido na TestNet)
COIN = "ETH"

# Baseline CEX (somente RTT — slippage é interno à Hyperliquid)
CEX_ID = "binance"
CEX_SYMBOL = "ETH/USDT"

# Carteira de TestNet (opcional; habilita RTT de ordem assinada e userFills).
#   HL_PRIVATE_KEY    = chave privada da API wallet (agent) — assina as ordens
#   HL_ACCOUNT_ADDRESS= endereço da conta principal que detém o saldo de teste
# Se HL_ACCOUNT_ADDRESS ficar vazio, assume-se que a chave é da própria conta.
# NUNCA usar a chave privada de uma carteira com fundos reais.
HL_PRIVATE_KEY = os.environ.get("HL_PRIVATE_KEY", "")
HL_ACCOUNT_ADDRESS = os.environ.get("HL_ACCOUNT_ADDRESS", "")

# Níveis de concorrência do estresse ativo (§4.3) + intermediários p/ curva de admissão
STRESS_LEVELS = [10, 50, 100, 200, 500, 1000]
STRESS_PAUSE = 60          # segundos entre rajadas (janela de recuperação do rate limit)

# Intervalos (segundos)
LATENCY_INTERVAL = 5       # amostragem RTT em regime passivo
ORDER_INTERVAL = 30        # amostragem RTT de ordem assinada
ORDER_SWEEP_EVERY = 10     # varre ordens orfas a cada N ciclos (~5 min)
ORDER_CANCEL_BATCH = 100   # ordens por chamada de bulk_cancel
# Esgotada a cota vitalicia do endereco (10k + 1 por USDC negociado), o
# endpoint de execucao passa a atender ~1 requisicao a cada 10 s. Lotes
# enviados mais rapido que isso sao recusados.
ORDER_CANCEL_PACING = 11   # segundos entre lotes de cancelamento
HEARTBEAT_TIMEOUT = 10     # sem mensagens WS -> registra falha
RECONNECT_BACKOFF = [1, 2, 5, 10, 30]

# Saída de dados
DATA_DIR = "data/logs"

# --- Identificação da instância coletora ---------------------------------
# Registrada em CADA amostra. Essencial para a integridade dos dados: se o bot
# reserva assumir a coleta, o caminho de rede muda e o RTT deixa de ser
# comparável — a análise precisa saber qual instância produziu cada linha.
INSTANCE_ID = os.environ.get("INSTANCE_ID", os.environ.get("COMPUTERNAME")
                             or os.environ.get("HOSTNAME") or "local")

# --- Watchdog do BOT (distinto do Heartbeat da REDE) ---------------------
LIVENESS_FILE = os.environ.get("LIVENESS_FILE", "data/liveness.json")
LIVENESS_INTERVAL = 30      # bot atualiza o arquivo a cada N segundos
LIVENESS_MAX_AGE = 180      # acima disso o watchdog considera o bot travado
LIVENESS_GRACE = 120        # carência na partida: sem amostras ainda é tolerado

# Dead man's switch externo (Healthchecks.io ou compatível). Vazio = desativado.
HEALTHCHECK_URL = os.environ.get("HEALTHCHECK_URL", "")

# Serviço a reiniciar quando o bot travar (usado pelo watchdog na VM)
SERVICE_NAME = os.environ.get("SERVICE_NAME", "hyperliquid-bot")
WATCHDOG_INTERVAL = 60      # frequência de checagem do watchdog
WATCHDOG_MAX_RESTARTS = 3   # após N reinícios sem sucesso, apenas alerta

# --- Camada 4: instância reserva (failover) ------------------------------
# A primária publica seu liveness em HTTP; a reserva consulta esse endereço.
LIVENESS_HTTP_PORT = int(os.environ.get("LIVENESS_HTTP_PORT", "8787"))
PRIMARY_URL = os.environ.get("PRIMARY_URL", "")   # ex.: http://10.0.0.5:8787/liveness
STANDBY_POLL = int(os.environ.get("STANDBY_POLL", "30"))
# Promoção só após N falhas CONSECUTIVAS — evita troca por soluço de rede
# (30 s x 10 = 5 min de indisponibilidade confirmada antes de assumir).
STANDBY_FAILURES_TO_PROMOTE = int(os.environ.get("STANDBY_FAILURES_TO_PROMOTE", "10"))

# Dead man's switch PRÓPRIO da reserva: prova que ela segue viva e pronta.
# Sem isso, a morte da reserva ociosa passaria despercebida (ela é silenciosa).
STANDBY_HEALTHCHECK_URL = os.environ.get("STANDBY_HEALTHCHECK_URL", "")

# Testemunha: se a reserva também não alcança a Hyperliquid, quem está isolada
# é ela própria — promover seria inútil (não conseguiria coletar) e poderia
# gerar split-brain com uma primária que continua saudável do outro lado.
WITNESS_URL = os.environ.get("WITNESS_URL", TESTNET_API_URL + "/info")

# --- Execução controlada (slippage das ordens próprias) ------------------
# Ordem IOC mínima que cruza o spread de propósito, gerando fill auditável.
CONTROLLED_FILL_ENABLED = os.environ.get("CONTROLLED_FILL", "1") == "1"
CONTROLLED_FILL_INTERVAL = 3600    # de hora em hora
CONTROLLED_FILL_NOTIONAL = 12.0    # USD por ordem (mínimo da rede é ~$10)
CONTROLLED_FILL_RETRIES = 4        # tentativas quando recusada por cota
