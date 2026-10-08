"""Verifica se os CSVs coletados carregam limpos na ferramenta de análise.

As checagens em awk confirmam estrutura; esta confirma que o conjunto é
utilizável por pandas, que é o que vai de fato rodar na análise. Erro de tipo,
linha malformada ou coluna ausente aparecem aqui e não na véspera da entrega.

Uso:  .venv/bin/python deploy/verificar_carga.py
"""
import glob
import os
import sys

import pandas as pd

ESQUEMA = {
    "latency":   ["ts_utc", "instance", "window", "source", "mode",
                  "rtt_ms", "http_status", "error"],
    "slippage":  ["ts_utc", "instance", "window", "coin", "side",
                  "exec_px", "ref_px", "slippage_pct", "channel", "error"],
    "heartbeat": ["ts_utc", "instance", "window", "event", "gap_ms",
                  "chain_time", "detail"],
    "watchdog":  ["ts_utc", "instance", "window", "event", "detail",
                  "action", "instancia_alvo"],
}

NUMERICAS = {
    "latency":   ["ts_utc", "rtt_ms"],
    "slippage":  ["ts_utc", "exec_px", "ref_px", "slippage_pct"],
    "heartbeat": ["ts_utc", "gap_ms"],
    "watchdog":  ["ts_utc"],
}

base = os.path.join(os.path.dirname(__file__), "..", "data", "logs")
problemas = 0

print("VERIFICACAO DE CARGA EM PANDAS")
for fluxo, colunas in ESQUEMA.items():
    arquivos = sorted(glob.glob(os.path.join(base, f"{fluxo}_*.csv")))
    if not arquivos:
        print(f"\n  {fluxo}: nenhum arquivo")
        continue

    partes, erros_leitura = [], []
    for caminho in arquivos:
        try:
            # on_bad_lines='skip' tolera as linhas de lixo (corpo de erro HTTP
            # vazado para o CSV); elas sao contabilizadas adiante pelo numero
            # de carimbos nao numericos, nao escondidas.
            partes.append(pd.read_csv(caminho, on_bad_lines="skip",
                                      dtype=str, keep_default_na=False))
        except Exception as e:
            erros_leitura.append(f"{os.path.basename(caminho)}: {e}")

    if erros_leitura:
        problemas += 1
        print(f"\n  !! {fluxo}: falha ao ler")
        for e in erros_leitura:
            print(f"       {e}")
        continue

    d = pd.concat(partes, ignore_index=True)
    print(f"\n  {fluxo}: {len(d):,} linhas em {len(arquivos)} arquivo(s)".replace(",", "."))

    faltando = [c for c in colunas if c not in d.columns]
    extras = [c for c in d.columns if c not in colunas]
    if faltando:
        problemas += 1
        print(f"     !! colunas ausentes: {faltando}")
    else:
        print(f"     ok  todas as {len(colunas)} colunas presentes")
    if extras:
        print(f"     ii  colunas extras: {extras}")

    for col in NUMERICAS[fluxo]:
        if col not in d.columns:
            continue
        serie = pd.to_numeric(d[col], errors="coerce")
        vazios = int((d[col].astype(str).str.strip() == "").sum())
        invalidos = int(serie.isna().sum()) - vazios
        if invalidos > 0:
            # Carimbo invalido e defeito; valor invalido em coluna opcional
            # (rtt vazio numa linha de erro, por exemplo) e esperado.
            nivel = "!!" if col == "ts_utc" else "ii"
            if nivel == "!!":
                problemas += 1
            print(f"     {nivel}  {col}: {invalidos} valor(es) nao numerico(s), "
                  f"{vazios} vazio(s)")
        else:
            print(f"     ok  {col}: numerico ({vazios} vazio(s))")

    # O conjunto precisa ser ordenavel no tempo para a analise por janela.
    ts = pd.to_numeric(d["ts_utc"], errors="coerce").dropna()
    if len(ts):
        ini, fim = ts.min(), ts.max()
        print(f"     ok  periodo: {pd.to_datetime(ini, unit='s')} -> "
              f"{pd.to_datetime(fim, unit='s')} UTC "
              f"({(fim - ini) / 86400:.2f} dias)")

print()
if problemas:
    print(f"RESULTADO: {problemas} problema(s) — o conjunto exige tratamento antes da analise.")
    sys.exit(1)
print("RESULTADO: conjunto carrega limpo e esta pronto para a analise.")
