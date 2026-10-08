"""RTT de ordem assinada + execuções próprias (userFills) — TestNet apenas.

Cumpre a definição literal da Eq. 1 (§4.3): tempo entre a assinatura/envio
da ORDEM e a confirmação de sucesso da rede. Usa ordem limitada post-only
(ALO) ~20% abaixo do mercado — nunca executa, não move preço — seguida de
cancelamento imediato.

Habilitado somente se HL_PRIVATE_KEY estiver definida (carteira de TestNet,
sem fundos reais). Sem chave, os demais módulos rodam normalmente.
"""
import asyncio
import time

import ujson
import websockets

from . import config
from .storage import MetricLogger


def master_address() -> str:
    """Conta principal (detentora do saldo). Cai na própria chave se não houver agent."""
    from eth_account import Account
    if config.HL_ACCOUNT_ADDRESS:
        return config.HL_ACCOUNT_ADDRESS.lower()   # a API espera minusculas
    return Account.from_key(config.HL_PRIVATE_KEY).address.lower()


def _make_clients():
    """Cliente no modelo agent: a chave assina, o account_address é o dono do saldo."""
    from eth_account import Account
    from hyperliquid.exchange import Exchange
    from hyperliquid.info import Info

    wallet = Account.from_key(config.HL_PRIVATE_KEY)
    info = Info(config.TESTNET_API_URL, skip_ws=True)
    exchange = Exchange(wallet, config.TESTNET_API_URL,
                        account_address=master_address())
    return wallet, info, exchange


def parse_order_result(res) -> tuple[int | None, str]:
    """Extrai (oid em repouso, mensagem de erro) tolerando respostas malformadas.

    A rede pode devolver 'response' como dict OU como string de erro; sem esta
    normalizacao um erro pontual derrubaria o laco de coleta.
    """
    if not isinstance(res, dict):
        return None, str(res)
    resp = res.get("response")
    if not isinstance(resp, dict):
        return None, str(resp or res)
    statuses = resp.get("data", {}).get("statuses", [])
    if not statuses:
        return None, str(res)
    st = statuses[0]
    if not isinstance(st, dict):
        return None, str(st)
    oid = st.get("resting", {}).get("oid")
    return oid, str(st.get("error", "") or ("" if oid else st))


def _resultado_ok(res) -> tuple[bool, str]:
    """Normaliza a resposta de um cancelamento: (sucesso, mensagem).

    O SDK devolve 'statuses' como lista de strings no cancel e de dicts na
    ordem. Esta função aceita ambos — sem isso, um cancelamento recusado seria
    indistinguível de um bem-sucedido.
    """
    if not isinstance(res, dict):
        return False, str(res)
    if res.get("status") != "ok":
        return False, str(res)
    resp = res.get("response")
    if not isinstance(resp, dict):
        return True, ""
    for st in resp.get("data", {}).get("statuses", []):
        if isinstance(st, dict) and st.get("error"):
            return False, str(st["error"])
        if isinstance(st, str) and st != "success":
            return False, st
    return True, ""


async def cancelar_orfas(info, exchange, logger, loop) -> int:
    """Cancela toda ordem aberta do ativo — drena órfãs de ciclos anteriores.

    Sem esta varredura, um cancelamento que falhe deixa a ordem em repouso
    indefinidamente. O acúmulo esgota o teto de ordens abertas do ativo e, a
    partir daí, a rede recusa TODA ordem nova com 'Too many open orders' —
    inclusive as IOC da execução controlada. A coleta trava sem se recuperar,
    pois uma ordem recusada não devolve oid e portanto nada é cancelado.
    Foi exatamente assim que a janela iniciada em 04/09/2026 parou de produzir
    medições válidas após 7 horas.
    """
    master = master_address()
    try:
        abertas = await loop.run_in_executor(None, lambda: info.open_orders(master))
    except Exception as e:
        logger.log(source="hyperliquid_testnet", mode="sweep",
                   rtt_ms="", http_status="", error=f"listagem falhou: {e}")
        return 0

    alvos = [{"coin": config.COIN, "oid": o["oid"]}
             for o in abertas if o.get("coin") == config.COIN and o.get("oid")]
    if not alvos:
        logger.log(source="hyperliquid_testnet", mode="sweep",
                   rtt_ms="", http_status="ok", error="abertas=0")
        return 0

    # Em lotes, via bulk_cancel: cancelar uma a uma gastaria uma requisição por
    # ordem. Com o livro no teto (1000 ordens) isso leva dezenas de minutos e
    # esgota a cota da conta — que na Hyperliquid é proporcional ao volume
    # negociado — antes de conseguir drenar o acúmulo.
    canceladas = falhas = 0
    detalhe = ""
    for i in range(0, len(alvos), config.ORDER_CANCEL_BATCH):
        lote = alvos[i:i + config.ORDER_CANCEL_BATCH]
        # Espaça TODOS os lotes, inclusive o primeiro: a varredura dispara logo
        # após o laço ter enviado uma ordem, de modo que um lote imediato cai
        # dentro da janela de 10 s do limite do endereço e é sempre recusado.
        await asyncio.sleep(config.ORDER_CANCEL_PACING)
        try:
            res = await loop.run_in_executor(
                None, lambda L=lote: exchange.bulk_cancel(L))
            if isinstance(res, dict) and res.get("status") == "ok":
                for st in res.get("response", {}).get("data", {}).get("statuses", []):
                    if st == "success":
                        canceladas += 1
                    else:
                        falhas += 1
                        detalhe = detalhe or str(st)[:120]
            else:
                falhas += len(lote)
                detalhe = detalhe or str(res)[:120]
        except Exception as e:
            falhas += len(lote)
            detalhe = detalhe or str(e)[:120]

    logger.log(source="hyperliquid_testnet", mode="sweep",
               rtt_ms="", http_status="ok" if not falhas else "err",
               error=f"abertas={len(alvos)} canceladas={canceladas} "
                     f"falhas={falhas} {detalhe}".strip())
    return canceladas


def round_px(px: float) -> float:
    """Preço válido na Hyperliquid: máx. 5 algarismos significativos."""
    from decimal import Decimal
    return float(f"{Decimal(px):.5g}")


def dump_state() -> None:
    """Despeja o estado bruto da conta — diagnostico de saldo/conta unificada."""
    import json
    from hyperliquid.info import Info

    if not config.HL_PRIVATE_KEY and not config.HL_ACCOUNT_ADDRESS:
        print("[X] Defina HL_ACCOUNT_ADDRESS (ou HL_PRIVATE_KEY) antes.")
        return

    master = master_address()
    info = Info(config.TESTNET_API_URL, skip_ws=True)
    print(f"=== Conta consultada: {master} ===\n")

    for label, fn in (("user_state (perps)", lambda: info.user_state(master)),
                      ("spot_user_state", lambda: info.spot_user_state(master)),
                      ("abstraction_state", lambda: info.query_user_abstraction_state(master))):
        print(f"--- {label} ---")
        try:
            print(json.dumps(fn(), indent=2)[:2000])
        except Exception as e:
            print(f"erro: {e}")
        print()


def verify_setup() -> None:
    """Diagnóstico da configuração: chave, agent, saldo e permissão de ordem."""
    from eth_account import Account

    if not config.HL_PRIVATE_KEY:
        print("[X] HL_PRIVATE_KEY nao definida. Configure antes de rodar.")
        return

    n = len(config.HL_PRIVATE_KEY.removeprefix("0x"))
    if n != 64:
        print(f"[X] HL_PRIVATE_KEY tem {n} caracteres hex; a chave privada precisa de 64.")
        if n == 40:
            print("    Voce informou um ENDERECO. Use a chave privada da API wallet.")
        return
    if config.HL_ACCOUNT_ADDRESS:
        m = len(config.HL_ACCOUNT_ADDRESS.removeprefix("0x"))
        if m != 40:
            print(f"[X] HL_ACCOUNT_ADDRESS tem {m} caracteres hex; um endereco precisa de 40.")
            return

    agent = Account.from_key(config.HL_PRIVATE_KEY).address
    master = master_address()
    print(f"[i] Chave assina como : {agent}")
    print(f"[i] Conta principal   : {master}")
    if agent.lower() == master.lower():
        print("    (modo conta unica — sem agent)")
    else:
        print("    (modo agent — a chave nao pode sacar fundos)")

    wallet, info, exchange = _make_clients()

    state = info.user_state(master)
    perp = float(state.get("marginSummary", {}).get("accountValue", 0))

    spot_usdc = 0.0
    try:
        for b in info.spot_user_state(master).get("balances", []):
            if b.get("coin") == "USDC":
                spot_usdc = float(b.get("total", 0))
    except Exception as e:
        print(f"[!] Nao foi possivel ler o saldo spot: {e}")

    colateral = perp + spot_usdc
    print(f"[i] Colateral disponivel: {colateral:.2f} USDC "
          f"(perp {perp:.2f} + spot {spot_usdc:.2f})")
    if colateral <= 0:
        print("[X] Sem saldo de teste. Resgate o faucet em /drip para ESTE endereco.")
        return

    mids = info.all_mids()
    px = round_px(float(mids[config.COIN]) * 0.80)
    print(f"[i] Enviando ordem-teste ALO {config.COIN} 0.01 @ {px} (20% abaixo, nao executa)...")
    res = exchange.order(config.COIN, True, 0.01, px, {"limit": {"tif": "Alo"}})
    print(f"[i] Resposta: {res}")

    oid, erro = parse_order_result(res)
    if oid:
        exchange.cancel(config.COIN, oid)
        print(f"[OK] Ordem {oid} aceita e cancelada. Configuracao VALIDA.")
        return

    print("[X] Ordem nao ficou em repouso.")
    if "margin" in erro.lower() or "insufficient" in erro.lower():
        print("    Causa: margem insuficiente. Mova USDC para a conta de perpetuos")
        print("    na interface da TestNet antes de rodar o bot.")
    elif "agent" in erro.lower() or "signature" in erro.lower():
        print("    Causa: agent nao autorizado nesta rede. Refaca a autorizacao na TestNet.")
    else:
        print(f"    Detalhe da rede: {erro}")


async def order_rtt_loop(logger: MetricLogger):
    """Ordem limitada ALO longe do mercado -> RTT -> cancelamento verificado."""
    if not config.HL_PRIVATE_KEY:
        return
    wallet, info, exchange = _make_clients()
    loop = asyncio.get_running_loop()

    # A execução anterior pode ter deixado o livro entulhado de órfãs; sem
    # limpar antes de começar, a coleta já nasce recusada pelo teto do ativo.
    n = await cancelar_orfas(info, exchange, logger, loop)
    print(f"[orders] varredura inicial: {n} ordem(ns) orfa(s) cancelada(s)")

    ciclo = 0
    while True:
        ciclo += 1
        try:
            mids = await loop.run_in_executor(None, info.all_mids)
            px = round_px(float(mids[config.COIN]) * 0.80)  # 20% abaixo: nunca executa
            sz = 0.01

            t_envio = time.perf_counter()
            result = await loop.run_in_executor(
                None, lambda: exchange.order(
                    config.COIN, True, sz, px,
                    {"limit": {"tif": "Alo"}}))
            t_conf = time.perf_counter()
            rtt = (t_conf - t_envio) * 1000.0

            oid, erro = parse_order_result(result)
            logger.log(source="hyperliquid_testnet", mode="signed_order",
                       rtt_ms=round(rtt, 3),
                       http_status=result.get("status", "err") if isinstance(result, dict) else "err",
                       error=erro)
            # NÃO se cancela aqui. O cancelamento imediato chegaria menos de
            # 10 s após o envio da ordem e seria recusado pelo limite do
            # endereço, deixando a ordem em repouso — exatamente o acúmulo que
            # travou a janela de setembro. A limpeza fica a cargo da varredura
            # em lote abaixo: uma requisição cancela até 100 de uma vez.
        except Exception as e:
            logger.log(source="hyperliquid_testnet", mode="signed_order",
                       rtt_ms="", http_status="", error=str(e))

        # Rede de segurança: ainda que cancelamentos individuais falhem, a
        # varredura periódica drena o livro antes de atingir o teto do ativo.
        if ciclo % config.ORDER_SWEEP_EVERY == 0:
            await cancelar_orfas(info, exchange, logger, loop)

        await asyncio.sleep(config.ORDER_INTERVAL)


async def controlled_fill_loop(logger: MetricLogger, get_public_ref):
    """Execução controlada: ordem IOC que cruza o spread, gerando fill auditável.

    Sem isso o canal privado (userFills) fica vazio, pois as ordens de RTT são
    post-only e nunca executam. Aqui registramos o preço público EXATAMENTE no
    instante do envio — é essa a referência correta para o slippage, e não o
    preço no instante do fill (que já mudou).

    Alterna compra/venda para não acumular posição direcional.
    """
    if not config.HL_PRIVATE_KEY or not config.CONTROLLED_FILL_ENABLED:
        return
    wallet, info, exchange = _make_clients()
    loop = asyncio.get_running_loop()
    comprar = True

    await asyncio.sleep(60)          # deixa o livro público popular primeiro
    while True:
        try:
            bid, ask = get_public_ref()
            if not bid or not ask:
                await asyncio.sleep(30)
                continue

            # Tentativas espaçadas: o laço de RTT envia uma ordem a cada 30 s e
            # cada envio bloqueia os 10 s seguintes no limite do endereço. Uma
            # execução que chegue em instante aleatório cai em janela bloqueada
            # cerca de um terço das vezes — foi o que custou 9 de 24 execuções
            # em 07/10/2026. Repetir após o bloqueio recupera essas amostras.
            # A referência pública é relida a cada tentativa: o preço do envio
            # efetivo é o que vale para o slippage, não o da primeira tentativa.
            res = None
            for tentativa in range(config.CONTROLLED_FILL_RETRIES):
                if tentativa:
                    await asyncio.sleep(config.ORDER_CANCEL_PACING)
                    bid, ask = get_public_ref()
                    if not bid or not ask:
                        continue

                ref = ask if comprar else bid      # preço no instante do ENVIO
                mid = (bid + ask) / 2
                sz = round(config.CONTROLLED_FILL_NOTIONAL / mid, 4)
                # IOC agressiva: 0,5% além do topo garante cruzamento do spread
                px = round_px(ref * (1.005 if comprar else 0.995))

                t0 = time.perf_counter()
                res = await loop.run_in_executor(
                    None, lambda: exchange.order(
                        config.COIN, comprar, sz, px, {"limit": {"tif": "Ioc"}}))
                rtt = (time.perf_counter() - t0) * 1000.0

                # Só vale repetir quando a recusa é de cota; qualquer outro
                # desfecho (executou, ou falhou por outro motivo) é definitivo.
                if "cumulative requests" not in str(res):
                    break

            exec_px = _filled_px(res)
            if exec_px:
                slip = (exec_px - ref) / ref * 100.0
                logger.log(coin=config.COIN, side="B" if comprar else "A",
                           exec_px=exec_px, ref_px=ref,
                           slippage_pct=round(slip, 6),
                           channel="private_controlled")
            else:
                _, erro = parse_order_result(res)
                logger.log(coin=config.COIN, side="B" if comprar else "A",
                           exec_px="", ref_px=ref, slippage_pct="",
                           channel="private_controlled", error=erro or "sem fill")
            comprar = not comprar     # alterna lado, mantém posição neutra
        except Exception as e:
            logger.log(coin=config.COIN, side="", exec_px="", ref_px="",
                       slippage_pct="", channel="private_controlled", error=str(e))
        await asyncio.sleep(config.CONTROLLED_FILL_INTERVAL)


def _filled_px(res) -> float | None:
    """Extrai o preço médio de execução de uma resposta de ordem preenchida."""
    if not isinstance(res, dict):
        return None
    resp = res.get("response")
    if not isinstance(resp, dict):
        return None
    for st in resp.get("data", {}).get("statuses", []):
        if isinstance(st, dict) and "filled" in st:
            try:
                return float(st["filled"]["avgPx"])
            except (KeyError, TypeError, ValueError):
                return None
    return None


async def user_fills_loop(logger: MetricLogger, get_public_ref):
    """Canal PRIVADO userFills: execuções da própria carteira vs feed público.

    get_public_ref() devolve (best_bid, best_ask) mantidos pelo L2Auditor,
    fechando o cruzamento 'WebSocket Público vs Privado' da Tabela 2.
    """
    if not config.HL_PRIVATE_KEY:
        return
    address = master_address()   # fills são da conta principal, não do agent
    while True:
        try:
            async with websockets.connect(config.TESTNET_WS_URL, ping_interval=20) as ws:
                await ws.send(ujson.dumps({
                    "method": "subscribe",
                    "subscription": {"type": "userFills", "user": address}}))
                async for raw in ws:
                    msg = ujson.loads(raw)
                    if msg.get("channel") != "userFills":
                        continue
                    dados = msg.get("data", {})

                    # A assinatura devolve primeiro um SNAPSHOT de execuções
                    # antigas. Compará-las com o livro atual produziria um
                    # slippage fictício (o preço de mercado já mudou desde
                    # então). Só medimos execuções em tempo real.
                    if dados.get("isSnapshot"):
                        logger.log(coin=config.COIN, side="", exec_px="", ref_px="",
                                   slippage_pct="", channel="private_userFills",
                                   error=f"snapshot historico ignorado "
                                         f"({len(dados.get('fills', []))} fills)")
                        continue

                    for fill in dados.get("fills", []):
                        px = float(fill["px"])
                        side = fill.get("side", "")
                        bid, ask = get_public_ref()
                        ref = ask if side == "B" else bid
                        slip = (px - ref) / ref * 100.0 if ref else ""
                        logger.log(coin=fill.get("coin", config.COIN), side=side,
                                   exec_px=px, ref_px=ref or "",
                                   slippage_pct=round(slip, 6) if ref else "",
                                   channel="private_userFills")
        except Exception as e:
            logger.log(coin=config.COIN, side="", exec_px="", ref_px="",
                       slippage_pct="", channel="private_userFills", error=str(e))
            await asyncio.sleep(5)
