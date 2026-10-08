#!/usr/bin/env bash
# Verificação diária de integridade da coleta — SOMENTE LEITURA.
# Não altera arquivos, não reinicia serviço, não envia ordens.
#
# A lição de setembro de 2026: um coletor pode permanecer vivo e pontual
# produzindo dados inválidos por 31 dias. Vivacidade não é correção. Por isso
# aqui não se verifica apenas SE há amostras, mas se elas são recentes, se a
# cadência é a esperada, se os pares existem e se os valores são plausíveis.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
LOGS="$(pwd)/data/logs"
AGORA=$(date +%s)
JAN=3600                      # janela de "recente", em segundos
alertas=0

av() { echo "   !! $*"; alertas=$((alertas+1)); }
ok() { echo "   ok  $*"; }
tt() { echo; echo "== $* =="; }

L=$(ls -t "$LOGS"/latency_*.csv   2>/dev/null | head -1)
S=$(ls -t "$LOGS"/slippage_*.csv  2>/dev/null | head -1)
H=$(ls -t "$LOGS"/heartbeat_*.csv 2>/dev/null | head -1)
[ -n "${L:-}" ] || { echo "!! nenhum arquivo de latencia encontrado"; exit 1; }

echo "Verificacao de integridade — $(date -u '+%Y-%m-%d %H:%M UTC')"
echo "Arquivo corrente: $(basename "$L")"

# --- 1. Serviço ------------------------------------------------------------
tt "SERVICO"
est=$(systemctl is-active hyperliquid-bot 2>/dev/null || echo desconhecido)
[ "$est" = "active" ] && ok "hyperliquid-bot ativo" || av "hyperliquid-bot: $est"

# --- 2. Frescor: a última amostra é recente? -------------------------------
# Sem isto, um coletor congelado passa na verificação: as últimas linhas do
# arquivo continuam lá, limpas, apenas velhas.
tt "FRESCOR"
ult=$(tail -1 "$L" | cut -d, -f1)
idade=$(awk -v a="$AGORA" -v u="$ult" 'BEGIN{printf "%d", a-u}')
if [ "$idade" -le 120 ]; then ok "ultima amostra ha ${idade}s"
else av "ultima amostra ha ${idade}s — coleta possivelmente parada"; fi

# --- 3. Cadência por fluxo na última hora ----------------------------------
# Esperado: leitura a cada 5 s (720/h por fonte), ordem a cada 30 s (120/h).
tt "CADENCIA (ultima hora)"
contar() {   # $1=coluna  $2=valor
  awk -F, -v c="$1" -v v="$2" -v t="$((AGORA-JAN))" \
      '$1>t && $c==v {n++} END{print n+0}' "$L"
}
hl=$(contar 4 "hyperliquid_testnet")
bn=$(contar 4 "binance")
so=$(awk -F, -v t="$((AGORA-JAN))" '$1>t && $5=="signed_order"{n++} END{print n+0}' "$L")
pa=$(awk -F, -v t="$((AGORA-JAN))" '$1>t && $5=="passive"{n++} END{print n+0}' "$L")

[ "$pa" -ge 1000 ] && ok "leituras passivas: $pa/h" || av "leituras passivas: $pa/h (esperado ~1440)"
[ "$so" -ge  80 ]  && ok "ordens assinadas: $so/h"  || av "ordens assinadas: $so/h (esperado ~120)"

# Pareamento Hyperliquid x Binance: se um lado morre, o total ainda cresce.
if [ "$bn" -gt 0 ]; then
  raz=$(awk -v a="$hl" -v b="$bn" 'BEGIN{printf "%.2f", a/b}')
  faixa=$(awk -v r="$raz" 'BEGIN{print (r>=0.85 && r<=1.25) ? 1 : 0}')
  [ "$faixa" = "1" ] && ok "pareamento HL/Binance: $hl/$bn (razao $raz)" \
                     || av "pareamento desbalanceado: $hl/$bn (razao $raz)"
else
  av "nenhuma amostra da Binance na ultima hora — baseline morto"
fi

# --- 4. Validade das ordens assinadas --------------------------------------
tt "VALIDADE DAS ORDENS ASSINADAS (ultima hora)"
lim=$(awk -F, -v t="$((AGORA-JAN))" '$1>t && $5=="signed_order" && $8=="" {n++} END{print n+0}' "$L")
if [ "$so" -gt 0 ]; then
  pct=$(awk -v a="$lim" -v b="$so" 'BEGIN{printf "%.1f", 100*a/b}')
  bom=$(awk -v p="$pct" 'BEGIN{print (p>=90)?1:0}')
  [ "$bom" = "1" ] && ok "limpas: $lim/$so (${pct}%)" \
                   || av "limpas: $lim/$so (${pct}%) — abaixo de 90%"
  echo "   erros mais frequentes:"
  awk -F, -v t="$((AGORA-JAN))" '$1>t && $5=="signed_order" && $8!=""{print substr($8,1,50)}' "$L" \
    | sort | uniq -c | sort -rn | head -3 | sed 's/^/     /'
else
  av "nenhuma ordem assinada na ultima hora"
fi

# --- 5. Plausibilidade dos valores -----------------------------------------
# Uma linha sem erro pode ainda trazer valor absurdo (0 ms, 60000 ms).
tt "PLAUSIBILIDADE DOS VALORES"
mediana() {  # mediana da coluna 6 para o modo $1 na ultima hora
  awk -F, -v t="$((AGORA-JAN))" -v m="$1" -v s="$2" \
      '$1>t && $5==m && ($4==s||s=="") && $6!="" {print $6}' "$L" \
  | sort -n | awk '{v[NR]=$1} END{if(NR) printf "%.1f", (NR%2)?v[(NR+1)/2]:(v[NR/2]+v[NR/2+1])/2; else print "NA"}'
}
mp=$(mediana passive hyperliquid_testnet)
mb=$(mediana passive binance)
ms=$(mediana signed_order "")
for par in "leitura HL:$mp:50:3000" "leitura Binance:$mb:50:3000" "ordem assinada:$ms:150:6000"; do
  nome=${par%%:*}; resto=${par#*:}; val=${resto%%:*}; resto=${resto#*:}
  lo=${resto%%:*}; hi=${resto#*:}
  if [ "$val" = "NA" ]; then av "$nome: sem amostras"
  else
    dentro=$(awk -v v="$val" -v l="$lo" -v h="$hi" 'BEGIN{print (v>=l && v<=h)?1:0}')
    [ "$dentro" = "1" ] && ok "$nome: mediana ${val} ms" \
                        || av "$nome: mediana ${val} ms fora de [${lo},${hi}]"
  fi
done

# --- 6. Slippage: as execuções próprias continuam saindo? ------------------
tt "SLIPPAGE (ultimas 24 h)"
if [ -n "${S:-}" ]; then
  d1=$((AGORA-86400))
  pc=$(awk -F, -v t="$d1" '$1>t && $9=="private_controlled"{n++} END{print n+0}' "$S")
  pv=$(awk -F, -v t="$d1" '$1>t && $9=="private_controlled" && $8!=""{n++} END{print n+0}' "$S")
  [ "$pc" -ge 15 ] && ok "execucoes controladas: $pc (esperado ~24)" \
                   || av "execucoes controladas: $pc em 24 h — abaixo do esperado"
  if [ "$pc" -gt 0 ]; then
    [ "$pv" -eq "$pc" ] && ok "todas com slippage calculado" \
                        || av "$((pc-pv)) de $pc sem valor de slippage"
    echo "   faixa observada:"
    awk -F, -v t="$d1" '$1>t && $9=="private_controlled" && $8!=""{print $8}' "$S" \
      | sort -n | awk '{v[NR]=$1} END{if(NR) printf "     min %s | max %s | n=%d\n", v[1], v[NR], NR}'
  fi
else
  av "nenhum arquivo de slippage encontrado"
fi

# --- 7. Continuidade: houve buraco na série hoje? --------------------------
tt "CONTINUIDADE"
if [ -n "${H:-}" ]; then
  mg=$(awk -F, '$4=="beat" && $5!=""{if($5+0>m) m=$5+0} END{printf "%.0f", m}' "$H")
  [ "${mg:-0}" -le 60000 ] && ok "maior intervalo no arquivo: $((mg/1000))s" \
                           || av "maior intervalo no arquivo: $((mg/1000))s"
fi

# --- 8. Ordens em repouso ---------------------------------------------------
tt "LIVRO DE ORDENS"
if [ -x .venv/bin/python ]; then
  ab=$(.venv/bin/python -c "import bot.orders as o, bot.config as c
from hyperliquid.info import Info
print(len(Info(c.TESTNET_API_URL, skip_ws=True).open_orders(o.master_address())))" 2>/dev/null || echo "")
  if [ -z "$ab" ]; then av "nao foi possivel consultar ordens abertas"
  elif [ "$ab" -le 200 ]; then ok "ordens abertas: $ab"
  else av "ordens abertas: $ab — acumulo acima do normal, reiniciar com a correcao"
  fi
fi
echo "   ultima varredura: $(grep ',sweep,' "$L" | tail -1 | cut -d, -f8)"

# --- 9. Disco ---------------------------------------------------------------
tt "DISCO"
liv=$(df -BM --output=avail "$LOGS" | tail -1 | tr -dc '0-9')
[ "$liv" -ge 2048 ] && ok "livre: ${liv} MB" || av "livre: ${liv} MB — risco de encher"

# --- Veredito ---------------------------------------------------------------
echo
if [ "$alertas" -eq 0 ]; then
  echo "VEREDITO: APROVADO — nenhum alerta."
else
  echo "VEREDITO: ${alertas} ALERTA(S) — ver linhas marcadas com !!"
fi
exit 0
