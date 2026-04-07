# upbit_broker.py
import time
import pyupbit
from config import SLIPPAGE_BUY_PERCENT, SLIPPAGE_SELL_PERCENT, FEE_RATE, UPBIT_ACCESS_KEY, UPBIT_SECRET_KEY, ENTRY_PROTECTION_SECONDS
from utils import now_str, safe_float

class UpbitBroker:
    def __init__(self):
        self.upbit = pyupbit.Upbit(UPBIT_ACCESS_KEY, UPBIT_SECRET_KEY)
        self.position = None

    def _require_order_uuid(self, order: dict, action: str) -> str:
        if not isinstance(order, dict):
            raise RuntimeError(f"{action} failed: invalid order response")
        if order.get("error"):
            raise RuntimeError(f"{action} failed: {order.get('error')}")
        order_uuid = str(order.get("uuid") or "").strip()
        if not order_uuid:
            raise RuntimeError(f"{action} failed: missing order uuid")
        return order_uuid

    def _wait_filled_qty(self, order_uuid: str, timeout_sec: float = 8.0, poll_sec: float = 0.4):
        deadline = time.time() + float(timeout_sec)
        last_seen = 0.0
        while time.time() < deadline:
            try:
                detail = self.upbit.get_order(order_uuid)
                qty = self._filled_qty_from_order(detail)
                if qty > 0:
                    return qty
                last_seen = max(last_seen, qty)
            except Exception:
                pass
            time.sleep(float(poll_sec))
        return last_seen

    def _get_currency_balance(self, currency):
        try:
            balances = self.upbit.get_balances() or []
            for b in balances:
                if str(b.get('currency', '')).upper() == str(currency).upper():
                    return safe_float(b.get('balance'))
        except Exception:
            pass
        return 0.0

    def _filled_qty_from_order(self, order):
        if not isinstance(order, dict):
            return 0.0
        executed = safe_float(order.get('executed_volume'))
        if executed > 0:
            return executed
        trades = order.get('trades')
        if isinstance(trades, list) and trades:
            trade_qty = sum(safe_float(t.get('volume')) for t in trades if isinstance(t, dict))
            if trade_qty > 0:
                return trade_qty
        return 0.0

    def detect_orphan_exchange_holding(self, market, min_qty=1e-12):
        base = str(market).split('-')[1]
        qty = self._get_currency_balance(base)
        return {
            "market": market,
            "base_currency": base,
            "exchange_qty": qty,
            "has_holding": qty > float(min_qty),
        }

    def has_position(self):
        return self.position is not None and not self.position.get("closed", False)

    def buy(self, market, price, amount, **kwargs):
        if self.has_position():
            print(f"[BROKER_BUY] ok=False | market={market} | reason=Already in position")
            return {"ok": False, "msg": "Already in position"}
        slippage = SLIPPAGE_BUY_PERCENT / 100
        applied_price = price * (1 + slippage)
        try:
            base = market.split('-')[1]
            pre_qty = self._get_currency_balance(base)
            order = self.upbit.buy_market_order(market, amount)
            order_uuid = self._require_order_uuid(order, action="buy")

            filled_qty = 0.0
            fill_estimated = False
            fill_source = ""

            # Priority 1: Order query via UUID (most reliable)
            filled_qty = self._wait_filled_qty(order_uuid)
            if filled_qty > 0:
                fill_source = "order_query"

            # Priority 2: Balance delta (pre -> post) to isolate this order
            if filled_qty <= 0:
                deadline = time.time() + 8.0
                while time.time() < deadline and filled_qty <= 0:
                    post_qty = self._get_currency_balance(base)
                    delta_qty = max(0.0, post_qty - pre_qty)
                    if delta_qty > 0:
                        filled_qty = delta_qty
                        fill_source = "balance_delta"
                        break
                    time.sleep(0.4)

            if filled_qty <= 0:
                print(
                    f"[BROKER_BUY] ok=False | market={market} | reason=UNCONFIRMED_FILL | "
                    f"uuid={order_uuid}"
                )
                return {
                    "ok": False,
                    "qty": 0.0,
                    "filled_qty": 0.0,
                    "spent_krw": 0.0,
                    "entry_price": price,
                    "applied_entry_price": applied_price,
                    "slippage_percent": SLIPPAGE_BUY_PERCENT,
                    "fee_krw": 0.0,
                    "buy_fee_krw": 0.0,
                    "fill_estimated": False,
                    "fill_source": "",
                    "msg": "Buy failed: order fill was not confirmed"
                }

            fee_krw = amount * FEE_RATE / 100
            spent_krw = amount
            now = now_str()
            now_ts = time.time()
            self.position = {
                "market": market,
                "trade_id": kwargs.get("trade_id", ""),
                "qty": filled_qty,
                "remaining_qty": filled_qty,
                "total_qty": filled_qty,
                "entry_price": price,
                "actual_entry_price": applied_price,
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
                f"qty={filled_qty:.8f} | entry_price={applied_price:.2f} | fee_krw={fee_krw:.2f} | fill_source={fill_source}"
            )
            return {
                "ok": True,
                "qty": filled_qty,
                "filled_qty": filled_qty,
                "spent_krw": spent_krw,
                "entry_price": price,
                "applied_entry_price": applied_price,
                "slippage_percent": SLIPPAGE_BUY_PERCENT,
                "fee_krw": fee_krw,
                "buy_fee_krw": fee_krw,
                "fill_estimated": fill_estimated,
                "fill_source": fill_source,
                "msg": "Buy executed"
            }
        except Exception as e:
            print(f"[BROKER_BUY] ok=False | market={market} | msg={e}")
            return {"ok": False, "msg": f"Buy error: {e}"}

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
        try:
            order = self.upbit.sell_market_order(pos["market"], sell_qty)
            order_uuid = self._require_order_uuid(order, action="sell")
            filled_sell_qty = self._wait_filled_qty(order_uuid)
            if filled_sell_qty <= 0:
                print(
                    f"[BROKER_SELL] ok=False | market={pos.get('market')} | partial={partial} | "
                    f"reason=UNCONFIRMED_FILL | uuid={order_uuid}"
                )
                return {
                    "ok": False,
                    "qty": 0.0,
                    "filled_qty": 0.0,
                    "recovered_krw": 0.0,
                    "entry_price": pos.get("entry_price"),
                    "applied_entry_price": pos.get("actual_entry_price"),
                    "exit_price": price,
                    "applied_exit_price": applied_exit_price,
                    "partial_exit_price": pos.get("partial_exit_price"),
                    "final_exit_price": pos.get("final_exit_price"),
                    "slippage_percent": SLIPPAGE_SELL_PERCENT,
                    "pnl_pct": 0.0,
                    "pnl_krw": 0.0,
                    "fee_krw": 0.0,
                    "buy_fee_krw": 0.0,
                    "sell_fee_krw": 0.0,
                    "hold_seconds": 0,
                    "partial": partial,
                    "remaining_qty": pos.get("remaining_qty", remaining_before),
                    "msg": "Sell failed: order fill was not confirmed"
                }

            confirmed_sell_qty = min(remaining_before, float(filled_sell_qty))
            if confirmed_sell_qty <= 0:
                print(
                    f"[BROKER_SELL] ok=False | market={pos.get('market')} | partial={partial} | "
                    f"reason=ZERO_CONFIRMED_QTY | uuid={order_uuid}"
                )
                return {"ok": False, "msg": "Sell failed: zero confirmed filled quantity"}

            sell_krw = confirmed_sell_qty * applied_exit_price
            sell_fee_krw = sell_krw * FEE_RATE / 100
            recovered_krw = sell_krw - sell_fee_krw
            pnl_krw = sell_krw - (confirmed_sell_qty * pos["actual_entry_price"])
            pnl_krw -= sell_fee_krw
            if not partial:
                pnl_krw -= pos["buy_fee_krw"]
            pnl_pct = (applied_exit_price - pos["actual_entry_price"]) / pos["actual_entry_price"] * 100
            remaining_after = remaining_before - confirmed_sell_qty
            pos["remaining_qty"] = 0.0 if abs(remaining_after) < 1e-12 else max(0.0, remaining_after)
            if partial:
                pos["partial_taken"] += confirmed_sell_qty
                pos["partial_exit_price"] = applied_exit_price
            else:
                pos["final_exit_price"] = applied_exit_price
                pos["remaining_qty"] = 0.0
                pos["closed"] = True
            print(
                f"[BROKER_SELL] ok=True | market={pos.get('market')} | trade_id={pos.get('trade_id', '')} | partial={partial} | "
                f"qty={confirmed_sell_qty:.8f} | exit_price={applied_exit_price:.2f} | fee_krw={sell_fee_krw:.2f} | remaining_qty={pos.get('remaining_qty', 0.0):.8f}"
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
                "qty": confirmed_sell_qty,
                "filled_qty": confirmed_sell_qty,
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
                "msg": "Sell executed"
            }
        except Exception as e:
            print(f"[BROKER_SELL] ok=False | market={pos.get('market')} | partial={partial} | msg={e}")
            return {"ok": False, "msg": f"Sell error: {e}"}

    def sell(self, price):
        return self._apply_sell(price, ratio=1.0, partial=False)

    def sell_partial(self, price, ratio):
        return self._apply_sell(price, ratio=ratio, partial=True)

    def sell_remaining(self, price):
        if not self.has_position():
            return {"ok": False, "msg": "No open position"}
        return self._apply_sell(price, ratio=1.0, partial=False)

    def get_balance(self, currency="KRW"):
        try:
            balances = self.upbit.get_balances()
            for b in balances:
                if b['currency'] == currency:
                    return safe_float(b['balance'])
            return 0.0
        except Exception:
            return 0.0
