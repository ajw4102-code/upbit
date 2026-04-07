import json
import csv
import os

def load_trades(json_path="trades.json"):
    if not os.path.exists(json_path):
        return []
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []

def flatten_trade(record):
    import json as _json
    def _is_blank(v):
        return v is None or (isinstance(v, str) and v.strip().lower() in {"", "null", "none"})
    def _f(v, default=0.0):
        if _is_blank(v):
            return float(default)
        try:
            return float(v)
        except Exception:
            return float(default)

    flat = dict(record)
    flat["entry_time"] = flat.get("entry_time") or flat.get("time") or ""
    flat["exit_time"] = flat.get("exit_time") or flat.get("time") or flat.get("entry_time") or ""

    # Mixed-schema compatibility: fill canonical fields from legacy fallbacks when missing.
    if not flat.get("entry_price"):
        flat["entry_price"] = flat.get("actual_entry_price", 0.0)
    if not flat.get("actual_entry_price"):
        flat["actual_entry_price"] = flat.get("entry_price", 0.0)

    if not flat.get("exit_price"):
        flat["exit_price"] = (
            flat.get("actual_exit_price")
            or flat.get("final_exit_price")
            or flat.get("partial_exit_price")
            or 0.0
        )
    if not flat.get("actual_exit_price"):
        flat["actual_exit_price"] = flat.get("exit_price", 0.0)

    if _is_blank(flat.get("pnl_krw")):
        flat["pnl_krw"] = 0.0
    if _is_blank(flat.get("pnl_pct")):
        flat["pnl_pct"] = 0.0

    if _is_blank(flat.get("fee_krw")):
        buy_fee = _f(flat.get("buy_fee_krw"), 0.0)
        sell_fee = _f(flat.get("sell_fee_krw"), 0.0)
        if buy_fee > 0 and sell_fee > 0:
            flat["fee_krw"] = buy_fee + sell_fee
        elif buy_fee > 0:
            flat["fee_krw"] = buy_fee
        elif sell_fee > 0:
            flat["fee_krw"] = sell_fee
        else:
            flat["fee_krw"] = 0.0

    if _is_blank(flat.get("remaining_qty")):
        flat["remaining_qty"] = 0.0

    if flat.get("hold_minutes") in (None, ""):
        hold_seconds = flat.get("hold_seconds")
        if isinstance(hold_seconds, (int, float)):
            flat["hold_minutes"] = round(float(hold_seconds) / 60.0, 2)

    if flat.get("closed") in (None, ""):
        side = str(flat.get("side", "") or "").upper()
        flat["closed"] = bool(side == "SELL" or flat.get("exit_time") or flat.get("actual_exit_price") or flat.get("final_exit_price"))

    if "partial_exits" not in flat or flat.get("partial_exits") is None:
        flat["partial_exits"] = []

    # dict 필드는 JSON 문자열로 변환
    for k in ["entry_signal_snapshot", "market_context", "early_move_summary", "partial_exits"]:
        v = flat.get(k)
        if isinstance(v, (dict, list)):
            flat[k] = _json.dumps(v, ensure_ascii=False, separators=(",", ":"))
        elif v is None:
            flat[k] = ""
    return flat

CSV_COLUMNS = [
    "trade_id", "market", "entry_time", "exit_time", "entry_price", "actual_entry_price",
    "exit_price", "actual_exit_price", "partial_exit_price", "final_exit_price",
    "qty", "remaining_qty", "pnl_pct", "pnl_krw", "fee_krw", "buy_fee_krw", "sell_fee_krw",
    "hold_seconds", "hold_minutes", "entry_reason", "exit_reason", "entry_mode", "signal",
    "partial_taken", "breakeven_armed", "mfe_pct", "mae_pct", "highest_price", "lowest_price_after_entry",
    "closed", "post_exit_5m_price", "post_exit_15m_price", "post_exit_1h_price",
    "post_exit_upside_pct", "post_exit_downside_pct", "entry_signal_snapshot", "market_context",
    "early_move_summary", "partial_exits", "created_at", "updated_at"
]

def export_trades_to_csv(json_path="trades.json", csv_path="trades_export.csv"):
    trades = load_trades(json_path)
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for trade in trades:
            flat = flatten_trade(trade)
            writer.writerow(flat)
    print(f"{len(trades)} trades exported to {csv_path}")

if __name__ == "__main__":
    export_trades_to_csv()
