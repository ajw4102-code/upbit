# main.py
import sys
import time
import traceback
import threading
import logging
from datetime import datetime, timedelta
from typing import Optional

from config import (
    MARKETS, TRADE_MARKETS, DRY_RUN, BUY_AMOUNT_KRW, POLL_INTERVAL_SECONDS,
    BTC_MARKET, ETH_MARKET, SLIPPAGE_BUY_PERCENT, SLIPPAGE_SELL_PERCENT,
    BREAKEVEN_ARM_PERCENT, DAY_MAX_LOSS_PERCENT, TRAILING_STOP_PERCENT,
    STOP_LOSS_PERCENT, TAKE_PROFIT_PERCENT, INITIAL_CAPITAL_KRW,
    BTC_FILTER_CANDLE_UNIT, BTC_EXIT_CANDLE_UNIT, ETH_ENTRY_CANDLE_UNIT,
    MAX_OPEN_POSITIONS, MAX_CONSECUTIVE_LOSSES, REENTRY_COOLDOWN_SECONDS,
    SIGNAL_COOLDOWN_SECONDS,
    ENTRY_PROTECTION_SECONDS, MIN_HOLD_SECONDS_FOR_BTC_EXIT, FEE_RATE,
    TELEGRAM_CONTROL_ENABLED, TELEGRAM_CONTROL_POLL_INTERVAL, TELEGRAM_CONFIRM_TIMEOUT_SECONDS,
    TELEGRAM_CONTROL_RETRY_INTERVAL_SECONDS, TELEGRAM_CONTROL_MAX_RETRY_COUNT,
    TELEGRAM_CONTROL_MAX_WAIT_SECONDS, TELEGRAM_ALERT_RATE_LIMIT_SECONDS,
    BOT_CONTROL_FILE, BOT_RUNTIME_STATUS_FILE, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID,
)
from data_feed import get_tickers_batch, get_minute_candles
from strategy import (
    check_btc_market_filter, check_eth_entry_signal, check_btc_market_exit,
    check_time_stop, check_eth_hard_stop, check_partial_take_profit, update_trailing_high,
    check_mfe_pullback_exit, check_mae_fail_exit,
)
from state import BotState
from trade_logger import TradeLogger
from post_trade_tracker import PostTradeTracker
from notifier import (
    notify_buy, notify_sell, notify_error, notify_critical,
    notify_daily_report, notify_daily_loss_halt, notify_hourly_report, notify_daily_trade_report, send_message,
    notify_start  # [변경] 봇 시작 알림 함수 import
)
from dashboard import run_dashboard_server
from paper_broker import PaperBroker
from upbit_broker import UpbitBroker
from utils import pct_change
from validator import validate_trades_json, validate_post_exit_prices
from telegram_control import (
    load_control_state, update_control_state, expire_pending_confirmation_if_needed,
    should_send_rate_limited_alert, begin_emergency_execution, finish_emergency_execution,
    mark_emergency_waiting, reset_emergency_retry,
    start_control_listener, save_runtime_status,
)

import requests

logging.basicConfig(
    filename="run.log",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)


def log_event(tag, message):
    print(f"[{tag}] {message}")
    logging.info(f"[{tag}] {message}")


def _parse_entry_ts(position):
    if not isinstance(position, dict):
        return time.time()
    entry_ts = float(position.get("entry_ts", 0.0) or 0.0)
    if entry_ts > 0:
        return entry_ts
    entry_time_str = position.get("entry_time")
    if entry_time_str:
        try:
            entry_ts = time.mktime(time.strptime(entry_time_str, "%Y-%m-%d %H:%M:%S"))
        except Exception:
            entry_ts = time.time()
    else:
        entry_ts = time.time()
    position["entry_ts"] = entry_ts
    return entry_ts


def _sync_live_cash_from_exchange(state, broker):
    if DRY_RUN:
        return
    if broker is None:
        return
    try:
        state.available_cash_krw = float(broker.get_balance("KRW") or 0.0)
    except Exception:
        return


def _parse_datetime_text_to_ts(time_text):
    if not time_text:
        return 0.0
    try:
        return datetime.strptime(str(time_text), "%Y-%m-%d %H:%M:%S").timestamp()
    except Exception:
        return 0.0


def _build_runtime_status_snapshot(state, brokers, control_state=None):
    markets = {}
    for market, broker in (brokers or {}).items():
        has_pos = bool(broker and broker.has_position())
        pos = broker.position if has_pos else {}
        markets[market] = {
            "has_position": has_pos,
            "entry_price": (pos or {}).get("entry_price") if isinstance(pos, dict) else None,
            "actual_entry_price": (pos or {}).get("actual_entry_price") if isinstance(pos, dict) else None,
            "remaining_qty": (pos or {}).get("remaining_qty", (pos or {}).get("qty")) if isinstance(pos, dict) else None,
        }
    return {
        "mode": "DRY_RUN" if DRY_RUN else "LIVE",
        "bot_running": True,
        "control_status": str((control_state or {}).get("status", "IDLE")).upper(),
        "current_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "available_cash_krw": float(getattr(state, "available_cash_krw", 0.0) or 0.0),
        "markets": markets,
    }


def _save_runtime_status_snapshot(state, brokers, control_state=None):
    try:
        payload = _build_runtime_status_snapshot(state, brokers, control_state=control_state)
        save_runtime_status(BOT_RUNTIME_STATUS_FILE, payload)
    except Exception as e:
        print(f"[TELEGRAM_CONTROL] runtime snapshot save failed: {e}")


def _mark_waiting_alert_once(control_file: str, alert_key: str, now_text: str) -> bool:
    result = {"changed": False}

    def _mut(state):
        s = dict(state or {})
        if str(s.get("last_waiting_alert_key") or "") == str(alert_key or ""):
            return s
        s["last_waiting_alert_key"] = str(alert_key or "")
        s["last_waiting_alert_at"] = str(now_text or "")
        result["changed"] = True
        return s

    try:
        update_control_state(control_file, _mut)
    except Exception as e:
        print(f"[TELEGRAM_CONTROL] _mark_waiting_alert_once failed: {e}")
        return False
    return result["changed"]

# ── Auto-Fix CLI ──────────────────────────────────────────────────────────────
# 봇 초기화(dashboard, 알림 등) 전에 평가하여 충돌 없이 종료.
# 사용 예:
#   python main.py --autofix-trades --dry-run   (파일 수정 없이 리포트만)
#   python main.py --autofix-trades             (백업 후 실제 수정)
import argparse as _argparse
_af_parser = _argparse.ArgumentParser(add_help=False)
_af_parser.add_argument('--autofix-trades', action='store_true')
_af_parser.add_argument('--dry-run', action='store_true')
_af_known, _ = _af_parser.parse_known_args()
if _af_known.dry_run and not _af_known.autofix_trades:
    print("[ARGUMENT_ERROR] --dry-run is only valid with --autofix-trades; actual trading mode is controlled by DRY_RUN env")
    sys.exit(2)
if _af_known.autofix_trades:
    from trade_logger import autofix_trades_file
    autofix_trades_file(path='trades.json', dry_run=_af_known.dry_run)
    sys.exit(0)
# ─────────────────────────────────────────────────────────────────────────────

# --- 초기화 ---
state = BotState(markets=TRADE_MARKETS, initial_capital_krw=INITIAL_CAPITAL_KRW)
trade_logger = TradeLogger()
post_trade_tracker = PostTradeTracker()
brokers = {m: (PaperBroker() if DRY_RUN else UpbitBroker()) for m in TRADE_MARKETS}
if not DRY_RUN:
    _sync_live_cash_from_exchange(state, brokers.get(ETH_MARKET))

control_state = load_control_state(BOT_CONTROL_FILE)
control_listener_started = False
if TELEGRAM_CONTROL_ENABLED and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
    try:
        start_control_listener(
            bot_token=TELEGRAM_BOT_TOKEN,
            chat_id=TELEGRAM_CHAT_ID,
            control_file=BOT_CONTROL_FILE,
            runtime_status_file=BOT_RUNTIME_STATUS_FILE,
            poll_interval=TELEGRAM_CONTROL_POLL_INTERVAL,
            confirm_timeout_seconds=TELEGRAM_CONFIRM_TIMEOUT_SECONDS,
        )
        control_listener_started = True
        print("[TELEGRAM_CONTROL] listener started")
    except Exception as e:
        print(f"[TELEGRAM_CONTROL] listener start failed: {e}")

def _has_open_local_trade_record(trade_logger_obj, market):
    try:
        trades = trade_logger_obj.all_trades()
    except Exception:
        return False
    for t in trades:
        if str(t.get("market", "")) != str(market):
            continue
        if bool(t.get("closed", False)):
            continue
        remaining_qty = float(t.get("remaining_qty", t.get("qty", 0.0)) or 0.0)
        if remaining_qty > 0.0:
            return True
    return False

live_entry_blocked_by_orphan_eth = False
if not DRY_RUN:
    eth_broker = brokers.get(ETH_MARKET)
    if isinstance(eth_broker, UpbitBroker):
        orphan = eth_broker.detect_orphan_exchange_holding(ETH_MARKET)
        if orphan.get("has_holding") and not eth_broker.has_position():
            live_entry_blocked_by_orphan_eth = True
            block_msg = (
                "exchange holding detected | restart recovery is not implemented | "
                "live startup blocked"
            )
            print(
                "[RISK_ORPHAN_EXCHANGE_HOLDING] "
                f"market={ETH_MARKET} | exchange_qty={orphan.get('exchange_qty')} | "
                "local_position=False | action=BLOCK_LIVE_STARTUP | "
                f"reason={block_msg}"
            )
            notify_critical(
                f"[CRITICAL_STARTUP_BLOCKED] market={ETH_MARKET} | "
                f"exchange_qty={orphan.get('exchange_qty')} | {block_msg}"
            )
            raise SystemExit(1)



run_dashboard_server(state, BUY_AMOUNT_KRW, host="0.0.0.0", port=5000)
notify_start()  # 봇 시작 시 알림 (notify_start 단일 방식)
if control_listener_started:
    send_message(
        "원격 제어 명령 활성화:\n"
        "/pause\n"
        "/resume\n"
        "/status\n"
        "/stop_now\n"
        "/confirm_stop"
    )

# [VALIDATION] 시작 시 검증 실행
print("\n[VALIDATION] Starting system validation...")
trades_validation = validate_trades_json()
post_exit_validation = validate_post_exit_prices()
print("[VALIDATION] System validation complete.\n")

if not DRY_RUN:
    has_validation_failure = (
        (not bool((trades_validation or {}).get("ok"))) or
        (not bool((post_exit_validation or {}).get("ok"))) or
        int((trades_validation or {}).get("warnings", 0) or 0) > 0 or
        int((post_exit_validation or {}).get("warnings", 0) or 0) > 0
    )
    if has_validation_failure:
        validation_msg = (
            "validation failed | live startup blocked | "
            f"trades_ok={(trades_validation or {}).get('ok')} "
            f"trades_warnings={(trades_validation or {}).get('warnings')} "
            f"post_exit_ok={(post_exit_validation or {}).get('ok')} "
            f"post_exit_warnings={(post_exit_validation or {}).get('warnings')}"
        )
        print(f"[VALIDATION_STARTUP_BLOCKED] {validation_msg}")
        notify_critical(f"[CRITICAL_STARTUP_BLOCKED] {validation_msg}")
        raise SystemExit(1)

last_day = datetime.now().date()
last_hour = datetime.now().hour
last_post_sample_ts = 0.0
error_count = 0
last_loop_status_ts = 0.0  # [VALIDATION] runtime 상태 로그용 (1분 간격)
last_runtime_snapshot_ts = 0.0
last_daily_halt_notified = False

def _log_event(tag, **kwargs):
    parts = []
    for k, v in kwargs.items():
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        parts.append(f"{k}={v}")
    body = " | ".join(parts)
    print(f"[{tag}] {body}" if body else f"[{tag}]")

def _build_exit_checklist(
    hard_stop_res: dict,
    btc_exit_res: dict,
    time_stop_res: dict,
    partial_res: dict,
    pnl_pct: float,
    partial_taken: bool,
    breakeven_armed: bool,
    trailing_drawdown: float,
):
    return {
        "hard_stop": {
            "label": "ETH하드손절",
            "pass": bool(hard_stop_res.get("triggered", False)),
            "value": round(float(hard_stop_res.get("debug", {}).get("pnl_pct", pnl_pct) or 0.0), 4),
            "threshold": -float(hard_stop_res.get("debug", {}).get("hard_stop_percent", 0.0) or 0.0),
        },
        "btc_exit": {
            "label": "BTC시장이탈",
            "pass": bool(btc_exit_res.get("triggered", False)),
            "value": float(btc_exit_res.get("debug", {}).get("drop_percent", 0.0) or 0.0),
            "threshold": None,
        },
        "time_stop": {
            "label": "시간손절",
            "pass": bool(time_stop_res.get("triggered", False)),
            "value": round(float(time_stop_res.get("debug", {}).get("pnl_pct", pnl_pct) or 0.0), 4),
            "threshold": float(time_stop_res.get("debug", {}).get("min_profit_percent", 0.0) or 0.0),
        },
        "partial_take_profit": {
            "label": "분할익절",
            "pass": bool(partial_res.get("triggered", False)),
            "value": round(float(partial_res.get("debug", {}).get("pnl_pct", pnl_pct) or 0.0), 4),
            "threshold": float(partial_res.get("debug", {}).get("target_pct", 0.0) or 0.0),
        },
        "breakeven_stop": {
            "label": "본전보호",
            "pass": bool(partial_taken and breakeven_armed and pnl_pct <= 0.0),
            "value": round(float(pnl_pct or 0.0), 4),
            "threshold": 0.0,
        },
        "trailing_stop": {
            "label": "트레일링",
            "pass": bool(partial_taken and trailing_drawdown <= -TRAILING_STOP_PERCENT),
            "value": round(float(trailing_drawdown or 0.0), 4),
            "threshold": -float(TRAILING_STOP_PERCENT),
        },
        "stop_loss": {
            "label": "일반손절",
            "pass": bool(pnl_pct <= -STOP_LOSS_PERCENT),
            "value": round(float(pnl_pct or 0.0), 4),
            "threshold": -float(STOP_LOSS_PERCENT),
        },
    }


def _evaluate_strategy_context(btc_candles, btc_exit_candles, eth_candles):
    """현재는 ETH만 진입 평가하되, 시장별 전략 확장을 위한 컨텍스트 래퍼."""
    btc_filter_result = check_btc_market_filter(btc_candles)
    btc_exit_result = check_btc_market_exit(btc_exit_candles)
    entry_by_market = {
        ETH_MARKET: check_eth_entry_signal(eth_candles),
    }
    return {
        "btc_filter": btc_filter_result,
        "btc_exit": btc_exit_result,
        "entry_by_market": entry_by_market,
    }


def _get_entry_signal_for_market(strategy_context, market):
    entry = (strategy_context.get("entry_by_market") or {}).get(market)
    if isinstance(entry, dict):
        return entry
    return {"signal": "SKIP", "reason": "UNSUPPORTED_MARKET", "entry_mode": "", "debug": {}}

def _ensure_trade_aggregate_fields(trade):
    if not isinstance(trade, dict):
        return
    partial_exits = trade.get("partial_exits")
    if not isinstance(partial_exits, list):
        partial_exits = []
    trade["partial_exits"] = partial_exits
    trade.setdefault("remaining_qty", float(trade.get("qty", 0.0) or 0.0))
    trade.setdefault("realized_pnl_krw", 0.0)
    trade.setdefault("realized_sell_fee_krw", 0.0)
    trade.setdefault("recovered_cash_krw", 0.0)
    trade["partial_exit_count"] = int(trade.get("partial_exit_count", len(partial_exits)) or 0)

def _append_exit_leg(trade, sell_result, exit_time_str, reason, is_final):
    _ensure_trade_aggregate_fields(trade)
    leg_qty = float(sell_result.get("filled_qty", sell_result.get("qty", 0.0)) or 0.0)
    leg_exit_price = float(sell_result.get("applied_exit_price", sell_result.get("exit_price", 0.0)) or 0.0)
    leg_pnl_krw = float(sell_result.get("pnl_krw", 0.0) or 0.0)
    leg_sell_fee_krw = float(sell_result.get("sell_fee_krw", sell_result.get("fee_krw", 0.0)) or 0.0)
    leg_recovered_krw = sell_result.get("recovered_krw")
    if leg_recovered_krw is None:
        leg_recovered_krw = (leg_exit_price * leg_qty) - leg_sell_fee_krw
    leg_recovered_krw = float(leg_recovered_krw or 0.0)

    if not is_final:
        trade["partial_exits"].append({
            "time": exit_time_str,
            "price": leg_exit_price,
            "qty": leg_qty,
            "pnl_pct": float(sell_result.get("pnl_pct", 0.0) or 0.0),
            "pnl_krw": leg_pnl_krw,
            "fee_krw": leg_sell_fee_krw,
            "exit_reason": reason,
            "remaining_qty": float(sell_result.get("remaining_qty", trade.get("remaining_qty", 0.0)) or 0.0),
        })

    trade["remaining_qty"] = float(sell_result.get("remaining_qty", trade.get("remaining_qty", 0.0)) or 0.0)
    trade["realized_pnl_krw"] = float(trade.get("realized_pnl_krw", 0.0) or 0.0) + leg_pnl_krw
    trade["realized_sell_fee_krw"] = float(trade.get("realized_sell_fee_krw", 0.0) or 0.0) + leg_sell_fee_krw
    trade["recovered_cash_krw"] = float(trade.get("recovered_cash_krw", 0.0) or 0.0) + leg_recovered_krw
    trade["partial_exit_count"] = len(trade.get("partial_exits", []))

def _process_sell_result(market, broker, sell_result, trade, is_final, exit_context=None, exit_checklist=None):
    if not sell_result.get("ok"):
        log_event(
            "SELL_FAIL",
            (
                f"market={market} | "
                f"trade_id={(trade or {}).get('trade_id') or ((broker.position or {}).get('trade_id', '') if broker and broker.position else '')} | "
                f"exit_reason={(trade or {}).get('exit_reason')} | "
                f"is_final={is_final} | msg={sell_result.get('msg')} | "
                f"has_position={broker.has_position() if broker else False} | "
                f"pending_signal={state.is_pending_signal(market)}"
            )
        )
        return
    applied_exit_price = sell_result.get("applied_exit_price")
    exit_time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    hold_seconds = sell_result.get("hold_seconds")
    reason = trade.get("exit_reason")
    entry_reason = trade.get("entry_reason", "")
    partial_taken = (broker.position.get("partial_taken", 0.0) or 0.0) > 0 if broker.position else False
    partial_exit_price = sell_result.get("partial_exit_price") or 0.0
    trade_id = trade.get("trade_id") or ((broker.position or {}).get("trade_id", "") if broker and broker.position else "")
    is_partial = not is_final
    sold_qty = float(sell_result.get("filled_qty", sell_result.get("qty", 0.0)) or 0.0)
    recovered_krw = sell_result.get("recovered_krw")
    if recovered_krw is None:
        sell_fee_for_cash = float(sell_result.get("sell_fee_krw", sell_result.get("fee_krw", 0.0)) or 0.0)
        recovered_krw = (float(applied_exit_price or 0.0) * sold_qty) - sell_fee_for_cash
    recovered_krw = float(recovered_krw or 0.0)
    if DRY_RUN:
        state.update_cash_on_sell(recovered_krw)
    else:
        _sync_live_cash_from_exchange(state, broker)

    _append_exit_leg(trade, sell_result, exit_time_str, reason, is_final)

    total_qty = float(trade.get("qty") or trade.get("total_qty") or sold_qty or 0.0)
    actual_entry_price = float(trade.get("actual_entry_price") or trade.get("entry_price") or trade.get("applied_entry_price") or 0.0)
    total_realized_pnl = float(trade.get("realized_pnl_krw") or 0.0)
    total_realized_sell_fee = float(trade.get("realized_sell_fee_krw") or 0.0)
    total_buy_fee = float(trade.get("buy_fee_krw") or 0.0)
    total_fee_krw = total_buy_fee + total_realized_sell_fee
    invested_total = total_qty * actual_entry_price
    total_pnl_pct = (total_realized_pnl / invested_total * 100.0) if invested_total > 0 else 0.0
    highest_price = float(
        trade.get("highest_price", (broker.position or {}).get("highest_price", actual_entry_price))
        or actual_entry_price
    )
    lowest_price_after_entry = float(
        trade.get("lowest_price_after_entry", (broker.position or {}).get("lowest_price_after_entry", actual_entry_price))
        or actual_entry_price
    )

    if is_final:
        trade.update({
            "side": "SELL",
            "remaining_qty": 0.0,
            "partial_exit_price": trade.get("partial_exit_price"),
            "final_exit_price": sell_result.get("final_exit_price", applied_exit_price),
            "actual_exit_price": applied_exit_price,
            "exit_price": sell_result.get("exit_price", applied_exit_price),
            "pnl_pct": total_pnl_pct,
            "pnl_krw": total_realized_pnl,
            "fee_krw": total_fee_krw,
            "buy_fee_krw": total_buy_fee,
            "sell_fee_krw": total_realized_sell_fee,
            "realized_pnl_krw": total_realized_pnl,
            "realized_sell_fee_krw": total_realized_sell_fee,
            "recovered_cash_krw": trade.get("recovered_cash_krw", 0.0),
            "partial_exits": trade.get("partial_exits", []),
            "partial_exit_count": trade.get("partial_exit_count", 0),
            "exit_time": exit_time_str,
            "closed": True,
            "hold_seconds": hold_seconds,
            "exit_reason": reason,
            "mfe_pct": trade.get("mfe_pct"),
            "mae_pct": trade.get("mae_pct"),
            "highest_price": highest_price,
            "lowest_price_after_entry": lowest_price_after_entry,
            "early_move_summary": trade.get("early_move_summary"),
            "time": exit_time_str,
        })
        final_update_payload = {
            "side": "SELL",
            "market": market,
            "entry_time": trade.get("entry_time", ""),
            "entry_price": trade.get("entry_price", trade.get("applied_entry_price", 0.0)),
            "actual_entry_price": actual_entry_price,
            "remaining_qty": 0.0,
            "exit_price": sell_result.get("exit_price", applied_exit_price),
            "actual_exit_price": applied_exit_price,
            "partial_exit_price": trade.get("partial_exit_price"),
            "final_exit_price": sell_result.get("final_exit_price", applied_exit_price),
            "exit_time": exit_time_str,
            "pnl_pct": total_pnl_pct,
            "pnl_krw": total_realized_pnl,
            "fee_krw": total_fee_krw,
            "buy_fee_krw": total_buy_fee,
            "sell_fee_krw": total_realized_sell_fee,
            "entry_reason": trade.get("entry_reason", ""),
            "exit_reason": reason,
            "entry_mode": trade.get("entry_mode", ""),
            "hold_seconds": hold_seconds,
            "partial": False,
            "closed": True,
            "realized_pnl_krw": total_realized_pnl,
            "realized_sell_fee_krw": total_realized_sell_fee,
            "recovered_cash_krw": trade.get("recovered_cash_krw", 0.0),
            "partial_exit_count": trade.get("partial_exit_count", 0),
            "partial_exits": trade.get("partial_exits", []),
            "mfe_pct": trade.get("mfe_pct"),
            "mae_pct": trade.get("mae_pct"),
            "highest_price": highest_price,
            "lowest_price_after_entry": lowest_price_after_entry,
        }
        trade_logger.update_trade(trade_id, final_update_payload)
    else:
        trade.update({
            "remaining_qty": sell_result.get("remaining_qty"),
            "partial_exit_price": sell_result.get("partial_exit_price"),
            "partial": True,
            "realized_pnl_krw": trade.get("realized_pnl_krw", 0.0),
            "realized_sell_fee_krw": trade.get("realized_sell_fee_krw", 0.0),
            "recovered_cash_krw": trade.get("recovered_cash_krw", 0.0),
            "partial_exits": trade.get("partial_exits", []),
            "partial_exit_count": trade.get("partial_exit_count", 0),
            "exit_reason": reason,
            "hold_seconds": hold_seconds,
            "mfe_pct": trade.get("mfe_pct"),
            "mae_pct": trade.get("mae_pct"),
            "highest_price": highest_price,
            "lowest_price_after_entry": lowest_price_after_entry,
            "early_move_summary": trade.get("early_move_summary"),
        })
        partial_update_payload = {
            "market": market,
            "remaining_qty": sell_result.get("remaining_qty"),
            "partial_exit_price": sell_result.get("partial_exit_price"),
            "entry_reason": trade.get("entry_reason", ""),
            "exit_reason": reason,
            "entry_mode": trade.get("entry_mode", ""),
            "hold_seconds": hold_seconds,
            "partial": True,
            "closed": False,
            "realized_pnl_krw": trade.get("realized_pnl_krw", 0.0),
            "realized_sell_fee_krw": trade.get("realized_sell_fee_krw", 0.0),
            "recovered_cash_krw": trade.get("recovered_cash_krw", 0.0),
            "partial_exit_count": trade.get("partial_exit_count", 0),
            "partial_exits": trade.get("partial_exits", []),
            "mfe_pct": trade.get("mfe_pct"),
            "mae_pct": trade.get("mae_pct"),
            "highest_price": highest_price,
            "lowest_price_after_entry": lowest_price_after_entry,
        }
        trade_logger.update_trade(trade_id, partial_update_payload)
    sold_value_krw = float(applied_exit_price or 0.0) * sold_qty
    remaining_qty_after = 0.0
    remaining_value_krw = 0.0
    if broker.has_position() and broker.position:
        remaining_qty_after = float(broker.position.get("remaining_qty", broker.position.get("qty", 0.0)) or 0.0)
        remaining_value_krw = float(applied_exit_price or 0.0) * remaining_qty_after

    log_event(
        "SELL_OK",
        (
            f"market={market} | trade_id={trade_id} | is_final={is_final} | "
            f"exit_reason={reason} | qty={sold_qty} | remaining_qty={remaining_qty_after} | "
            f"entry_price={trade.get('actual_entry_price') or trade.get('entry_price')} | exit_price={applied_exit_price} | "
            f"pnl_pct={sell_result.get('pnl_pct')} | pnl_krw={sell_result.get('pnl_krw')}"
        )
    )

    _log_event(
        "FINAL_EXIT" if is_final else "PARTIAL_EXIT",
        market=market,
        trade_id=trade_id,
        exit_reason=reason,
        qty=sold_qty,
        remaining_qty=remaining_qty_after,
        entry_price=trade.get("actual_entry_price") or trade.get("entry_price"),
        exit_price=applied_exit_price,
        pnl_pct=sell_result.get("pnl_pct"),
        pnl_krw=sell_result.get("pnl_krw"),
        pending_signal=state.is_pending_signal(market),
        has_position=broker.has_position() if broker else False,
    )

    # 마지막 매도 판정 근거를 state 공용 스냅샷에 반영
    state.update_exit_status(reason, exit_checklist or {}, exit_context or {})

    if is_final:
        sell_trade = dict(trade)
        entry_price_total = actual_entry_price
        total_recovered_cash = float(trade.get("recovered_cash_krw") or recovered_krw or 0.0)
        sell_trade.update({
            "side": "SELL",
            "trade_id": trade_id,
            "market": market,
            "entry_time": trade.get("entry_time", ""),
            "exit_time": exit_time_str,
            "entry_price": float(trade.get("entry_price") or trade.get("applied_entry_price") or 0.0),
            "actual_entry_price": entry_price_total,
            "exit_price": float(sell_result.get("exit_price") or applied_exit_price or 0.0),
            "actual_exit_price": float(applied_exit_price or 0.0),
            "qty": total_qty,
            "remaining_qty": 0.0,
            "pnl_pct": float(total_pnl_pct or 0.0),
            "pnl_krw": total_realized_pnl,
            "fee_krw": total_fee_krw,
            "buy_fee_krw": total_buy_fee,
            "sell_fee_krw": total_realized_sell_fee,
            "realized_pnl_krw": total_realized_pnl,
            "realized_sell_fee_krw": total_realized_sell_fee,
            "recovered_cash_krw": total_recovered_cash,
            "partial_exits": trade.get("partial_exits", []),
            "partial_exit_count": int(trade.get("partial_exit_count", len(trade.get("partial_exits", []))) or 0),
            "entry_reason": trade.get("entry_reason", ""),
            "exit_reason": reason,
            "entry_mode": trade.get("entry_mode", ""),
            "mfe_pct": trade.get("mfe_pct"),
            "mae_pct": trade.get("mae_pct"),
            "highest_price": highest_price,
            "lowest_price_after_entry": lowest_price_after_entry,
            "closed": True,
        })
        state.record_trade(sell_trade)
        state.register_exit_timestamp(market, time.time())
        state.register_post_exit_review(trade_id, {})
        post_trade_tracker.register(trade_id, applied_exit_price, exit_time_str, market=market)
        state.clear_market_position(market)
        _log_event("STATE_CHANGE", market=market, trade_id=trade_id, action="clear_market_position")
        # 최종 청산 후에만 pending_signal 해제 (부분청산은 해제하지 않음)
        state.clear_pending_signal(market)
        notify_sell(
            market=market,
            entry_price=trade.get("entry_price"),
            exit_price=sell_result.get("applied_exit_price"),
            pnl_pct=float(total_pnl_pct or 0.0),
            pnl_krw=total_realized_pnl,
            reason=reason,
            hold_seconds=sell_result.get("hold_seconds"),
            applied_entry_price=trade.get("applied_entry_price"),
            applied_exit_price=sell_result.get("applied_exit_price"),
            fee_krw=total_fee_krw,
            partial_taken=partial_taken,
            partial_exit_price=partial_exit_price,
            final_exit_price=0.0 if is_partial else applied_exit_price,
            trade_id=trade_id,
            qty=total_qty,
            remaining_qty=remaining_qty_after,
            sold_value_krw=sold_value_krw,
            remaining_value_krw=remaining_value_krw,
            exit_context=exit_context or {},
            exit_checklist=exit_checklist or {},
        )

while True:
    try:
        now = datetime.now()
        now_ts = time.time()
        just_entered_markets = set()
        
        # [VALIDATION] Runtime 상태 로그 (1분 간격)
        if now_ts - last_loop_status_ts >= 60:
            for market in TRADE_MARKETS:
                broker = brokers[market]
                if broker.has_position():
                    position = broker.position or {}
                    trade_id = str(position.get("trade_id", ""))
                    remaining_qty = float(position.get("remaining_qty", position.get("qty", 0.0)) or 0.0)
                    pending_sig = state.is_pending_signal(market)
                    _log_event(
                        "LOOP_STATUS",
                        market=market,
                        has_position=True,
                        pending_signal=pending_sig,
                        trade_id=trade_id,
                        remaining_qty=round(remaining_qty, 6),
                    )
            last_loop_status_ts = now_ts
        
        # 1. 날짜 변경 시 일일 리포트 및 리셋
        if now.date() != last_day:
            notify_daily_report(state.get_daily_report())
            notify_daily_trade_report(state.get_daily_trade_report())
            state.reset_daily()
            last_daily_halt_notified = False
            last_day = now.date()

        # 2. 명령 처리
        for cmd in state.pop_commands():
            if isinstance(cmd, tuple) and len(cmd) == 2:
                action, market = cmd
                if action == "ignore":
                    state.extend_ignore_cooldown(market, 30)
                    print(f"[IGNORE] {market} 30초 쿨다운 연장")

        # 3. 시세 조회
        tickers = get_tickers_batch(MARKETS)
        if not tickers:
            _log_event("TICKER_GAP", reason="BATCH_EMPTY", markets=",".join(MARKETS))
        state.update_market_snapshot(tickers)
        now_ts = time.time()

        # Telegram control state sync (status-based)
        control_state = {}
        control_status = "IDLE"
        try:
            expire_pending_confirmation_if_needed(BOT_CONTROL_FILE, now_ts)
            control_state = load_control_state(BOT_CONTROL_FILE)
            control_status = str((control_state or {}).get("status", "IDLE")).upper()
        except Exception as e:
            log_event("CONTROL_STATE_READ_FAIL", f"msg={e}")
            control_state = {}
            control_status = "IDLE"

        # EMERGENCY_PENDING status only: 긴급 청산 루틴
        if control_status == "EMERGENCY_PENDING":
            _log_event("EMERGENCY_STOP_REQUESTED", status=control_status)

            if not tickers:
                tickers = get_tickers_batch(MARKETS)

            retry_interval_sec = max(1, int(TELEGRAM_CONTROL_RETRY_INTERVAL_SECONDS or 2))
            max_retry_count = max(1, int(TELEGRAM_CONTROL_MAX_RETRY_COUNT or 10))
            max_wait_seconds = max(1, int(TELEGRAM_CONTROL_MAX_WAIT_SECONDS or 30))
            now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            retry_count = int((control_state or {}).get("emergency_retry_count", 0) or 0)
            first_requested_at_ts = _parse_datetime_text_to_ts((control_state or {}).get("emergency_first_requested_at"))
            if first_requested_at_ts <= 0:
                first_requested_at_ts = now_ts
            elapsed_wait = max(0, int(now_ts - first_requested_at_ts))

            waiting_for_price = False
            waiting_market = ""
            has_open_position = False
            has_sell_target = False

            for market in TRADE_MARKETS:
                broker = brokers[market]
                if not broker.has_position():
                    continue
                has_open_position = True
                market_ticker = tickers.get(market)
                current_price = market_ticker.get("price") if isinstance(market_ticker, dict) else None
                if current_price is None:
                    waiting_for_price = True
                    waiting_market = market
                else:
                    has_sell_target = True

            # 현재가 미수신 -> 재시도 정책 적용
            if waiting_for_price and not has_sell_target:
                last_action_ts = _parse_datetime_text_to_ts((control_state or {}).get("last_emergency_action_at"))
                if last_action_ts > 0 and (now_ts - last_action_ts) < retry_interval_sec:
                    _save_runtime_status_snapshot(state, brokers, control_state=control_state)
                    continue

                updated_state = mark_emergency_waiting(BOT_CONTROL_FILE, now_text, increment_retry=True)
                retry_count = int((updated_state or {}).get("emergency_retry_count", 0) or 0)
                first_requested_at_ts = _parse_datetime_text_to_ts((updated_state or {}).get("emergency_first_requested_at"))
                elapsed_wait = max(0, int(now_ts - first_requested_at_ts)) if first_requested_at_ts > 0 else 0

                over_retry = retry_count >= max_retry_count
                over_wait = elapsed_wait >= max_wait_seconds

                if over_retry or over_wait:
                    critical_key = "EMERGENCY_PENDING_MANUAL_INTERVENTION"
                    if should_send_rate_limited_alert(
                        BOT_CONTROL_FILE,
                        key=critical_key,
                        now_text=now_text,
                        window_seconds=TELEGRAM_ALERT_RATE_LIMIT_SECONDS,
                        bucket="critical",
                    ):
                        notify_critical("Emergency stop is pending but price data is unavailable. Manual intervention required.")
                        send_message("Emergency stop is pending but price data is unavailable. Manual intervention required.")
                    _save_runtime_status_snapshot(state, brokers, control_state=load_control_state(BOT_CONTROL_FILE))
                    continue

                wait_key = f"WAIT_PRICE:{waiting_market or 'UNKNOWN'}"
                if should_send_rate_limited_alert(
                    BOT_CONTROL_FILE,
                    key=wait_key,
                    now_text=now_text,
                    window_seconds=TELEGRAM_ALERT_RATE_LIMIT_SECONDS,
                    bucket="waiting",
                ):
                    send_message("긴급청산 대기: 현재가 수신 대기 중입니다. 수신 즉시 재시도합니다.")

                _save_runtime_status_snapshot(state, brokers, control_state=updated_state)
                continue

            # 긴급청산 실행 시작
            try:
                control_state = begin_emergency_execution(BOT_CONTROL_FILE, updated_by="main")
            except Exception as e:
                log_event("CONTROL_STATE_WRITE_FAIL", f"msg={e}")

            any_liquidated = False
            had_open_position = False

            for market in TRADE_MARKETS:
                broker = brokers[market]
                if not broker.has_position():
                    continue
                had_open_position = True

                position = broker.position or {}
                trade_id = str(position.get("trade_id") or "") if isinstance(position, dict) else ""
                if not trade_id and isinstance(position, dict) and position.get("entry_time"):
                    trade_id = f"{market}_{int(time.mktime(time.strptime(position['entry_time'], '%Y-%m-%d %H:%M:%S')))}"
                    position["trade_id"] = trade_id

                trade = trade_logger.get_trade(trade_id)
                if not trade:
                    trade = {
                        "trade_id": trade_id,
                        "market": market,
                        "entry_time": position.get("entry_time", ""),
                        "entry_price": float(position.get("entry_price") or 0.0),
                        "actual_entry_price": float(position.get("actual_entry_price") or position.get("entry_price") or 0.0),
                        "qty": float(position.get("remaining_qty") or position.get("qty") or 0.0),
                        "entry_mode": "",
                        "entry_reason": position.get("entry_reason", ""),
                        "market_context": position.get("market_context", {}),
                        "closed": False,
                        "execution_log": [],
                    }

                market_ticker = tickers.get(market)
                current_price = market_ticker.get("price") if isinstance(market_ticker, dict) else None
                if current_price is None:
                    continue

                trade["exit_reason"] = "EMERGENCY_STOP"
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="EMERGENCY_STOP",
                    remaining_qty=round(float(position.get("remaining_qty", position.get("qty", 0.0)) or 0.0), 6),
                    current_price=current_price,
                )
                _log_event(
                    "FINAL_EXIT_ATTEMPT",
                    market=market,
                    trade_id=trade_id,
                    exit_reason=trade.get("exit_reason"),
                    qty=position.get("remaining_qty", position.get("qty")),
                    entry_price=position.get("actual_entry_price"),
                    exit_price=current_price,
                    pending_signal=state.is_pending_signal(market),
                    has_position=broker.has_position(),
                )
                sell_result = broker.sell(current_price)
                _process_sell_result(
                    market,
                    broker,
                    sell_result,
                    trade,
                    is_final=True,
                    exit_context={"source": "telegram_control"},
                    exit_checklist={},
                )
                any_liquidated = True

            try:
                finish_emergency_execution(BOT_CONTROL_FILE, updated_by="main")
                reset_emergency_retry(BOT_CONTROL_FILE, updated_by="main")
                control_state = load_control_state(BOT_CONTROL_FILE)
            except Exception as e:
                log_event("CONTROL_STATE_WRITE_FAIL", f"msg={e}")

            if had_open_position and any_liquidated:
                send_message("긴급 청산 실행 완료. status=EMERGENCY_DONE")
            else:
                send_message("긴급 청산 처리 완료. 청산 대상 포지션이 없습니다. status=EMERGENCY_DONE")
            _save_runtime_status_snapshot(state, brokers, control_state=control_state)
            continue

        # EMERGENCY_EXECUTING은 우선 상태로 진입만 차단 (루프 생존)
        if control_status == "EMERGENCY_EXECUTING":
            _save_runtime_status_snapshot(state, brokers, control_state=control_state)
            continue

        if now_ts - last_runtime_snapshot_ts >= 5:
            _save_runtime_status_snapshot(state, brokers, control_state=control_state)
            last_runtime_snapshot_ts = now_ts

        if now_ts - last_post_sample_ts >= 10:
            try:
                review_updates = post_trade_tracker.update_due_samples(tickers, now_ts=now_ts)
                if review_updates:
                    state.update_post_exit_reviews(update=review_updates)
            except Exception as e:
                print(f"[POST_TRACKER_ERROR] {e}")
            last_post_sample_ts = now_ts

        # 4. BTC 시장필터용 캔들
        btc_candles = get_minute_candles(BTC_MARKET, unit=BTC_FILTER_CANDLE_UNIT, count=30)
        # 5. BTC 청산판단용 캔들
        btc_exit_candles = get_minute_candles(BTC_MARKET, unit=BTC_EXIT_CANDLE_UNIT, count=30)
        # 6. ETH 진입판단용 캔들
        eth_candles = get_minute_candles(ETH_MARKET, unit=ETH_ENTRY_CANDLE_UNIT, count=30)

        # 7. 전략 컨텍스트
        strategy_context = _evaluate_strategy_context(btc_candles, btc_exit_candles, eth_candles)
        btc_filter = strategy_context["btc_filter"]
        if not btc_filter.get("ok"):
            _log_event("BTC_FILTER_FAIL", reason=btc_filter.get("reason"), detail_reason=(btc_filter.get("debug") or {}).get("detail_reason"), debug=btc_filter.get("debug"))
        btc_exit = strategy_context["btc_exit"]

        # 8. ETH 진입 신호 (현 단계에서는 ETH만 평가)
        eth_signal = _get_entry_signal_for_market(strategy_context, ETH_MARKET)
        if eth_signal.get("signal") == "SKIP":
            _log_event("ETH_FILTER_FAIL", reason=eth_signal.get("reason"), detail_reason=(eth_signal.get("debug") or {}).get("detail_reason"), entry_mode=eth_signal.get("entry_mode"), matched_conditions=eth_signal.get("matched_conditions"), total_conditions=eth_signal.get("total_conditions"), debug=eth_signal.get("debug"))

        state.update_strategy_status(btc_filter, eth_signal)

        # 9. 매 정각 hourly report
        if now.hour != last_hour:
            notify_hourly_report(state.get_daily_report())
            last_hour = now.hour

        # --- 진입 로직 ---
        for market in TRADE_MARKETS:
            ticker = tickers.get(market)
            if not ticker:
                continue
            broker = brokers[market]
            market_entry_signal = _get_entry_signal_for_market(strategy_context, market)
            if not broker.has_position():
                blocked_statuses = {"PAUSED", "CONFIRM_PENDING", "EMERGENCY_PENDING", "EMERGENCY_EXECUTING", "EMERGENCY_DONE"}
                if str(control_status).upper() in blocked_statuses:
                    log_event(
                        "ENTRY_BLOCKED_BY_CONTROL_STATE",
                        (
                            f"market={market} | status={control_status} | "
                            f"paused={(control_state or {}).get('paused')} | "
                            f"pending_signal={state.is_pending_signal(market)}"
                        )
                    )
                    continue
                # ignore 명령 처리
                if not state.can_send_signal(market):
                    cooldown_remaining = state.get_signal_cooldown_remaining(market)
                    if cooldown_remaining > 0:
                        log_event(
                            "ENTRY_BLOCKED_BY_SIGNAL_COOLDOWN",
                            (
                                f"market={market} | remaining_seconds={cooldown_remaining} | "
                                f"configured_cooldown_seconds={SIGNAL_COOLDOWN_SECONDS} | "
                                f"pending_signal={state.is_pending_signal(market)}"
                            )
                        )
                    continue
                # 진입 신호
                if market == ETH_MARKET and btc_filter.get("ok") and market_entry_signal.get("signal") == "BUY":
                    if live_entry_blocked_by_orphan_eth:
                        continue
                    if btc_exit.get("signal") == "EXIT":
                        btc_exit_debug = btc_exit.get("debug") or {}
                        state.clear_pending_signal(market)
                        _log_event(
                            "ENTRY_BLOCKED_BY_BTC_EXIT",
                            market=market,
                            btc_exit_reason=btc_exit.get("reason"),
                            btc_exit_debug={
                                "change": btc_exit_debug.get("change"),
                                "drop_percent": btc_exit_debug.get("drop_percent"),
                                "detail_reason": btc_exit_debug.get("detail_reason"),
                            },
                            eth_entry_reason=market_entry_signal.get("reason"),
                            entry_mode=market_entry_signal.get("entry_mode"),
                            pending_signal=state.is_pending_signal(market),
                        )
                        continue
                    # [VALIDATION] ENTRY_CHECK - 매수 검증
                    _log_event(
                        "ENTRY_CHECK",
                        market=market,
                        btc_filter_ok=btc_filter.get("ok"),
                        eth_signal=market_entry_signal.get("signal"),
                        entry_mode=market_entry_signal.get("entry_mode"),
                        can_send_signal=state.can_send_signal(market),
                        is_daily_halt=state.is_daily_halt(),
                    )
                    _log_event(
                        "ENTRY_CANDIDATE",
                        market=market,
                        entry_mode=market_entry_signal.get("entry_mode"),
                        entry_reason=market_entry_signal.get("reason"),
                        pending_signal=state.is_pending_signal(market),
                        has_position=broker.has_position(),
                    )
                    state.set_pending_signal(market, True)
                    if state.is_daily_halt():
                        _log_event("ENTRY_BLOCKED", market=market, reason="DAILY_HALT", pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                        state.set_pending_signal(market, False)
                        continue
                    current_open = sum(1 for b in brokers.values() if b.has_position())
                    risk_check = state.can_open_position(
                        MAX_OPEN_POSITIONS,
                        MAX_CONSECUTIVE_LOSSES,
                        REENTRY_COOLDOWN_SECONDS,
                        current_open_positions=current_open,
                        market=market,
                    )

                    if not risk_check["can_open"]:
                        if str(risk_check.get("reason", "")).startswith("REENTRY_COOLDOWN"):
                            log_event(
                                "ENTRY_BLOCKED_BY_REENTRY_COOLDOWN",
                                f"market={market} | reason={risk_check.get('reason')} | detail={risk_check.get('detail')}"
                            )
                        _log_event("ENTRY_BLOCKED", market=market, reason=risk_check['reason'], pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                        # [VALIDATION] ENTRY_FAIL_DETAIL - 진입 실패 상세 이유
                        _log_event(
                            "ENTRY_FAIL_DETAIL",
                            market=market,
                            reason=risk_check['reason'],
                            reason_detail=risk_check.get('detail', ''),
                            current_open=current_open,
                            max_open=MAX_OPEN_POSITIONS,
                            consecutive_losses=state.consecutive_losses,
                            max_consecutive=MAX_CONSECUTIVE_LOSSES,
                        )
                        state.set_pending_signal(market, False)
                    else:
                        # 실제 주문 가능한 금액 계산 (가용 현금 기준)
                        MIN_ORDER_KRW = 5000
                        if not DRY_RUN:
                            _sync_live_cash_from_exchange(state, broker)
                        fee_multiplier = 1 + (FEE_RATE / 100.0)
                        max_affordable_order = state.available_cash_krw / fee_multiplier if fee_multiplier > 0 else 0.0
                        actual_order_krw = min(BUY_AMOUNT_KRW, max_affordable_order)
                        
                        if actual_order_krw < MIN_ORDER_KRW:
                            _log_event("ENTRY_BLOCKED", market=market, reason="INSUFFICIENT_CASH", available_cash=state.available_cash_krw, min_required=MIN_ORDER_KRW, pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                            state.set_pending_signal(market, False)
                            continue
                        
                        trade_id = f"{market}_{int(time.time())}"
                        _log_event("BUY_SUBMIT", market=market, trade_id=trade_id, entry_mode=market_entry_signal.get("entry_mode"), entry_reason=market_entry_signal.get("reason"), entry_price=ticker.get("price"), order_amount=actual_order_krw, pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                        try:
                            buy_result = broker.buy(market, ticker["price"], actual_order_krw,
                                trade_id=trade_id,
                                entry_reason=market_entry_signal.get("reason"),
                                market_context={"btc_filter": btc_filter, "eth_signal": market_entry_signal},
                                entry_mode=market_entry_signal.get("entry_mode"),
                                entry_signal_snapshot=market_entry_signal.get("debug"),
                            )
                        except Exception as e:
                            log_event(
                                "BUY_FAIL",
                                (
                                    f"market={market} | trade_id={trade_id} | reason=EXCEPTION | msg={str(e)} | "
                                    f"pending_signal={state.is_pending_signal(market)} | has_position={broker.has_position()}"
                                )
                            )
                            state.set_pending_signal(market, False)
                            continue

                        if buy_result.get("ok"):
                            state.register_signal_timestamp(market, time.time())
                            entry_time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            applied_entry_price = float(buy_result.get("applied_entry_price") or ticker["price"])
                            buy_qty = float(buy_result.get("qty") or 0.0)
                            spent_krw = buy_result.get("spent_krw")
                            if spent_krw is None:
                                invested_krw = (buy_qty * applied_entry_price) if buy_qty > 0 else float(BUY_AMOUNT_KRW or 0.0)
                            else:
                                invested_krw = float(spent_krw or 0.0)
                            buy_fee_krw = float(buy_result.get("buy_fee_krw", buy_result.get("fee_krw", 0.0)) or 0.0)
                            if DRY_RUN:
                                state.update_cash_on_buy(invested_krw, buy_fee_krw)
                            else:
                                _sync_live_cash_from_exchange(state, broker)
                            entry_reason = market_entry_signal.get("reason")
                            market_context = {"btc_filter": btc_filter, "eth_signal": market_entry_signal}
                            if broker.position is not None:
                                broker.position["trade_id"] = trade_id
                                entry_ts = _parse_entry_ts(broker.position)
                                broker.position["entry_protection_until_ts"] = float(
                                    broker.position.get("entry_protection_until_ts", entry_ts + float(ENTRY_PROTECTION_SECONDS))
                                )
                                broker.position.setdefault("highest_price", applied_entry_price)
                                broker.position.setdefault("lowest_price_after_entry", applied_entry_price)
                            state.update_market_state(
                                market=market,
                                price=ticker["price"],
                                position=broker.position,
                                sl_pct=STOP_LOSS_PERCENT,
                                tp_pct=TAKE_PROFIT_PERCENT,
                            )
                            trade = {
                                "trade_id": trade_id,
                                "market": market,
                                "qty": float(buy_result.get("qty") or 0.0),
                                "applied_entry_price": applied_entry_price,
                                "entry_price": applied_entry_price,
                                "actual_entry_price": applied_entry_price,
                                "entry_time": entry_time_str,
                                "entry_ts": float((broker.position or {}).get("entry_ts", time.time()) or time.time()),
                                "entry_protection_until_ts": float((broker.position or {}).get("entry_protection_until_ts", time.time()) or time.time()),
                                "entry_mode": market_entry_signal.get("entry_mode"),
                                "entry_signal_snapshot": market_entry_signal.get("debug"),
                                "entry_reason": entry_reason,
                                "market_context": market_context,
                                "mfe_pct": 0.0,
                                "mae_pct": 0.0,
                                "highest_price": applied_entry_price,
                                "lowest_price_after_entry": applied_entry_price,
                                "closed": False,
                                "execution_log": [],
                            }
                            buy_fee_krw = float(buy_result.get("buy_fee_krw", buy_result.get("fee_krw", 0.0)) or 0.0)
                            filled_qty = float(buy_result.get("filled_qty", buy_result.get("qty", 0.0)) or 0.0)
                            trade_logger.append_trade({
                                "trade_id": trade_id,
                                "market": market,
                                "entry_time": entry_time_str,
                                "entry_ts": float((broker.position or {}).get("entry_ts", time.time()) or time.time()),
                                "entry_protection_until_ts": float((broker.position or {}).get("entry_protection_until_ts", time.time()) or time.time()),
                                "entry_price": applied_entry_price,
                                "actual_entry_price": applied_entry_price,
                                "qty": filled_qty,
                                "remaining_qty": filled_qty,
                                "fee_krw": buy_result.get("fee_krw", 0.0),
                                "buy_fee_krw": buy_fee_krw,
                                "partial_exits": [],
                                "partial_exit_count": 0,
                                "realized_pnl_krw": 0.0,
                                "realized_sell_fee_krw": 0.0,
                                "recovered_cash_krw": 0.0,
                                "entry_reason": entry_reason,
                                "entry_mode": market_entry_signal.get("entry_mode"),
                                "entry_signal_snapshot": market_entry_signal.get("debug", {}),
                                "market_context": market_context,
                                "mfe_pct": 0.0,
                                "mae_pct": 0.0,
                                "highest_price": applied_entry_price,
                                "lowest_price_after_entry": applied_entry_price,
                                "closed": False,
                            })
                            notify_buy(
                                market=market,
                                entry_price=ticker["price"],
                                amount_krw=invested_krw,
                                sl_pct=STOP_LOSS_PERCENT,
                                tp_pct=TAKE_PROFIT_PERCENT,
                                applied_entry_price=buy_result.get("applied_entry_price"),
                                fee_krw=buy_result.get("fee_krw", 0),
                                entry_reason=entry_reason,
                                market_context=market_context,
                                trade_id=trade_id,
                                qty=buy_result.get("qty", 0.0),
                                entry_checklist=market_entry_signal.get("entry_checklist", {}),
                                matched_conditions=market_entry_signal.get("matched_conditions", 0),
                                total_conditions=market_entry_signal.get("total_conditions", 0),
                            )
                            state.add_execution_log({
                                "side": "BUY",
                                "market": market,
                                "time": entry_time_str,
                                "entry_time": entry_time_str,
                                "trade_id": trade_id,
                                "entry_price": applied_entry_price,
                                "applied_entry_price": applied_entry_price,
                                "qty": float(buy_result.get("qty") or 0.0),
                                "entry_mode": market_entry_signal.get("entry_mode"),
                                "entry_reason": entry_reason,
                            })
                            state.set_pending_signal(market, False)
                            log_event(
                                "BUY_OK",
                                (
                                    f"market={market} | trade_id={trade_id} | entry_mode={market_entry_signal.get('entry_mode')} | "
                                    f"entry_reason={entry_reason} | qty={buy_result.get('qty')} | "
                                    f"remaining_qty={(broker.position or {}).get('remaining_qty')} | entry_price={applied_entry_price} | "
                                    f"pending_signal={state.is_pending_signal(market)} | has_position={broker.has_position()}"
                                )
                            )
                            just_entered_markets.add(market)
                        else:
                            state.set_pending_signal(market, False)
                            log_event(
                                "BUY_FAIL",
                                (
                                    f"market={market} | trade_id={trade_id} | msg={buy_result.get('msg')} | "
                                    f"pending_signal={state.is_pending_signal(market)} | has_position={broker.has_position()}"
                                )
                            )
            else:
                # 보유 상태에서 신호 pending이 남아 재진입이 막히지 않도록 정리
                state.set_pending_signal(market, False)

        # --- 청산 로직 ---
        for market in TRADE_MARKETS:
            broker = brokers[market]
            if market in just_entered_markets and broker.has_position():
                pos = broker.position or {}
                _log_event(
                    "EXIT_SKIPPED_JUST_ENTERED",
                    market=market,
                    trade_id=pos.get("trade_id", ""),
                    reason="JUST_ENTERED_SAME_LOOP",
                )
                continue
            if not broker.has_position():
                continue
            position = broker.position
            now_ts = time.time()
            entry_ts = _parse_entry_ts(position)
            entry_protection_until_ts = float(position.get("entry_protection_until_ts", entry_ts + float(ENTRY_PROTECTION_SECONDS)) or (entry_ts + float(ENTRY_PROTECTION_SECONDS)))
            position["entry_protection_until_ts"] = entry_protection_until_ts
            hold_seconds_now = max(0, int(now_ts - entry_ts))
            entry_protection_active = now_ts < entry_protection_until_ts
            trade_id = str(position.get("trade_id") or "") if isinstance(position, dict) else ""
            if not trade_id:
                # backward compatibility: 구버전 포지션에서만 제한적 fallback
                trade_id = f"{market}_{int(time.mktime(time.strptime(position['entry_time'], '%Y-%m-%d %H:%M:%S')))}"
                if isinstance(position, dict):
                    position["trade_id"] = trade_id

            trade = trade_logger.get_trade(trade_id)
            if not trade:
                _log_event("TRADE_LOG_MISS", market=market, trade_id=trade_id, source="trade_logger")
                trade = {
                    "trade_id": trade_id,
                    "market": market,
                    "entry_time": position.get("entry_time", ""),
                    "entry_price": float(position.get("entry_price") or 0.0),
                    "actual_entry_price": float(position.get("actual_entry_price") or position.get("entry_price") or 0.0),
                    "qty": float(position.get("remaining_qty") or position.get("qty") or 0.0),
                    "entry_mode": "",
                    "entry_reason": position.get("entry_reason", ""),
                    "market_context": position.get("market_context", {}),
                    "closed": False,
                    "execution_log": [],
                }
            market_ticker = tickers.get(market)
            current_price = market_ticker.get("price") if isinstance(market_ticker, dict) else None
            if current_price is None:
                _log_event(
                    "EXIT_SKIPPED_TICKER_MISSING",
                    market=market,
                    trade_id=trade_id,
                    has_position=broker.has_position(),
                )
                continue
            state.update_market_state(
                market=market,
                price=current_price,
                position=broker.position,
                sl_pct=STOP_LOSS_PERCENT,
                tp_pct=TAKE_PROFIT_PERCENT,
            )

            entry_for_exit = position.get("actual_entry_price", position.get("entry_price", 0.0))
            pnl_pct_now = pct_change(entry_for_exit, current_price) if entry_for_exit else 0.0
            partial_taken_now = bool(position.get("partial_taken", False))
            breakeven_armed_now = bool(position.get("breakeven_armed", False))
            highest_now = float(position.get("highest_price", current_price) or current_price)
            trailing_drawdown_now = pct_change(highest_now, current_price)

            hard_stop = check_eth_hard_stop(position, current_price)
            btc_exit_for_check = check_btc_market_exit(btc_exit_candles) if market == ETH_MARKET else {"signal": "NONE", "reason": "BTC_MARKET_EXIT_NONE", "debug": {}}
            btc_exit_for_check["triggered"] = btc_exit_for_check.get("signal") == "EXIT"
            time_stop = check_time_stop(
                position,
                current_price,
                eth_entry_result=eth_signal if market == ETH_MARKET else None,
                btc_filter_result=btc_filter if market == ETH_MARKET else None,
            )
            time_stop["triggered"] = time_stop.get("signal") == "EXIT"

            if time_stop.get("reason") == "TIME_STOP_DEFERRED_ENTRY_VALID":
                if not position.get("_time_stop_deferred_logged"):
                    _log_event(
                        "TIME_STOP_DEFERRED",
                        market=market,
                        trade_id=trade_id,
                        pnl_pct=round(pnl_pct_now, 4),
                        elapsed_min=(time_stop.get("debug") or {}).get("elapsed_minutes"),
                        btc_filter_ok=(time_stop.get("debug") or {}).get("btc_filter_ok"),
                        eth_signal=(time_stop.get("debug") or {}).get("eth_signal"),
                        current_matched=(time_stop.get("debug") or {}).get("current_matched_conditions"),
                        entry_matched=(time_stop.get("debug") or {}).get("entry_matched_conditions"),
                        required_matched=(time_stop.get("debug") or {}).get("required_matched_conditions"),
                    )
                    position["_time_stop_deferred_logged"] = True
            else:
                position["_time_stop_deferred_logged"] = False
            partial = check_partial_take_profit(position, current_price)

            exit_checklist = _build_exit_checklist(
                hard_stop_res=hard_stop,
                btc_exit_res=btc_exit_for_check,
                time_stop_res=time_stop,
                partial_res=partial,
                pnl_pct=pnl_pct_now,
                partial_taken=partial_taken_now,
                breakeven_armed=breakeven_armed_now,
                trailing_drawdown=trailing_drawdown_now,
            )
            state.update_exit_status("", exit_checklist, {})
            # 1. MFE/MAE 갱신
            if position.get("highest_price") is None:
                position["highest_price"] = position.get("actual_entry_price", current_price)
            if position.get("lowest_price_after_entry") is None:
                position["lowest_price_after_entry"] = position.get("actual_entry_price", current_price)
            trailing_debug = update_trailing_high(broker.position, current_price)
            trade["mfe_pct"] = trailing_debug["mfe_pct"]
            trade["mae_pct"] = trailing_debug["mae_pct"]
            trade["highest_price"] = float(position.get("highest_price", current_price) or current_price)
            trade["lowest_price_after_entry"] = float(position.get("lowest_price_after_entry", current_price) or current_price)
            if trade_id:
                state.update_position_journal_metrics(trade_id, trade["mfe_pct"], trade["mae_pct"])
            mfe_pullback = check_mfe_pullback_exit(position, current_price)
            mae_fail = check_mae_fail_exit(position, current_price)
            # 2. BREAKEVEN_ARM_PERCENT 도달 시
            if not broker.position.get("breakeven_armed") and trade["mfe_pct"] >= BREAKEVEN_ARM_PERCENT:
                broker.position["breakeven_armed"] = True
            # 3. ETH 하드손절
            if hard_stop["triggered"]:
                # [VALIDATION] EXIT_CHECK - 매도 검증 (하드손절)
                remaining = position.get("remaining_qty", position.get("qty", 0.0))
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="ETH_HARD_STOP",
                    remaining_qty=round(float(remaining or 0.0), 6),
                    pnl_pct=round(pnl_pct_now, 4),
                    current_price=current_price,
                )
                trade["exit_reason"] = "ETH_HARD_STOP"
                _log_event("FINAL_EXIT_ATTEMPT", market=market, trade_id=trade_id, exit_reason=trade.get("exit_reason"), qty=position.get("remaining_qty", position.get("qty")), entry_price=position.get("actual_entry_price"), exit_price=current_price, pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                sell_result = broker.sell(current_price)
                _process_sell_result(market, broker, sell_result, trade, is_final=True, exit_context=hard_stop.get("debug", {}), exit_checklist=exit_checklist)
                continue
            # 4. BTC 시장이탈 청산
            if partial["triggered"]:
                # [VALIDATION] EXIT_CHECK - 매도 검증 (BTC 시장 이탈)
                remaining = position.get("remaining_qty", position.get("qty", 0.0))
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="PARTIAL_TAKE_PROFIT",
                    remaining_qty=round(float(remaining or 0.0), 6),
                    pnl_pct=round(pnl_pct_now, 4),
                    sell_ratio=partial.get("sell_ratio"),
                    current_price=current_price,
                )
                trade["exit_reason"] = "PARTIAL_TAKE_PROFIT"
                _log_event("PARTIAL_EXIT_ATTEMPT", market=market, trade_id=trade_id, exit_reason=trade.get("exit_reason"), qty=position.get("remaining_qty", position.get("qty")), entry_price=position.get("actual_entry_price"), exit_price=current_price, pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                sell_result = broker.sell_partial(current_price, partial["sell_ratio"])
                partial_context = dict(partial.get("debug", {}) or {})
                partial_context["sell_ratio"] = partial.get("sell_ratio")
                _process_sell_result(market, broker, sell_result, trade, is_final=False, exit_context=partial_context, exit_checklist=exit_checklist)
                continue
            # 5. 본전보호 청산 (진입 보호시간 내 비활성)
            if entry_protection_active and broker.position.get("breakeven_armed") and current_price <= broker.position["actual_entry_price"]:
                log_event(
                    "EXIT_BLOCKED_BY_ENTRY_PROTECTION",
                    (
                        f"market={market} | trade_id={trade_id} | reason=BREAKEVEN_STOP | "
                        f"hold_seconds={hold_seconds_now} | protection_remaining={max(0, int(entry_protection_until_ts - now_ts))}"
                    )
                )
            elif broker.position.get("breakeven_armed") and current_price <= broker.position["actual_entry_price"]:
                # [VALIDATION] EXIT_CHECK - 매도 검증 (본전보호)
                remaining = position.get("remaining_qty", position.get("qty", 0.0))
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="BREAKEVEN_STOP",
                    remaining_qty=round(float(remaining or 0.0), 6),
                    pnl_pct=round(pnl_pct_now, 4),
                    current_price=current_price,
                    entry_price=broker.position.get("actual_entry_price"),
                )
                trade["exit_reason"] = "BREAKEVEN_STOP"
                _be_pnl = pct_change(broker.position.get("actual_entry_price"), current_price)
                breakeven_context = {"pnl_pct": round(_be_pnl, 4)}
                _log_event("FINAL_EXIT_ATTEMPT", market=market, trade_id=trade_id, exit_reason=trade.get("exit_reason"), qty=position.get("remaining_qty", position.get("qty")), entry_price=position.get("actual_entry_price"), exit_price=current_price, pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                sell_result = broker.sell(current_price)
                _process_sell_result(market, broker, sell_result, trade, is_final=True, exit_context=breakeven_context, exit_checklist=exit_checklist)
                continue
            # 8. trailing high 갱신 (이미 위에서)
            # 9. partial 이후 트레일링 스탑
            if broker.position.get("partial_taken", 0) > 0:
                pos = broker.position
                price = current_price
                highest_price = float(pos.get("highest_price", price) or price)
                drawdown = pct_change(highest_price, price)

                pnl_pct_now = pct_change(
                    pos.get("actual_entry_price", pos.get("entry_price", 0.0)),
                    price
                )

                # 최소 수익 확보 이후에만 트레일링 발동
                if entry_protection_active and pnl_pct_now >= 1.0 and drawdown <= -TRAILING_STOP_PERCENT:
                    log_event(
                        "EXIT_BLOCKED_BY_ENTRY_PROTECTION",
                        (
                            f"market={market} | trade_id={trade_id} | reason=TRAILING_STOP | "
                            f"hold_seconds={hold_seconds_now} | protection_remaining={max(0, int(entry_protection_until_ts - now_ts))}"
                        )
                    )
                elif pnl_pct_now >= 1.0 and drawdown <= -TRAILING_STOP_PERCENT:
                    # [VALIDATION] EXIT_CHECK - 매도 검증 (트레일링 스탑)
                    remaining = position.get("remaining_qty", position.get("qty", 0.0))
                    _log_event(
                        "EXIT_CHECK",
                        market=market,
                        trade_id=trade_id,
                        reason="TRAILING_STOP",
                        remaining_qty=round(float(remaining or 0.0), 6),
                        pnl_pct=round(pnl_pct_now, 4),
                        drawdown_pct=round(drawdown, 4),
                        current_price=current_price,
                    )
                    trade["exit_reason"] = "TRAILING_STOP"
                    trailing_context = {
                        "drawdown_pct": round(drawdown, 4),
                        "trailing_stop_percent": TRAILING_STOP_PERCENT,
                    }
                    _log_event("FINAL_EXIT_ATTEMPT", market=market, trade_id=trade_id, exit_reason=trade.get("exit_reason"), qty=position.get("remaining_qty", position.get("qty")), entry_price=position.get("actual_entry_price"), exit_price=current_price, pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                    sell_result = broker.sell(current_price)
                    _process_sell_result(market, broker, sell_result, trade, is_final=True, exit_context=trailing_context, exit_checklist=exit_checklist)
                    continue
            # 10. partial 이후 손익 0 이하 본전청산
            if entry_protection_active and broker.position.get("partial_taken", 0) > 0 and current_price <= broker.position["actual_entry_price"]:
                log_event(
                    "EXIT_BLOCKED_BY_ENTRY_PROTECTION",
                    (
                        f"market={market} | trade_id={trade_id} | reason=PARTIAL_BREAKEVEN_STOP | "
                        f"hold_seconds={hold_seconds_now} | protection_remaining={max(0, int(entry_protection_until_ts - now_ts))}"
                    )
                )
            elif broker.position.get("partial_taken", 0) > 0 and current_price <= broker.position["actual_entry_price"]:
                # [VALIDATION] EXIT_CHECK - 매도 검증 (Partial 이후 본전손실)
                remaining = position.get("remaining_qty", position.get("qty", 0.0))
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="PARTIAL_BREAKEVEN_STOP",
                    remaining_qty=round(float(remaining or 0.0), 6),
                    pnl_pct=round(pnl_pct_now, 4),
                    current_price=current_price,
                    entry_price=broker.position.get("actual_entry_price"),
                )
                trade["exit_reason"] = "BREAKEVEN_STOP"
                _be2_pnl = pct_change(broker.position.get("actual_entry_price"), current_price)
                breakeven2_context = {"pnl_pct": round(_be2_pnl, 4)}
                _log_event("FINAL_EXIT_ATTEMPT", market=market, trade_id=trade_id, exit_reason=trade.get("exit_reason"), qty=position.get("remaining_qty", position.get("qty")), entry_price=position.get("actual_entry_price"), exit_price=current_price, pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                sell_result = broker.sell(current_price)
                _process_sell_result(market, broker, sell_result, trade, is_final=True, exit_context=breakeven2_context, exit_checklist=exit_checklist)
                continue
            # 11. 시간손절
            if time_stop["signal"] == "EXIT":
                # [VALIDATION] EXIT_CHECK - 매도 검증 (시간손절)
                remaining = position.get("remaining_qty", position.get("qty", 0.0))
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="TIME_STOP",
                    remaining_qty=round(float(remaining or 0.0), 6),
                    pnl_pct=round(pnl_pct_now, 4),
                    current_price=current_price,
                )
                trade["exit_reason"] = "TIME_STOP_EXIT"
                _log_event("FINAL_EXIT_ATTEMPT", market=market, trade_id=trade_id, exit_reason=trade.get("exit_reason"), qty=position.get("remaining_qty", position.get("qty")), entry_price=position.get("actual_entry_price"), exit_price=current_price, pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                sell_result = broker.sell(current_price)
                _process_sell_result(market, broker, sell_result, trade, is_final=True, exit_context=time_stop.get("debug", {}), exit_checklist=exit_checklist)
                continue
            # 12. BTC 시장이탈 청산 (진입 보호 + 최소 보유시간 가드 적용)
            if btc_exit.get("signal") == "EXIT":
                if not broker.has_position():
                    log_event(
                        "EXIT_SKIPPED_NO_POSITION",
                        f"market={market} | reason=NO_POSITION"
                    )
                    continue
                if entry_protection_active:
                    log_event(
                        "EXIT_BLOCKED_BY_ENTRY_PROTECTION",
                        (
                            f"market={market} | trade_id={trade_id} | reason=BTC_MARKET_EXIT | "
                            f"hold_seconds={hold_seconds_now} | protection_remaining={max(0, int(entry_protection_until_ts - now_ts))}"
                        )
                    )
                    continue
                if hold_seconds_now < MIN_HOLD_SECONDS_FOR_BTC_EXIT:
                    log_event(
                        "EXIT_BLOCKED_BY_MIN_HOLD",
                        (
                            f"market={market} | trade_id={trade_id} | reason=BTC_MARKET_EXIT | "
                            f"hold_seconds={hold_seconds_now} | min_hold_seconds={MIN_HOLD_SECONDS_FOR_BTC_EXIT}"
                        )
                    )
                    continue
                log_event(
                    "EXIT_EXECUTED",
                    (
                        f"market={market} | trade_id={trade_id} | "
                        f"reason={btc_exit.get('reason')} | hold_seconds={hold_seconds_now}"
                    )
                )
                remaining = position.get("remaining_qty", position.get("qty", 0.0))
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="BTC_MARKET_EXIT",
                    remaining_qty=round(float(remaining or 0.0), 6),
                    pnl_pct=round(pnl_pct_now, 4),
                    current_price=current_price,
                )
                trade["exit_reason"] = btc_exit.get("reason")
                _log_event("FINAL_EXIT_ATTEMPT", market=market, trade_id=trade_id, exit_reason=trade.get("exit_reason"), qty=position.get("remaining_qty", position.get("qty")), entry_price=position.get("actual_entry_price"), exit_price=current_price, pending_signal=state.is_pending_signal(market), has_position=broker.has_position())
                sell_result = broker.sell(current_price)
                _process_sell_result(market, broker, sell_result, trade, is_final=True, exit_context=btc_exit.get("debug", {}), exit_checklist=exit_checklist)
                continue
            # 13. 일반 STOP_LOSS
            if pnl_pct_now <= -STOP_LOSS_PERCENT:
                trade["exit_reason"] = "STOP_LOSS"
                stop_context = {
                    "pnl_pct": round(pnl_pct_now, 4),
                    "stop_loss_percent": STOP_LOSS_PERCENT,
                }
                remaining = position.get("remaining_qty", position.get("qty", 0.0))
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="STOP_LOSS",
                    remaining_qty=round(float(remaining or 0.0), 6),
                    pnl_pct=round(pnl_pct_now, 4),
                    current_price=current_price,
                )
                _log_event(
                    "FINAL_EXIT_ATTEMPT",
                    market=market,
                    trade_id=trade_id,
                    exit_reason=trade.get("exit_reason"),
                    qty=position.get("remaining_qty", position.get("qty")),
                    entry_price=position.get("actual_entry_price"),
                    exit_price=current_price,
                    pending_signal=state.is_pending_signal(market),
                    has_position=broker.has_position(),
                )
                sell_result = broker.sell(current_price)
                _process_sell_result(
                    market,
                    broker,
                    sell_result,
                    trade,
                    is_final=True,
                    exit_context=stop_context,
                    exit_checklist=exit_checklist,
                )
                continue
            # 14. MFE 되밀림 보조 청산
            if mfe_pullback.get("triggered"):
                trade["exit_reason"] = mfe_pullback.get("reason")
                mfe_pullback_context = dict(mfe_pullback.get("debug", {}) or {})
                remaining = position.get("remaining_qty", position.get("qty", 0.0))
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="MFE_PULLBACK_EXIT",
                    remaining_qty=round(float(remaining or 0.0), 6),
                    pnl_pct=round(pnl_pct_now, 4),
                    mfe_pct=round(float(trade.get("mfe_pct") or 0.0), 4),
                    mae_pct=round(float(trade.get("mae_pct") or 0.0), 4),
                    current_price=current_price,
                    debug=mfe_pullback_context,
                )
                log_event(
                    "EXIT_EXECUTED",
                    (
                        f"market={market} | trade_id={trade_id} | reason=MFE_PULLBACK_EXIT | "
                        f"current_pnl_pct={round(pnl_pct_now, 4)} | mfe_pct={round(float(trade.get('mfe_pct') or 0.0), 4)} | "
                        f"mae_pct={round(float(trade.get('mae_pct') or 0.0), 4)} | debug={mfe_pullback_context}"
                    )
                )
                _log_event(
                    "FINAL_EXIT_ATTEMPT",
                    market=market,
                    trade_id=trade_id,
                    exit_reason=trade.get("exit_reason"),
                    qty=position.get("remaining_qty", position.get("qty")),
                    entry_price=position.get("actual_entry_price"),
                    exit_price=current_price,
                    pending_signal=state.is_pending_signal(market),
                    has_position=broker.has_position(),
                )
                sell_result = broker.sell(current_price)
                _process_sell_result(
                    market,
                    broker,
                    sell_result,
                    trade,
                    is_final=True,
                    exit_context=mfe_pullback_context,
                    exit_checklist=exit_checklist,
                )
                continue
            # 15. MAE 심화 보조 청산
            if mae_fail.get("triggered"):
                trade["exit_reason"] = mae_fail.get("reason")
                mae_fail_context = dict(mae_fail.get("debug", {}) or {})
                remaining = position.get("remaining_qty", position.get("qty", 0.0))
                _log_event(
                    "EXIT_CHECK",
                    market=market,
                    trade_id=trade_id,
                    reason="MAE_FAIL_EXIT",
                    remaining_qty=round(float(remaining or 0.0), 6),
                    pnl_pct=round(pnl_pct_now, 4),
                    mfe_pct=round(float(trade.get("mfe_pct") or 0.0), 4),
                    mae_pct=round(float(trade.get("mae_pct") or 0.0), 4),
                    current_price=current_price,
                    debug=mae_fail_context,
                )
                log_event(
                    "EXIT_EXECUTED",
                    (
                        f"market={market} | trade_id={trade_id} | reason=MAE_FAIL_EXIT | "
                        f"current_pnl_pct={round(pnl_pct_now, 4)} | mfe_pct={round(float(trade.get('mfe_pct') or 0.0), 4)} | "
                        f"mae_pct={round(float(trade.get('mae_pct') or 0.0), 4)} | debug={mae_fail_context}"
                    )
                )
                _log_event(
                    "FINAL_EXIT_ATTEMPT",
                    market=market,
                    trade_id=trade_id,
                    exit_reason=trade.get("exit_reason"),
                    qty=position.get("remaining_qty", position.get("qty")),
                    entry_price=position.get("actual_entry_price"),
                    exit_price=current_price,
                    pending_signal=state.is_pending_signal(market),
                    has_position=broker.has_position(),
                )
                sell_result = broker.sell(current_price)
                _process_sell_result(
                    market,
                    broker,
                    sell_result,
                    trade,
                    is_final=True,
                    exit_context=mae_fail_context,
                    exit_checklist=exit_checklist,
                )
                continue

        # 일일 손실 한도 초과 시
        daily_halt_now = state.get_daily_loss_pct() <= -DAY_MAX_LOSS_PERCENT
        if daily_halt_now:
            state.daily_halt = True
            if not last_daily_halt_notified:
                notify_daily_loss_halt(state.get_daily_report())
                last_daily_halt_notified = True
        else:
            last_daily_halt_notified = False

        error_count = 0  # 정상 루프면 에러 카운트 리셋

    except requests.Timeout:
        error_count += 1
        print("[Timeout] 네트워크 타임아웃")
    except requests.ConnectionError:
        error_count += 1
        print("[ConnectionError] 네트워크 연결 오류")
    except Exception as e:
        error_count += 1
        print("[Exception]", str(e))
        traceback.print_exc()
    if error_count >= 3:
        state.set_bot_running(False)
        notify_critical("자동매매 봇 연속 에러로 중단됨")
        break
    time.sleep(POLL_INTERVAL_SECONDS)
