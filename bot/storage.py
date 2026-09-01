"""Módulo 4 — Estruturação da base de dados e logs (JSON + CSV)."""
import csv
import os
import time
from datetime import datetime, timezone

import ujson

from . import config


def market_window(ts: float | None = None) -> str:
    """Etiqueta a janela de regime de mercado (§4.3, estresse passivo).

    us_market: pregão norte-americano (13:30–20:00 UTC, dias úteis)
    weekend:   sábado/domingo (baixa volatilidade)
    offpeak:   demais horários
    """
    dt = datetime.fromtimestamp(ts or time.time(), tz=timezone.utc)
    if dt.weekday() >= 5:
        return "weekend"
    minutes = dt.hour * 60 + dt.minute
    if 13 * 60 + 30 <= minutes < 20 * 60:
        return "us_market"
    return "offpeak"


class MetricLogger:
    """Grava eventos de telemetria em JSONL (bruto) e CSV (tabular)."""

    def __init__(self, name: str, fields: list[str]):
        os.makedirs(config.DATA_DIR, exist_ok=True)
        stamp = time.strftime("%Y%m%d")
        self.jsonl_path = os.path.join(config.DATA_DIR, f"{name}_{stamp}.jsonl")
        self.csv_path = os.path.join(config.DATA_DIR, f"{name}_{stamp}.csv")
        self.fields = ["ts_utc", "instance", "window"] + fields
        self.beacon = None      # LivenessBeacon opcional (contagem de amostras)
        if not os.path.exists(self.csv_path):
            with open(self.csv_path, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(self.fields)

    def log(self, **data):
        now = time.time()
        row = {"ts_utc": now, "instance": config.INSTANCE_ID,
               "window": market_window(now), **data}
        with open(self.jsonl_path, "a", encoding="utf-8") as f:
            f.write(ujson.dumps(row) + "\n")
        with open(self.csv_path, "a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow([row.get(k, "") for k in self.fields])
        if self.beacon is not None:
            self.beacon.record()
        return row
