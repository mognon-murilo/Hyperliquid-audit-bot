"""Análise dos dados coletados — produz os números da seção de Resultados.

Separa as duas janelas amostrais, aplica o critério de validade declarado na
Subseção 3.5.3 e reporta, para cada métrica, o que a seção de Resultados precisa
afirmar. Somente leitura: não altera nenhum arquivo de coleta.

Uso:
    .venv/bin/python deploy/analisar.py                 # ambas as janelas
    .venv/bin/python deploy/analisar.py --corte 2026-10-06
"""
import argparse
import glob
import math
import os
from datetime import datetime, timezone

import numpy as np
import pandas as pd

# O diretorio e sobreponivel porque, encerrada a coleta, os registros sao
# congelados num diretorio datado e data/logs volta a nascer vazio.
BASE = os.environ.get("LOGS_DIR") or os.path.join(
    os.path.dirname(__file__), "..", "data", "logs")


def epoch(data_iso: str) -> float:
    return datetime.strptime(data_iso, "%Y-%m-%d").replace(
        tzinfo=timezone.utc).timestamp()


def carregar(prefixo: str) -> pd.DataFrame:
    arqs = sorted(glob.glob(os.path.join(BASE, f"{prefixo}_*.csv")))
    if not arqs:
        return pd.DataFrame()
    partes = [pd.read_csv(a, on_bad_lines="skip", dtype=str,
                          keep_default_na=False) for a in arqs]
    d = pd.concat(partes, ignore_index=True)
    # Criterio da Subsecao 3.5.3: carimbo nao numerico e registro descartado.
    d["ts"] = pd.to_numeric(d["ts_utc"], errors="coerce")
    return d.dropna(subset=["ts"]).reset_index(drop=True)


def resumo(serie: pd.Series) -> dict:
    v = serie.dropna().to_numpy(dtype=float)
    if v.size == 0:
        return {}
    return {
        "n": int(v.size),
        "media": float(np.mean(v)),
        "mediana": float(np.median(v)),
        "dp": float(np.std(v, ddof=1)) if v.size > 1 else 0.0,
        "p95": float(np.percentile(v, 95)),
        "p99": float(np.percentile(v, 99)),
        "min": float(np.min(v)),
        "max": float(np.max(v)),
    }


def postos_medios(v: np.ndarray):
    """Postos com media nos empates, mais a contagem de cada grupo de iguais.

    A contagem volta junto porque a correcao de empates do teste precisa dela
    e recalcula-la custaria uma segunda ordenacao.
    """
    ordem = np.argsort(v, kind="mergesort")
    ordenado = v[ordem]
    n = v.size
    inicio = np.flatnonzero(np.r_[True, ordenado[1:] != ordenado[:-1]])
    fim = np.r_[inicio[1:], n]
    media = (inicio + fim - 1) / 2.0 + 1.0
    r = np.empty(n, dtype=float)
    r[ordem] = np.repeat(media, fim - inicio)
    return r, (fim - inicio)


def mann_whitney(a, b) -> dict:
    """Teste de Mann-Whitney declarado na Subsecao 3.5.3.

    Aproximacao normal com correcao de empates. Para as dezenas de milhares
    de amostras desta coleta ela e indistinguivel do calculo exato, e evita
    acrescentar dependencia ao ambiente das instancias, onde instalar pacote
    novo significa mexer numa VM que esta coletando.

    Devolve, alem de U e p, os dois tamanhos de efeito usuais: a probabilidade
    de superioridade A --- chance de uma amostra de 'a' exceder uma de 'b' ---
    e a correlacao bisserial de postos r = 2A - 1. Reportar efeito e
    obrigatorio aqui: com n grande, p fica minusculo mesmo para diferencas
    irrelevantes na pratica.
    """
    a = np.asarray(a, dtype=float); b = np.asarray(b, dtype=float)
    a = a[np.isfinite(a)]; b = b[np.isfinite(b)]
    n1, n2 = a.size, b.size
    if n1 < 2 or n2 < 2:
        return {}
    todos = np.concatenate([a, b])
    postos, cont = postos_medios(todos)
    u1 = postos[:n1].sum() - n1 * (n1 + 1) / 2.0
    n = n1 + n2
    corr = float(((cont.astype(float) ** 3) - cont).sum())
    var = n1 * n2 / 12.0 * ((n + 1) - corr / (n * (n - 1.0)))
    if var <= 0:
        return {}
    # Correcao de continuidade, como no padrao do scipy: aproximar uma
    # estatistica discreta por uma curva continua sem ela infla a
    # significancia, efeito que so e desprezivel quando n e grande.
    desvio = u1 - n1 * n2 / 2.0
    z = (desvio - math.copysign(0.5, desvio)) / math.sqrt(var) if desvio else 0.0
    p = math.erfc(abs(z) / math.sqrt(2.0))          # bilateral
    sup = u1 / (n1 * n2)
    return {"n1": n1, "n2": n2, "U": u1, "z": z, "p": p,
            "A": sup, "r": 2 * sup - 1}


def linha_teste(rotulo: str, t: dict) -> str:
    if not t:
        # Ocorre com menos de duas amostras de um dos lados ou com serie
        # constante: nos dois casos a variancia e nula e o teste nao existe.
        return f"    {rotulo:44s} nao aplicavel (n<2 ou serie constante)"
    p = "<1e-12" if t["p"] < 1e-12 else f"{t['p']:.3g}"
    sig = "sim" if t["p"] < 0.05 else "NAO"
    return (f"    {rotulo:44s} n={t['n1']:>7,}/{t['n2']:<7,} "
            f"z={t['z']:>9.2f}  p={p:>8s}  signif(5%)={sig:>3s}  "
            f"A={t['A']:.3f}  r={t['r']:+.3f}").replace(",", ".")


def pareado_por_minuto(d1: pd.DataFrame, d2: pd.DataFrame):
    """Restringe as duas series aos minutos em que ambas produziram amostra.

    Operacionaliza a exigencia da Subsecao 3.5.3 de comparar so janelas
    pareadas: sem isso, um trecho em que apenas um dos lados coletou entraria
    na comparacao como se fosse condicao simultanea.
    """
    m1 = (d1.ts // 60).astype("int64")
    m2 = (d2.ts // 60).astype("int64")
    comuns = np.intersect1d(m1.unique(), m2.unique())
    return (d1[m1.isin(comuns)], d2[m2.isin(comuns)], comuns.size)


def linha(rotulo: str, r: dict, un: str = "ms") -> str:
    if not r:
        return f"    {rotulo:28s} sem amostras"
    # Uma casa decimal serve para milissegundos e destroi o desvio de preco,
    # cuja distribuicao inteira cabe entre -0,12% e +0,24%: impressa com uma
    # casa, ela sai como uma coluna de zeros.
    c = 4 if un == "%" else 1
    return (f"    {rotulo:28s} n={r['n']:>7,}  media={r['media']:>8.{c}f}  "
            f"mediana={r['mediana']:>8.{c}f}  dp={r['dp']:>7.{c}f}  "
            f"p95={r['p95']:>8.{c}f}  p99={r['p99']:>8.{c}f}  max={r['max']:>9.{c}f} {un}"
            ).replace(",", ".")


def secao(t: str) -> None:
    print()
    print("=" * 78)
    print(f" {t}")
    print("=" * 78)


# --------------------------------------------------------------------------- #
ap = argparse.ArgumentParser()
ap.add_argument("--corte", default="2026-10-06",
                help="data UTC que separa a primeira da segunda janela")
args = ap.parse_args()
CORTE = epoch(args.corte)

lat = carregar("latency")
slp = carregar("slippage")
hbt = carregar("heartbeat")

if lat.empty:
    raise SystemExit("nenhum dado de latencia encontrado")

lat["rtt"] = pd.to_numeric(lat["rtt_ms"], errors="coerce")
# Criterio de validade: campo de erro vazio E estado de retorno bem-sucedido.
lat["valida"] = (lat["error"].str.strip() == "") & \
                (lat["http_status"].str.strip().isin(["200", "ok"]))

janelas = {"PRIMEIRA JANELA": lat[lat.ts < CORTE],
           "SEGUNDA JANELA": lat[lat.ts >= CORTE]}

# --- 1. Inventário e exclusões --------------------------------------------- #
secao("1. INVENTARIO E EXCLUSOES")
for nome, d in janelas.items():
    if d.empty:
        print(f"\n  {nome}: vazia")
        continue
    ini = datetime.fromtimestamp(d.ts.min(), timezone.utc)
    fim = datetime.fromtimestamp(d.ts.max(), timezone.utc)
    dias = (d.ts.max() - d.ts.min()) / 86400
    print(f"\n  {nome}  {ini:%d/%m %H:%M} -> {fim:%d/%m %H:%M} UTC  ({dias:.2f} dias)")
    for modo in ["passive", "signed_order"]:
        m = d[d["mode"] == modo]
        if m.empty:
            continue
        ok = int(m["valida"].sum())
        print(f"    {modo:14s} {len(m):>7,} registros | {ok:>7,} validos | "
              f"{len(m)-ok:>6,} excluidos ({100*(len(m)-ok)/len(m):.2f}%)"
              .replace(",", "."))
    err = d[(d["mode"] == "signed_order") & (~d["valida"])]["error"]
    if len(err):
        print("    motivos de exclusao mais frequentes:")
        for motivo, n in err.str.slice(0, 48).value_counts().head(3).items():
            print(f"      {n:>6,}  {motivo or '(vazio)'}".replace(",", "."))

# --- 2. Latência por fluxo -------------------------------------------------- #
secao("2. LATENCIA POR FLUXO E JANELA DE MERCADO")
for nome, d in janelas.items():
    if d.empty:
        continue
    print(f"\n  {nome}")
    v = d[d["valida"]]
    for rot, sel in [
        ("leitura Hyperliquid", (v["mode"] == "passive") & (v["source"] == "hyperliquid_testnet")),
        ("leitura Binance", (v["mode"] == "passive") & (v["source"] == "binance")),
        ("ordem assinada", v["mode"] == "signed_order"),
    ]:
        print(linha(rot, resumo(v[sel]["rtt"])))
    print("    por janela de mercado (leitura Hyperliquid):")
    hl = v[(v["mode"] == "passive") & (v["source"] == "hyperliquid_testnet")]
    for jm in ["offpeak", "us_market", "weekend"]:
        print(linha(f"  {jm}", resumo(hl[hl["window"] == jm]["rtt"])))

# --- 3. Custo do consenso --------------------------------------------------- #
secao("3. CUSTO DO CONSENSO (pares casados, +/- 15 s)")
print("""
  Para cada ordem assinada valida, toma-se a mediana das leituras validas da
  Hyperliquid na vizinhanca de 15 s e calcula-se a diferenca. So ha pareamento
  dentro da mesma janela: nenhuma subtracao cruza as duas series.
""")
for nome, d in janelas.items():
    v = d[d["valida"]]
    ordens = v[v["mode"] == "signed_order"][["ts", "rtt"]].dropna()
    leituras = v[(v["mode"] == "passive") &
                 (v["source"] == "hyperliquid_testnet")][["ts", "rtt"]].dropna()
    if len(ordens) < 10 or leituras.empty:
        print(f"  {nome}: amostras insuficientes ({len(ordens)} ordens validas)")
        continue
    lt = leituras.sort_values("ts")
    ts_l, rtt_l = lt.ts.to_numpy(), lt.rtt.to_numpy()
    difs = []
    for t, r in zip(ordens.ts.to_numpy(), ordens.rtt.to_numpy()):
        i, j = np.searchsorted(ts_l, [t - 15, t + 15])
        if j > i:
            difs.append(r - float(np.median(rtt_l[i:j])))
    print(f"  {nome}: {len(difs):,} pares casados".replace(",", "."))
    print(linha("  custo do consenso", resumo(pd.Series(difs))))

# --- 4. Desvio de preço ----------------------------------------------------- #
secao("4. DESVIO DE PRECO SOBRE EXECUCOES PROPRIAS")
if not slp.empty:
    slp["pct"] = pd.to_numeric(slp["slippage_pct"], errors="coerce")
    pc = slp[slp["channel"] == "private_controlled"].copy()
    # O campo bruto e assinado pela direcao do preco, nao pelo prejuizo:
    # numa venda, executar ABAIXO da referencia custa dinheiro e aparece
    # negativo. Sem converter, a pior execucao da coleta entra como MINIMO
    # da distribuicao e a media quase se anula por cancelamento entre os
    # dois lados.
    pc["custo"] = np.where(pc["side"] == "B", pc["pct"], -pc["pct"])
    for nome, lim in [("PRIMEIRA JANELA", slp.ts < CORTE),
                      ("SEGUNDA JANELA", slp.ts >= CORTE)]:
        bloco = pc[lim.reindex(pc.index, fill_value=False)]
        if bloco.empty:
            continue
        com = bloco["custo"].notna().sum()
        print(f"\n  {nome}: {len(bloco)} tentativas | {com} com valor "
              f"({100*com/len(bloco):.1f}%)")
        print(linha("  custo de execucao", resumo(bloco["custo"]), "%"))
        print(linha("  desvio bruto (sem sinal)", resumo(bloco["pct"]), "%"))

# --- 5. Continuidade -------------------------------------------------------- #
secao("5. CONTINUIDADE")
# So o fluxo passivo: na instancia de prontidao o unico dado de latencia vem
# do ensaio, que roda duas vezes ao dia por projeto, e medir "lacunas" nele
# reportaria o intervalo entre execucoes como indisponibilidade.
passivo = lat[lat["mode"] == "passive"]
for rot, d in [("coleta (fluxo de latencia)", passivo), ("feed da rede (heartbeat)", hbt)]:
    if d.empty:
        continue
    print(f"\n  {rot}")
    for nome, lim in [("PRIMEIRA JANELA", d.ts < CORTE), ("SEGUNDA JANELA", d.ts >= CORTE)]:
        t = np.sort(d[lim].ts.to_numpy())
        if t.size < 2:
            continue
        gaps = np.diff(t)
        g = gaps[gaps > 30]
        total = t[-1] - t[0]
        print(f"    {nome:16s} {len(g):>3} lacuna(s) >30s, {g.sum():>6.0f} s, "
              f"continuidade {100*(1-g.sum()/total):.4f}%")

# A contagem de lacunas diz quantas vezes o canal caiu; o campo de detalhe diz
# por que. E essa diferenca que separa degradacao da rede auditada de
# interferencia do proprio coletor, que emite do mesmo endereco de origem.
if not hbt.empty and "event" in hbt.columns:
    print()
    print("  eventos do feed por janela")
    for nome, lim in [("PRIMEIRA JANELA", hbt.ts < CORTE),
                      ("SEGUNDA JANELA", hbt.ts >= CORTE)]:
        d = hbt[lim]
        if d.empty:
            continue
        c = d["event"].value_counts()
        print(f"    {nome:16s} " + "  ".join(
            f"{k}={v:,}".replace(",", ".") for k, v in c.items()))

    des = hbt[hbt["event"] == "disconnect"].copy()
    print()
    print("  motivos de desconexao (ate o primeiro ponto-e-virgula do detalhe)")
    if des.empty:
        print("    nenhuma desconexao registrada")
    else:
        des["motivo"] = (des["detail"].astype(str)
                         .str.split(";").str[0].str.slice(0, 62))
        des["j"] = np.where(des.ts < CORTE, "p", "s")
        tab = des.pivot_table(index="motivo", columns="j", values="ts",
                              aggfunc="count", fill_value=0)
        for c in ("p", "s"):
            if c not in tab.columns:
                tab[c] = 0
        tab = tab.sort_values("s", ascending=False)
        print(f"    {'1a jan':>7} {'2a jan':>7}   motivo")
        for motivo, row in tab.iterrows():
            print(f"    {int(row['p']):>7} {int(row['s']):>7}   {motivo}")
        print(f"    {int(tab['p'].sum()):>7} {int(tab['s'].sum()):>7}   TOTAL")

# --- 6. Testes de hipótese -------------------------------------------------- #
secao("6. TESTES DE MANN-WHITNEY (Subsecao 3.5.3)")
print("""
  Bilateral, nivel de 5%, com correcao de empates. A = probabilidade de
  superioridade (0,5 = nenhuma diferenca); r = correlacao bisserial de postos.
  Com n desta ordem, p minusculo e esperado ate para diferenca sem importancia
  pratica --- quem responde "importa?" e o tamanho de efeito, nao o p.
""")
for nome, d in janelas.items():
    if d.empty:
        continue
    print(f"\n  {nome}")
    v = d[d["valida"]]
    hl = v[(v["mode"] == "passive") & (v["source"] == "hyperliquid_testnet")]
    bn = v[(v["mode"] == "passive") & (v["source"] == "binance")]

    if not hl.empty and not bn.empty:
        hlp, bnp, nmin = pareado_por_minuto(hl, bn)
        print(f"    janelas pareadas: {nmin:,} minutos com amostra dos dois lados"
              .replace(",", "."))
        print(linha_teste("Hyperliquid vs. Binance (pareado)",
                          mann_whitney(hlp["rtt"], bnp["rtt"])))
    else:
        print("    Hyperliquid vs. Binance: um dos lados sem amostras")

    for x, y in [("offpeak", "us_market"), ("offpeak", "weekend"),
                 ("us_market", "weekend")]:
        print(linha_teste(f"{x} vs. {y} (leitura Hyperliquid)",
                          mann_whitney(hl[hl["window"] == x]["rtt"],
                                       hl[hl["window"] == y]["rtt"])))

# Entre as duas janelas amostrais: a verificacao de robustez anunciada na
# Subsecao 3.1 --- os valores da segunda janela se sustentam no outro periodo?
# Aqui se compara, nao se funde: as series continuam separadas em todo o resto.
p1, p2 = janelas["PRIMEIRA JANELA"], janelas["SEGUNDA JANELA"]
if not p1.empty and not p2.empty:
    print("\n  ENTRE AS DUAS JANELAS AMOSTRAIS")
    for rot, src in [("leitura Hyperliquid", "hyperliquid_testnet"),
                     ("leitura Binance", "binance")]:
        a, b = (d[d["valida"] & (d["mode"] == "passive") &
                  (d["source"] == src)]["rtt"] for d in (p1, p2))
        print(linha_teste(f"1a vs. 2a janela ({rot})", mann_whitney(a, b)))

# --- 6b. Percentis para o grafico ------------------------------------------- #
# A distribuicao acumulada e o unico formato que mostra de uma vez a mediana
# menor, o corpo mais largo e a cauda mais leve. Meio milhao de pontos nao
# cabe num grafico vetorial, entao exporta-se a curva por percentis, que a
# reproduz fielmente com algumas dezenas de pares.
secao("6b. PERCENTIS DA LATENCIA DE LEITURA (coordenadas para pgfplots)")
PCT = [0.5, 1, 2, 5, 10, 20, 30, 40, 50, 60, 70, 80,
       90, 95, 97, 98, 99, 99.5, 99.9]
for nome, d in janelas.items():
    if d.empty:
        continue
    v = d[d["valida"] & (d["mode"] == "passive")]
    for rot, src in [("hyperliquid", "hyperliquid_testnet"), ("binance", "binance")]:
        serie = v[v["source"] == src]["rtt"].dropna()
        if serie.empty:
            continue
        print()
        print(f"  {nome} / {rot}  (n={len(serie):,})".replace(",", "."))
        pares = [f"({np.percentile(serie, p):.1f},{p})" for p in PCT]
        for i in range(0, len(pares), 5):
            print("    " + " ".join(pares[i:i + 5]))

# --- 7. Curva de admissao --------------------------------------------------- #
secao("7. CURVA DE ADMISSAO DO ENDPOINT PUBLICO")
est = lat[lat["mode"].astype(str).str.startswith("stress_")].copy()
adm = lat[lat["mode"].astype(str).str.startswith("admission_")]
if est.empty:
    print()
    print("  Sem amostras de estresse nesta instancia. Por isolamento de")
    print("  endereco o ensaio roda na de prontidao; execute este script la.")
else:
    est["nivel"] = est["mode"].str.split("_").str[1].astype(int)
    cod = pd.to_numeric(est["http_status"], errors="coerce")
    est["ok"] = cod == 200
    est["h429"] = cod == 429
    nsweep = (adm["mode"].str.split("_").str[1].astype(int).value_counts()
              if not adm.empty else pd.Series(dtype="int64"))
    print()
    print(f"  {'nivel':>6} {'varred.':>8} {'enviadas':>9} {'aceitas':>8} "
          f"{'taxa':>8} {'HTTP 429':>9} {'outros':>7}   RTT das aceitas")
    for n, g in est.groupby("nivel"):
        env = len(g); ac = int(g["ok"].sum()); r4 = int(g["h429"].sum())
        r = resumo(g.loc[g["ok"], "rtt"])
        cauda = (f"mediana={r['mediana']:7.1f}  p95={r['p95']:7.1f}  "
                 f"max={r['max']:8.1f} ms" if r else "sem aceitas")
        print(f"  {n:>6} {int(nsweep.get(n, 0)):>8} {env:>9,} {ac:>8,} "
              f"{100*ac/env:>7.2f}% {r4:>9,} {env-ac-r4:>7,}   {cauda}"
              .replace(",", "."))

    # Duracao de cada rajada e quantas admissoes ela obteve. A distincao
    # importa: uma politica proporcional admitiria sempre a mesma fracao,
    # ao passo que um balde de fichas admite um numero quase fixo por
    # rajada, e a taxa cai apenas porque o denominador cresce. Rajadas mais
    # longas, nesse caso, recebem mais admissoes, e a inclinacao da relacao
    # e a propria taxa de recarga do balde.
    # A duracao da rajada NAO sai do carimbo de horario: ele e gravado depois
    # do gather, quando o laco percorre resultados ja prontos, e mede a
    # escrita no arquivo. Como todas as requisicoes partem juntas, o maior
    # RTT aceito marca o instante da ultima admissao, e e esse o relogio.
    e = est.sort_values(["nivel", "ts"])
    d = e.groupby("nivel")["ts"].diff()
    e = e.assign(varredura=(d.isna() | (d > 3600)).cumsum())
    g = e[e["ok"]].groupby(["nivel", "varredura"])
    por = g.agg(dur=("rtt", "max"), ac=("ok", "sum"))
    por["dur"] = por["dur"] / 1000.0
    print()
    print("  Rajada a rajada --- politica proporcional ou balde de fichas?")
    print("  (duracao = maior RTT aceito da rajada = instante da ultima admissao)")
    print()
    print(f"  {'nivel':>6} {'duracao mediana':>16} {'admissoes/rajada':>18} "
          f"{'admissoes/s':>13}")
    for n, b in por.groupby(level="nivel"):
        t, a = b["dur"].median(), b["ac"].median()
        print(f"  {n:>6} {t:>15.2f}s {a:>18.1f} "
              f"{(a / t if t else float('nan')):>13.1f}")

    # O metodo preve duas execucoes diarias em horarios distintos justamente
    # para verificar se o limiar de admissao varia com a janela de mercado.
    tab = est.pivot_table(index="nivel", columns="window", values="ok",
                          aggfunc="mean") * 100.0
    cols = list(tab.columns)
    print()
    print("  Taxa de aceitacao por janela de mercado")
    print()
    print(f"  {'nivel':>6}  " + "  ".join(f"{c:>12}" for c in cols))
    for n, row in tab.iterrows():
        print(f"  {n:>6}  " + "  ".join(
            f"{row[c]:>11.2f}%" if pd.notna(row[c]) else f"{'--':>12}"
            for c in cols))

print()
print("=" * 78)
