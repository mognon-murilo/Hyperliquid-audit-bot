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
import os
from datetime import datetime, timezone

import numpy as np
import pandas as pd

BASE = os.path.join(os.path.dirname(__file__), "..", "data", "logs")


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


def linha(rotulo: str, r: dict, un: str = "ms") -> str:
    if not r:
        return f"    {rotulo:28s} sem amostras"
    return (f"    {rotulo:28s} n={r['n']:>7,}  media={r['media']:>8.1f}  "
            f"mediana={r['mediana']:>8.1f}  dp={r['dp']:>7.1f}  "
            f"p95={r['p95']:>8.1f}  p99={r['p99']:>8.1f}  max={r['max']:>9.1f} {un}"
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
    pc = slp[slp["channel"] == "private_controlled"]
    for nome, lim in [("PRIMEIRA JANELA", slp.ts < CORTE),
                      ("SEGUNDA JANELA", slp.ts >= CORTE)]:
        bloco = pc[lim.reindex(pc.index, fill_value=False)]
        if bloco.empty:
            continue
        com = bloco["pct"].notna().sum()
        print(f"\n  {nome}: {len(bloco)} tentativas | {com} com valor "
              f"({100*com/len(bloco):.1f}%)")
        print(linha("  desvio", resumo(bloco["pct"]), "%"))

# --- 5. Continuidade -------------------------------------------------------- #
secao("5. CONTINUIDADE")
for rot, d in [("coleta (fluxo de latencia)", lat), ("feed da rede (heartbeat)", hbt)]:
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

print()
print("=" * 78)
print(" A curva de admissao vive na instancia de prontidao; rodar este script la.")
print("=" * 78)
