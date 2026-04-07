# paper_broker.py
import time
from config import SLIPPAGE_BUY_PERCENT, SLIPPAGE_SELL_PERCENT, FEE_RATE, PAPER_START_BALANCE_KRW, ENTRY_PROTECTION_SECONDS
from utils import now_str

class PaperBroker:
    def __init__(self):
        self.position = None
        self.start_balance_krw = float(PAPER_START_BALANCE_KRW)

    def has_position(self):
        return self.position is not None and not self.position.get("closed", False)

    def buy(self, market, price, amount, **kwargs):
        if self.has_position():
            print(f"[BROKER_BUY] ok=False | market={market} | reason=Already in position")
            return {"ok": False, "msg": "Already in position"}
        slippage = SLIPPAGE_BUY_PERCENT / 100
        actual_entry_price = price * (1 + slippage)
        qty = amount / actual_entry_price
        fee_krw = amount * FEE_RATE / 100
        spent_krw = float(amount)
        now = now_str()
        now_ts = time.time()
        self.position = {
            "market": market,
            "trade_id": kwargs.get("trade_id", ""),
            "qty": qty,
            "remaining_qty": qty,
            "total_qty": qty,
            "entry_price": price,
            "actual_entry_price": actual_entry_price,
            "entry_time": now,
            "entry_ts": now_ts,
            "entry_protection_until_ts": now_ts + float(ENTRY_PROTECTION_SECONDS),
            "buy_fee_krw": fee_krw,
            "partial_taken": 0.0,
            "partial_exit_price": None,
            "final_exit_price": None,
            "closed": False,
            "highest_price": price,
            "lowest_price_after_entry": price,
            "early_prices": [],
            "early_move_summary": {},
            "entry_reason": kwargs.get("entry_reason"),
            "market_context": kwargs.get("market_context"),
            "entry_signal_snapshot": kwargs.get("entry_signal_snapshot"),
            "mfe_pct": 0.0,
            "mae_pct": 0.0,
            "breakeven_armed": False,
        }
        print(
            f"[BROKER_BUY] ok=True | market={market} | trade_id={kwargs.get('trade_id', '')} | "
            f"qty={qty:.8f} | entry_price={actual_entry_price:.2f} | fee_krw={fee_krw:.2f}"
        )
        return {
            "ok": True,
            "qty": qty,
            "filled_qty": qty,
            "spent_krw": spent_krw,
            "entry_price": price,
            "applied_entry_price": actual_entry_price,
            "slippage_percent": SLIPPAGE_BUY_PERCENT,
            "fee_krw": fee_krw,
            "buy_fee_krw": fee_krw,
            "msg": "Buy simulated"
        }

    def _apply_sell(self, price, ratio=1.0, partial=False):
        if not self.has_position():
            print(f"[BROKER_SELL] ok=False | reason=No open position | partial={partial}")
            return {"ok": False, "msg": "No open position"}
        pos = self.position
        remaining_before = float(pos.get("remaining_qty", 0.0) or 0.0)
        sell_qty = remaining_before * ratio
        if sell_qty <= 0:
            print(f"[BROKER_SELL] ok=False | market={pos.get('market')} | reason=No qty to sell | partial={partial}")
            return {"ok": False, "msg": "No qty to sell"}
        if sell_qty > remaining_before:
            sell_qty = remaining_before
        slippage = SLIPPAGE_SELL_PERCENT / 100
        applied_exit_price = price * (1 - slippage)
        sell_krw = sell_qty * applied_exit_price
        sell_fee_krw = sell_krw * FEE_RATE / 100
        recovered_krw = sell_krw - sell_fee_krw
        pnl_krw = sell_krw - (sell_qty * pos["actual_entry_price"])
        pnl_krw -= sell_fee_krw
        if not partial:
            pnl_krw -= pos["buy_fee_krw"]
        pnl_pct = (applied_exit_price - pos["actual_entry_price"]) / pos["actual_entry_price"] * 100
        remaining_after = remaining_before - sell_qty
        pos["remaining_qty"] = 0.0 if abs(remaining_after) < 1e-12 else max(0.0, remaining_after)
        if partial:
            pos["partial_taken"] += sell_qty
            pos["partial_exit_price"] = applied_exit_price
        else:
            pos["final_exit_price"] = applied_exit_price
            pos["remaining_qty"] = 0.0
            pos["closed"] = True
        print(
            f"[BROKER_SELL] ok=True | market={pos.get('market')} | trade_id={pos.get('trade_id', '')} | partial={partial} | "
            f"qty={sell_qty:.8f} | exit_price={applied_exit_price:.2f} | fee_krw={sell_fee_krw:.2f} | remaining_qty={pos.get('remaining_qty', 0.0):.8f}"
        )
        now_ts = time.time()
        entry_ts = float(pos.get("entry_ts", 0.0) or 0.0)
        if entry_ts <= 0 and pos.get("entry_time"):
            try:
                entry_ts = time.mktime(time.strptime(pos['entry_time'], "%Y-%m-%d %H:%M:%S"))
            except Exception:
                entry_ts = now_ts
        hold_seconds = max(1, int(now_ts - entry_ts))
        return {
            "ok": True,
            "qty": sell_qty,
            "filled_qty": sell_qty,
            "recovered_krw": recovered_krw,
            "entry_price": pos["entry_price"],
            "applied_entry_price": pos["actual_entry_price"],
            "exit_price": price,
            "applied_exit_price": applied_exit_price,
            "partial_exit_price": pos.get("partial_exit_price"),
            "final_exit_price": pos.get("final_exit_price"),
            "slippage_percent": SLIPPAGE_SELL_PERCENT,
            "pnl_pct": pnl_pct,
            "pnl_krw": pnl_krw,
            "fee_krw": sell_fee_krw,
            "buy_fee_krw": pos["buy_fee_krw"] if not partial else 0.0,
            "sell_fee_krw": sell_fee_krw,
            "hold_seconds": hold_seconds,
            "partial": partial,
            "remaining_qty": pos["remaining_qty"],
            "msg": "Sell simulated"
        }

    def sell(self, price):
        return self._apply_sell(price, ratio=1.0, partial=False)

    def sell_partial(self, price, ratio):
        return self._apply_sell(price, ratio=ratio, partial=True)

    def sell_remaining(self, price):
        if not self.has_position():
            return {"ok": False, "msg": "No open position"}
        return self._apply_sell(price, ratio=1.0, partial=False)

    def get_balance(self, currency="KRW"):
        if str(currency).upper() == "KRW":
            return self.start_balance_krw
        return 0.0
