#!/usr/bin/env bash
# Verificação diária de integridade da coleta — SOMENTE LEITURA.
# Não altera arquivos, não reinicia serviço, não envia ordens.
#
# A lição de setembro de 2026: um coletor pode permanecer vivo e pontual
# produzindo dados inválidos por 31 dias. Vivacidade não é correção. Por isso
# aqui não se verifica apenas SE há amostras, mas se elas são recentes, se a
# cadência é a esperada, se os pares existem e se os valores são plausíveis.
#
# NOTA SOBRE \r: o módulo csv do Python termina as linhas em \r\n em qualquer
# sistema operacional. Sem remover esse caractere, o último campo de cada
# registro é "\r" e não "" — o que faz um campo de erro vazio parecer
# preenchido. Todo programa awk abaixo começa removendo-o.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
LOGS="$(pwd)/data/logs"
AGORA=$(date +%s)
JAN=3600                      # janela de "recente", em segundos
DIA=86400
alertas=0

av() { echo "   !! $*"; alertas=$((alertas+1)); }
ok() { echo "   ok  $*"; }
tt() { echo; echo "== $* =="; }

# Arquivo mais recente (frescor, varredura) e os DOIS mais recentes (contagens).
# Um reinicio abre arquivo novo: lendo so o ultimo, uma verificacao feita logo
# apos o reinicio enxerga poucos minutos de dados e acusa cadencia baixa onde
# a taxa esta correta. Ler os dois atravessa essa fronteira.
LNEW=$(ls -t "$LOGS"/latency_*.csv   2>/dev/null | head -1)
SNEW=$(ls -t "$LOGS"/slippage_*.csv  2>/dev/null | head -1)
H=$(ls -t "$LOGS"/heartbeat_*.csv    2>/dev/null | head -2 | tr '\n' ' ')
L=$(ls -t "$LOGS"/latency_*.csv      2>/dev/null | head -2 | tr '
' ' ')
S=$(ls -t "$LOGS"/slippage_*.csv     2>/dev/null | head -2 | tr '
' ' ')
[ -n "${LNEW:-}" ] || { echo "!! nenhum arquivo de latencia encontrado"; exit 1; }

T1=$((AGORA-JAN))
T24=$((AGORA-DIA))

echo "Verificacao de integridade — $(date -u '+%Y-%m-%d %H:%M UTC')"
echo "Arquivos lidos : $(for f in $L; do basename "$f"; done | tr "
" " ")"

# --- 1. Serviço ------------------------------------------------------------
tt "SERVICO"
est=$(systemctl is-active hyperliquid-bot 2>/dev/null || echo desconhecido)
[ "$est" = "active" ] && ok "hyperliquid-bot ativo" || av "hyperliquid-bot: $est"

# --- 2. Frescor ------------------------------------------------------------
# Sem isto, um coletor congelado passa na verificação: as últimas linhas do
# arquivo continuam lá, limpas, apenas velhas.
tt "FRESCOR"
ult=$(tail -1 "$LNEW" | cut -d, -f1)
idade=$(awk -v a="$AGORA" -v u="$ult" 'BEGIN{printf "%d", a-u}')
if [ "$idade" -le 120 ]; then ok "ultima amostra ha ${idade}s"
else av "ultima amostra ha ${idade}s — coleta possivelmente parada"; fi

# --- 3. Cadência por fluxo na última hora ----------------------------------
tt "CADENCIA (ultima hora)"
# Restrito a mode=passive: as ordens assinadas tambem tem fonte
# hyperliquid_testnet e inflariam a razao de pareamento sem significado.
conta_src() {
  awk -F, -v v="$1" -v t="$T1" '{gsub(/\r/,"")} $1>t && $4==v && $5=="passive" {n++} END{print n+0}' $L
}
conta_modo() {
  awk -F, -v v="$1" -v t="$T1" '{gsub(/\r/,"")} $1>t && $5==v {n++} END{print n+0}' $L
}
hl=$(conta_src hyperliquid_testnet)
bn=$(conta_src binance)
so=$(conta_modo signed_order)
pa=$(conta_modo passive)

[ "$pa" -ge 1000 ] && ok "leituras passivas: $pa/h" || av "leituras passivas: $pa/h (esperado ~1440)"
[ "$so" -ge  80 ]  && ok "ordens assinadas: $so/h"  || av "ordens assinadas: $so/h (esperado ~120)"

if [ "$bn" -gt 0 ]; then
  raz=$(awk -v a="$hl" -v b="$bn" 'BEGIN{printf "%.2f", a/b}')
  dentro=$(awk -v r="$raz" 'BEGIN{print (r>=0.85 && r<=1.35) ? 1 : 0}')
  [ "$dentro" = "1" ] && ok "pareamento HL/Binance: $hl/$bn (razao $raz)" \
                      || av "pareamento desbalanceado: $hl/$bn (razao $raz)"
else
  av "nenhuma amostra da Binance na ultima hora — baseline morto"
fi

# --- 4. Validade das ordens assinadas --------------------------------------
tt "VALIDADE DAS ORDENS ASSINADAS (ultima hora)"
lim=$(awk -F, -v t="$T1" '{gsub(/\r/,"")} $1>t && $5=="signed_order" && $8=="" {n++} END{print n+0}' $L)
if [ "$so" -gt 0 ]; then
  pct=$(awk -v a="$lim" -v b="$so" 'BEGIN{printf "%.1f", 100*a/b}')
  bom=$(awk -v p="$pct" 'BEGIN{print (p>=90)?1:0}')
  if [ "$bom" = "1" ]; then
    ok "limpas: $lim/$so (${pct}%)"
  else
    av "limpas: $lim/$so (${pct}%) — abaixo de 90%"
    echo "   erros mais frequentes:"
    awk -F, -v t="$T1" '{gsub(/\r/,"")} $1>t && $5=="signed_order" && $8!=""{print substr($8,1,50)}' $L \
      | sort | uniq -c | sort -rn | head -3 | sed 's/^/     /'
  fi
else
  av "nenhuma ordem assinada na ultima hora"
fi

# --- 5. Plausibilidade dos valores -----------------------------------------
# Uma linha sem erro pode ainda trazer valor absurdo (0 ms, 60000 ms).
tt "PLAUSIBILIDADE DOS VALORES"
mediana() {
  awk -F, -v t="$T1" -v m="$1" -v s="$2" \
      '{gsub(/\r/,"")} $1>t && $5==m && ($4==s||s=="") && $6!="" {print $6}' $L \
  | sort -n \
  | awk '{v[NR]=$1} END{if(NR) printf "%.1f", (NR%2)?v[(NR+1)/2]:(v[NR/2]+v[NR/2+1])/2; else print "NA"}'
}
mp=$(mediana passive hyperliquid_testnet)
mb=$(mediana passive binance)
ms=$(mediana signed_order "")
for par in "leitura HL|$mp|50|3000" "leitura Binance|$mb|50|3000" "ordem assinada|$ms|150|6000"; do
  IFS='|' read -r nome val lo hi <<< "$par"
  if [ "$val" = "NA" ] || [ -z "$val" ]; then
    av "$nome: sem amostras"
  else
    dentro=$(awk -v v="$val" -v l="$lo" -v h="$hi" 'BEGIN{print (v>=l && v<=h)?1:0}')
    [ "$dentro" = "1" ] && ok "$nome: mediana ${val} ms" \
                        || av "$nome: mediana ${val} ms fora de [${lo},${hi}]"
  fi
done

# --- 6. Slippage: as execuções próprias continuam saindo? ------------------
tt "SLIPPAGE (ultimas 24 h)"
if [ -n "${S:-}" ]; then
  pc=$(awk -F, -v t="$T24" '{gsub(/\r/,"")} $1>t && $9=="private_controlled"{n++} END{print n+0}' $S)
  pv=$(awk -F, -v t="$T24" '{gsub(/\r/,"")} $1>t && $9=="private_controlled" && $8!=""{n++} END{print n+0}' $S)
  [ "$pc" -ge 15 ] && ok "execucoes tentadas: $pc (esperado ~24)" \
                   || av "execucoes tentadas: $pc em 24 h — abaixo do esperado"
  if [ "$pc" -gt 0 ]; then
    taxa=$(awk -v a="$pv" -v b="$pc" 'BEGIN{printf "%.0f", 100*a/b}')
    # Ordem IOC que nao cruza o spread nao gera fill: alguma perda e normal.
    [ "$taxa" -ge 50 ] && ok "com slippage calculado: $pv/$pc (${taxa}%)" \
                       || av "com slippage calculado: $pv/$pc (${taxa}%) — taxa de execucao baixa"
    awk -F, -v t="$T24" '{gsub(/\r/,"")} $1>t && $9=="private_controlled" && $8!=""{print $8}' $S \
      | sort -n | awk '{v[NR]=$1} END{if(NR) printf "       faixa: min %s | max %s | n=%d\n", v[1], v[NR], NR}'
    echo "   motivos das nao executadas:"
    awk -F, -v t="$T24" '{gsub(/\r/,"")} $1>t && $9=="private_controlled" && $8==""{print substr($10,1,60)}' $S \
      | sort | uniq -c | sort -rn | head -3 | sed 's/^/     /'
  fi
else
  av "nenhum arquivo de slippage encontrado"
fi

# --- 7. Continuidade --------------------------------------------------------
tt "CONTINUIDADE"
if [ -n "${H:-}" ]; then
  mg=$(awk -F, '{gsub(/\r/,"")} $4=="beat" && $5!=""{if($5+0>m) m=$5+0} END{printf "%.0f", m+0}' $H)
  [ "${mg:-0}" -le 60000 ] && ok "maior intervalo no feed da rede: $((mg/1000))s" \
                           || av "maior intervalo no feed da rede: $((mg/1000))s"
  # TRES grandezas distintas, que nao devem ser confundidas:
  #   gap_ms acima      -> intervalo entre mensagens DENTRO de uma conexao;
  #                        comportamento da rede Hyperliquid.
  #   lacunas em $H     -> ausencia de linhas no heartbeat; ocorre tanto por
  #                        reconexao do WebSocket quanto por parada do servico.
  #   lacunas em $L     -> ausencia de amostras de latencia, que sao HTTP e
  #                        independem do WebSocket; ESTA e a indisponibilidade
  #                        real da coleta.
  # Rotular as lacunas do heartbeat como "parada da coleta" atribuiria ao
  # instrumento o que e comportamento do servico auditado.
  # Sem strftime, que e extensao do gawk e o Ubuntu usa mawk por padrao.
  lat=$(awk -F, '{gsub(/\r/,"")} $1+0>0 {print $1}' $L | sort -n \
        | awk 'NR>1 && $1-p>30 {n++; t+=$1-p} {p=$1} END{printf "%d %.0f", n+0, t+0}')
  nl=${lat% *}; tl=${lat#* }
  [ "$nl" -eq 0 ] && ok "coleta sem interrupcao (fluxo de latencia)" \
                  || av "coleta interrompida: ${nl} vez(es), ${tl} s"

  echo "   lacunas no heartbeat acima de 30 s (reconexao do WebSocket ou parada):"
  awk -F, '{gsub(/\r/,"")} $1+0>0 {print $1}' $H | sort -n \
  | awk 'NR>1 && $1-p>30 {printf "%d %.0f\n", p, $1-p} {p=$1}' \
  | while read -r ts seg; do
      printf "     %s UTC  %s s\n" "$(date -u -d "@$ts" '+%Y-%m-%d %H:%M:%S')" "$seg"
    done
  res=$(awk -F, '{gsub(/\r/,"")} $1+0>0 {print $1}' $H | sort -n \
        | awk 'NR>1 && $1-p>30 {n++; t+=$1-p} {p=$1} END{printf "%d %.0f", n+0, t+0}')
  np=${res% *}; tp=${res#* }
  if [ "$np" -eq 0 ]; then echo "     nenhuma"
  else echo "     total: ${np} lacuna(s), ${tp} s sem batimento"; fi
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
echo "   ultima varredura: $(grep ',sweep,' "$LNEW" | tail -1 | cut -d, -f8 | tr -d '\r')"

# --- 9. Preservação ---------------------------------------------------------
# Copia no mesmo disco nao protege contra perder a instancia. Enquanto nao
# houver destino externo, a verificacao lembra ha quantos dias existe dado
# que so vive aqui — o esquecimento foi o que custou os dados do piloto.
tt "PRESERVACAO"
if grep -q '^Environment=BACKUP_\(PEER\|GIT_REMOTE\)' \
     /etc/systemd/system/hyperliquid-backup.service 2>/dev/null; then
  ok "destino externo de backup configurado"
else
  av "nenhum destino externo: os dados desta janela so existem neste disco"
fi
ult_bk=$(ls -t "$(pwd)/data/backups"/*.tar.gz 2>/dev/null | head -1)
if [ -n "$ult_bk" ]; then
  idade_bk=$(( (AGORA - $(stat -c %Y "$ult_bk")) / 3600 ))
  echo "   ii  copia local mais recente: ha ${idade_bk}h ($(basename "$ult_bk"))"
else
  av "nenhuma copia local em data/backups"
fi

# --- 10. Disco --------------------------------------------------------------
tt "DISCO"
liv=$(df -BM --output=avail "$LOGS" | tail -1 | tr -dc '0-9')
[ "${liv:-0}" -ge 2048 ] && ok "livre: ${liv} MB" || av "livre: ${liv} MB — risco de encher"

# --- Veredito ---------------------------------------------------------------
echo
if [ "$alertas" -eq 0 ]; then
  echo "VEREDITO: APROVADO — nenhum alerta."
else
  echo "VEREDITO: ${alertas} ALERTA(S) — ver linhas marcadas com !!"
fi
exit 0
