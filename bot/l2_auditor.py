"""Submódulo Auditor L2 Book — transparência do orderbook (Módulo 2).

Mantém o topo do livro (best bid/ask) recebido pelo WebSocket público e,
a cada trade observado no feed, calcula o desvio percentual (slippage)
entre o preço exibido publicamente e o preço executado on-chain.
"""
import asyncio

import ujson
import websockets

from . import config
from .storage import MetricLogger


class L2Auditor:
    def __init__(self, logger: MetricLogger):
        self.logger = logger
        self.best_bid: float | None = None
        self.best_ask: float | None = None

    def _update_book(self, data: dict):
        levels = data.get("levels")
        if levels and len(levels) == 2 and levels[0] and levels[1]:
            self.best_bid = float(levels[0][0]["px"])
            self.best_ask = float(levels[1][0]["px"])

    def public_ref(self) -> tuple[float | None, float | None]:
        """Topo do livro público — referência para o cruzamento com userFills."""
        return self.best_bid, self.best_ask

    def _audit_trade(self, trade: dict):
        px = float(trade["px"])
        side = trade.get("side", "")
        ref = self.best_ask if side == "B" else self.best_bid
        if ref:
            slippage_pct = (px - ref) / ref * 100.0
            self.logger.log(coin=trade.get("coin", config.COIN), side=side,
                            exec_px=px, ref_px=ref,
                            slippage_pct=round(slippage_pct, 6),
                            channel="public_trades")

    async def run(self):
        while True:
            try:
                async with websockets.connect(config.TESTNET_WS_URL, ping_interval=20) as ws:
                    for sub_type in ("l2Book", "trades"):
                        await ws.send(ujson.dumps({
                            "method": "subscribe",
                            "subscription": {"type": sub_type, "coin": config.COIN}}))
                    async for raw in ws:
                        msg = ujson.loads(raw)
                        channel = msg.get("channel")
                        if channel == "l2Book":
                            self._update_book(msg.get("data", {}))
                        elif channel == "trades":
                            for trade in msg.get("data", []):
                                self._audit_trade(trade)
            except Exception as e:
                self.logger.log(coin=config.COIN, side="", exec_px="", ref_px="",
                                slippage_pct="", channel="public_trades", error=str(e))
                await asyncio.sleep(5)
