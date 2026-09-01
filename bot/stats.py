"""Processamento estatístico — Média, Mediana, Desvio Padrão, P95, P99 (§4.3)."""
import glob
import os

import numpy as np
import pandas as pd

from . import config


def summarize(values: list[float] | np.ndarray) -> dict:
    a = np.asarray(values, dtype=float)
    a = a[~np.isnan(a)]
    if a.size == 0:
        return {}
    return {
        "n": int(a.size),
        "media_ms": round(float(a.mean()), 3),
        "mediana_ms": round(float(np.median(a)), 3),
        "desvio_padrao_ms": round(float(a.std(ddof=1)), 3) if a.size > 1 else 0.0,
        "p95_ms": round(float(np.percentile(a, 95)), 3),
        "p99_ms": round(float(np.percentile(a, 99)), 3),
        "min_ms": round(float(a.min()), 3),
        "max_ms": round(float(a.max()), 3),
    }


def report_latency() -> pd.DataFrame:
    """Consolida todos os CSVs de latência em um relatório por fonte/modo."""
    frames = []
    for path in glob.glob(os.path.join(config.DATA_DIR, "latency_*.csv")):
        frames.append(pd.read_csv(path))
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df["rtt_ms"] = pd.to_numeric(df["rtt_ms"], errors="coerce")
    rows = []
    for (source, mode), g in df.dropna(subset=["rtt_ms"]).groupby(["source", "mode"]):
        rows.append({"source": source, "mode": mode, **summarize(g["rtt_ms"].values)})
    return pd.DataFrame(rows)


def _load(prefix: str) -> pd.DataFrame:
    frames = [pd.read_csv(p) for p in
              glob.glob(os.path.join(config.DATA_DIR, f"{prefix}_*.csv"))]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def report_slippage() -> pd.DataFrame:
    """Estatísticas de desvio percentual de preço por canal (público/privado)."""
    df = _load("slippage")
    if df.empty:
        return df
    df["slippage_pct"] = pd.to_numeric(df["slippage_pct"], errors="coerce")
    df = df.dropna(subset=["slippage_pct"])
    rows = []
    for channel, g in df.groupby(df.get("channel", "public_trades")):
        a = g["slippage_pct"].values
        rows.append({
            "channel": channel, "n": len(a),
            "media_pct": round(float(np.mean(a)), 6),
            "mediana_pct": round(float(np.median(a)), 6),
            "desvio_padrao_pct": round(float(np.std(a, ddof=1)), 6) if len(a) > 1 else 0.0,
            "abs_max_pct": round(float(np.max(np.abs(a))), 6),
        })
    return pd.DataFrame(rows)


def report_uptime() -> dict:
    """% de disponibilidade: beats vs stalls/disconnects do heartbeat."""
    df = _load("heartbeat")
    if df.empty:
        return {}
    counts = df["event"].value_counts().to_dict()
    beats = counts.get("beat", 0)
    stalls = counts.get("stall", 0)
    disconnects = counts.get("disconnect", 0)
    total = beats + stalls
    return {
        "beats": beats, "stalls": stalls, "disconnects": disconnects,
        "uptime_pct": round(beats / total * 100.0, 4) if total else None,
    }


def report_admission() -> pd.DataFrame:
    """Curva de admissão: taxa de aceitação por nível de concorrência."""
    df = _load("latency")
    if df.empty or "http_status" not in df:
        return pd.DataFrame()
    df = df[df["mode"].astype(str).str.startswith("stress_")]
    if df.empty:
        return pd.DataFrame()
    df["ok"] = pd.to_numeric(df["http_status"], errors="coerce") == 200
    rows = []
    for mode, g in df.groupby("mode"):
        n = int(mode.split("_")[1])
        rows.append({"concurrency": n, "enviadas": len(g),
                     "aceitas": int(g["ok"].sum()),
                     "taxa_aceitacao_pct": round(g["ok"].mean() * 100.0, 2)})
    return pd.DataFrame(rows).sort_values("concurrency")


if __name__ == "__main__":
    print(report_latency().to_string(index=False))
