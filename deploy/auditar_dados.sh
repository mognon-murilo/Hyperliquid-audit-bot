#!/usr/bin/env bash
# Auditoria profunda do conjunto coletado — SOMENTE LEITURA.
#
# Diferente de checar_saude.sh, que olha a última hora para dizer se a coleta
# está de pé AGORA, esta varre o arquivo INTEIRO em busca de defeitos que só
# aparecem no conjunto: modos ausentes, linhas malformadas, carimbos repetidos
# ou fora de ordem, valores absurdos escondidos na cauda, e classificação de
# janela de mercado incoerente com o horário UTC.
#
# Rodar antes de congelar os dados e começar a análise.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
LOGS="$(pwd)/data/logs"
cd "$LOGS" || exit 1
problemas=0
av() { echo "   !! $*"; problemas=$((problemas+1)); }
ok() { echo "   ok  $*"; }
tt() { echo; echo "=== $* ==="; }

# Remove CR e descarta cabeçalhos repetidos (um por arquivo).
SEM_CAB='{gsub(/\r/,"")} $1=="ts_utc" {next}'

echo "AUDITORIA DO CONJUNTO — $(date -u '+%Y-%m-%d %H:%M UTC')"

# --- 1. Inventário ----------------------------------------------------------
tt "INVENTARIO"
for p in latency slippage heartbeat watchdog; do
  f=$(ls -1 ${p}_*.csv 2>/dev/null | wc -l)
  [ "$f" -eq 0 ] && { av "$p: nenhum arquivo"; continue; }
  # O filtro $1+0>0 descarta linhas de lixo (corpo de erro HTTP vazado para o
  # CSV). Sem ele, uma linha invalida zera o minimo e a data de inicio sai errada.
  res=$(awk -F, "$SEM_CAB"' $1+0>0 {n++; if(!min || $1+0<min) min=$1+0; if($1+0>max) max=$1+0}
                            END{printf "%d %d %d", n+0, min+0, max+0}' ${p}_*.csv)
  set -- $res
  printf "   %-10s %2d arq | %9d linhas | %s -> %s | %.2f dias\n" \
    "$p" "$f" "$1" \
    "$(date -u -d "@$2" '+%d/%m %H:%M')" "$(date -u -d "@$3" '+%d/%m %H:%M')" \
    "$(awk -v a="$2" -v b="$3" 'BEGIN{printf "%.2f", (b-a)/86400}')"
done

# --- 2. Modos presentes — revela métrica planejada e não coletada -----------
tt "MODOS NO FLUXO DE LATENCIA"
awk -F, "$SEM_CAB {print \$5}" latency_*.csv | sort | uniq -c | sort -rn | sed 's/^/   /'
# A cobranca do ensaio de estresse depende do papel da instancia. A carga e
# aplicada de proposito a partir da reserva, pois o limite de taxa incide por
# endereco de origem e gerar carga no host que coleta degradaria as leituras
# passivas simultaneas. Ausencia de amostras de estresse NA PRIMARIA e,
# portanto, o comportamento correto — cobra-la ali seria falso positivo.
tem_estresse=$(awk -F, "$SEM_CAB \$5 ~ /^stress_|^admission_/ {n++} END{print n+0}" latency_*.csv)
coleta=$(awk -F, "$SEM_CAB \$5==\"passive\" {n++} END{print n+0}" latency_*.csv)

if [ "$tem_estresse" -gt 0 ]; then
  ok "ensaio de estresse presente: ${tem_estresse} amostra(s)"
elif [ "$coleta" -gt 1000 ]; then
  ok "sem amostras de estresse — esperado nesta instancia, que executa a coleta"
  echo "       (o ensaio roda na reserva; conferir la com o mesmo script)"
else
  av "NENHUMA amostra de estresse (stress_/admission_) e esta instancia nao"
  av "   coleta — a curva de admissao prevista no metodo nao foi executada"
fi

# --- 3. Linhas malformadas --------------------------------------------------
tt "INTEGRIDADE ESTRUTURAL"
for par in "latency 8" "slippage 10" "heartbeat 7" "watchdog 7"; do
  p=${par% *}; nf=${par#* }
  ls ${p}_*.csv >/dev/null 2>&1 || continue
  # Campos a mais sao esperados quando o erro contem virgula (texto citado).
  mal=$(awk -F, "$SEM_CAB NF < $nf {n++} END{print n+0}" ${p}_*.csv)
  [ "$mal" -eq 0 ] && ok "$p: nenhuma linha com campos faltando" \
                   || av "$p: $mal linha(s) com menos de $nf campos"
  cab=$(awk -F, '{gsub(/\r/,"")} $1=="ts_utc"{n++} END{print n+0}' ${p}_*.csv)
  arq=$(ls -1 ${p}_*.csv | wc -l)
  [ "$cab" -eq "$arq" ] && ok "$p: $cab cabecalho(s) para $arq arquivo(s)" \
                        || av "$p: $cab cabecalhos para $arq arquivos — repeticao no meio"
  nn=$(awk -F, "$SEM_CAB \$1+0<=0 {n++} END{print n+0}" ${p}_*.csv)
  [ "$nn" -eq 0 ] && ok "$p: todos os carimbos numericos" \
                  || av "$p: $nn linha(s) com carimbo invalido (lixo de resposta HTTP?)"
done

# --- 4. Carimbos: duplicatas e ordem ---------------------------------------
tt "CARIMBOS"
dup=$(awk -F, "$SEM_CAB {print \$1}" latency_*.csv | sort -n | uniq -d | wc -l)
[ "$dup" -eq 0 ] && ok "nenhum carimbo duplicado em latency" \
                 || echo "   ii  $dup carimbo(s) repetido(s) — normal: fluxos concorrentes"
reg=$(awk -F, "$SEM_CAB {print \$1}" latency_*.csv \
      | awk 'NR>1 && $1<p {n++} {p=$1} END{print n+0}')
[ "$reg" -eq 0 ] && ok "carimbos monotonicos dentro de cada arquivo" \
                 || echo "   ii  $reg retrocesso(s) — esperado entre fluxos concorrentes"

# --- 5. Instâncias ----------------------------------------------------------
tt "INSTANCIAS"
awk -F, "$SEM_CAB {print \$2}" latency_*.csv | sort | uniq -c | sed 's/^/   /'

# --- 6. Janela de mercado: coerente com a hora UTC? ------------------------
# Horario regular de NYSE: 9h30-16h ET = 13h30-20h UTC no horario de verao.
# Amostras us_market fora dessa faixa indicam erro de fuso na classificacao.
tt "JANELA DE MERCADO x HORA UTC"
awk -F, "$SEM_CAB {print \$3}" latency_*.csv | sort | uniq -c | sed 's/^/   /'
echo "   distribuicao horaria das amostras us_market (hora UTC: contagem):"
awk -F, "$SEM_CAB \$3==\"us_market\" {h=int((\$1%86400)/3600); c[h]++}
         END{for(i=0;i<24;i++) if(c[i]) printf \"     %02dh: %d\n\", i, c[i]}" latency_*.csv
fora=$(awk -F, "$SEM_CAB \$3==\"us_market\" {h=int((\$1%86400)/3600); if(h<13||h>20) n++}
               END{print n+0}" latency_*.csv)
[ "$fora" -eq 0 ] && ok "nenhuma amostra us_market fora de 13h-20h UTC" \
                  || av "$fora amostra(s) us_market fora de 13h-20h UTC — verificar fuso"

# --- 7. Cauda dos valores de RTT -------------------------------------------
tt "RTT: CAUDA E EXTREMOS"
perc() {   # $1=modo $2=fonte
  awk -F, "$SEM_CAB \$5==\"$1\" && (\$4==\"$2\"||\"$2\"==\"\") && \$6!=\"\" {print \$6}" latency_*.csv \
  | sort -n | awk '{v[NR]=$1} END{
      if(!NR){print "       sem amostras"; exit}
      printf "       n=%d  min=%.1f  p50=%.1f  p99=%.1f  max=%.1f\n",
             NR, v[1], v[int(NR*0.5)+1], v[int(NR*0.99)+1], v[NR]}'
}
echo "   leitura Hyperliquid:"; perc passive hyperliquid_testnet
echo "   leitura Binance:";     perc passive binance
echo "   ordem assinada:";      perc signed_order ""
zero=$(awk -F, "$SEM_CAB \$6!=\"\" && \$6+0<=0 {n++} END{print n+0}" latency_*.csv)
[ "$zero" -eq 0 ] && ok "nenhum RTT nulo ou negativo" || av "$zero RTT nulo/negativo"

# --- 8. Slippage: extremos e sinal -----------------------------------------
tt "SLIPPAGE: DISTRIBUICAO COMPLETA"
awk -F, "$SEM_CAB \$9==\"private_controlled\" && \$8!=\"\" {print \$8}" slippage_*.csv \
| sort -n | awk '{v[NR]=$1; s+=$1} END{
    if(!NR){print "       sem amostras"; exit}
    printf "       n=%d  min=%.4f%%  p50=%.4f%%  max=%.4f%%  media=%.4f%%\n",
           NR, v[1], v[int(NR*0.5)+1], v[NR], s/NR}'
abs=$(awk -F, "$SEM_CAB \$9==\"private_controlled\" && \$8!=\"\" && (\$8>1||\$8<-1) {n++}
              END{print n+0}" slippage_*.csv)
[ "$abs" -eq 0 ] && ok "nenhum slippage acima de 1% em modulo" \
                 || av "$abs medicao(oes) com slippage acima de 1% — investigar"

# --- Veredito ---------------------------------------------------------------
echo
[ "$problemas" -eq 0 ] && echo "AUDITORIA: nenhum problema estrutural encontrado." \
                       || echo "AUDITORIA: ${problemas} ponto(s) a tratar — ver linhas com !!"
exit 0
