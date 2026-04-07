import math
# strategy.py

from utils import pct_change
from config import (
    PUMP_THRESHOLD_PERCENT, MIN_UP_CANDLES, ENTRY_SPEED_TICKS, MIN_TICK_SPEED_PERCENT,
    RECENT_SPIKE_TICKS, MAX_RECENT_SPIKE_PERCENT, ETH_UPPER_WICK_RATIO_LIMIT, BTC_WICK_MIN_BODY_RATIO, BTC_WICK_ABS_LIMIT_RATIO,
    ETH_VOLUME_LOOKBACK, ETH_VOLUME_SPIKE_MULTIPLIER, BTC_FILTER_ENABLED, ENTRY_RELAX_MODE, ENTRY_RELAXED_MIN_UP_CANDLES,
    ENTRY_RELAXED_MIN_TICK_SPEED_PERCENT, ENTRY_RELAXED_VOLUME_MULTIPLIER, ENTRY_RELAXED_PUMP_THRESHOLD_PERCENT, ENTRY_RELAXED_MAX_RECENT_SPIKE_PERCENT,
    RELAXED_REQUIRE_POSITIVE_CHANGE, RELAXED_REQUIRE_RISE_OR_SPEED,
    ENABLE_MFE_PULLBACK_EXIT, MFE_PULLBACK_ARM_PERCENT, MFE_PULLBACK_GIVEBACK_PERCENT,
    ENABLE_MAE_FAIL_EXIT, MAE_FAIL_STOP_PERCENT,
)

def _to_float(x, default=0.0):
    try:
        return float(x)
    except Exception:
        return default

def _closed_candles(candles):
    # Upbit minute candles are newest -> oldest; exclude in-progress candle then normalize to oldest -> newest.
    return list(reversed(candles[1:])) if len(candles) > 1 else []

def _close_prices_from_closed(candles):
    return [_to_float(c.get('trade_price')) for c in _closed_candles(candles)]

def _signal_matched_conditions(signal_like):
    if not isinstance(signal_like, dict):
        return 0
    try:
        direct = signal_like.get("matched_conditions")
        if direct is not None:
            return int(direct or 0)
    except Exception:
        pass
    debug = signal_like.get("debug")
    if isinstance(debug, dict):
        try:
            return int(debug.get("matched_conditions") or 0)
        except Exception:
            return 0
    return 0


def _should_defer_time_stop(position, pnl_pct, elapsed_min, eth_entry_result=None, btc_filter_result=None):
    from config import TIME_STOP_MINUTES, TIME_STOP_MAX_DEFER_MINUTES, TIME_STOP_DEFER_MAX_LOSS_PERCENT

    btc_ok = bool((btc_filter_result or {}).get("ok", (btc_filter_result or {}).get("passed", False)))
    eth_signal = (eth_entry_result or {}).get("signal")
    current_matched = _signal_matched_conditions(eth_entry_result)

    entry_snapshot = position.get("entry_signal_snapshot") or {}
    entry_matched = _signal_matched_conditions(entry_snapshot)

    # 너무 느슨해지지 않게 최소 4개는 유지
    required_matched = max(4, entry_matched - 1) if entry_matched > 0 else 4

    entry_strength_ok = btc_ok and eth_signal == "BUY" and current_matched >= required_matched

    defer_elapsed_minutes = max(0.0, float(elapsed_min) - float(TIME_STOP_MINUTES))
    blocked_by_max_elapsed = defer_elapsed_minutes >= float(TIME_STOP_MAX_DEFER_MINUTES)
    blocked_by_loss = float(pnl_pct) <= -float(TIME_STOP_DEFER_MAX_LOSS_PERCENT)
    blocked_by_entry_weak = not entry_strength_ok

    should_hold = (not blocked_by_max_elapsed) and (not blocked_by_loss) and (not blocked_by_entry_weak)

    return should_hold, {
        "btc_filter_ok": btc_ok,
        "eth_signal": eth_signal,
        "current_matched_conditions": current_matched,
        "entry_matched_conditions": entry_matched,
        "required_matched_conditions": required_matched,
        "defer_elapsed_minutes": round(defer_elapsed_minutes, 2),
        "max_defer_minutes": float(TIME_STOP_MAX_DEFER_MINUTES),
        "defer_loss_limit_percent": float(TIME_STOP_DEFER_MAX_LOSS_PERCENT),
        "defer_blocked_by_max_elapsed": blocked_by_max_elapsed,
        "defer_blocked_by_loss": blocked_by_loss,
        "defer_blocked_by_entry_weak": blocked_by_entry_weak,
    }

def calc_upper_wick_ratio(candle):
    high = _to_float(candle.get('high_price'))
    close = _to_float(candle.get('trade_price'))
    open_ = _to_float(candle.get('opening_price'))
    if high == 0:
        return 0.0
    upper = max(0.0, high - max(close, open_))
    body = abs(close - open_)
    body_min_epsilon = 1e-8
    ratio = upper / max(body, body_min_epsilon)
    if not math.isfinite(ratio):
        return 999.0
    return min(ratio, 999.0)

def has_long_upper_wick(candle, limit):
    return calc_upper_wick_ratio(candle) > limit

def calc_ma(prices, period):
    if len(prices) < period:
        return sum(prices) / max(1, len(prices))
    return sum(prices[-period:]) / period

def has_consecutive_rise(prices, n):
    if len(prices) < n + 1:
        return False
    for i in range(-n, 0):
        if prices[i] <= prices[i-1]:
            return False
    return True

def has_min_entry_speed(prices, ticks, min_pct):
    if len(prices) < ticks + 1:
        return False
    change = pct_change(prices[-ticks-1], prices[-1])
    return change >= min_pct

def is_too_fast_spike(prices, ticks, max_pct):
    if len(prices) < ticks + 1:
        return False
    change = abs(pct_change(prices[-ticks-1], prices[-1]))
    return change > max_pct

def is_volume_ok(volumes, lookback, multiplier):
    if len(volumes) < lookback + 1:
        return False, 1.0
    recent = volumes[-1]
    ma = sum(volumes[-lookback-1:-1]) / lookback
    ratio = recent / (ma + 1e-8)
    return ratio >= multiplier, ratio

def check_btc_market_filter(btc_15m_candles):
    debug = {}
    if not BTC_FILTER_ENABLED:
        debug["detail_reason"] = "BTC_FILTER_DISABLED"
        return {"ok": True, "passed": True, "reason": "BTC_FILTER_OFF", "debug": debug}
    closed = _closed_candles(btc_15m_candles)
    if len(closed) < 3:
        debug["detail_reason"] = "BTC_CANDLE_INSUFFICIENT"
        return {"ok": False, "passed": False, "reason": "BTC_CANDLE_SHORT", "debug": debug}
    c0, c1, c2 = closed[-1], closed[-2], closed[-3]
    open_ = _to_float(c0.get('opening_price'))
    close = _to_float(c0.get('trade_price'))
    change = pct_change(open_, close)
    debug.update({"change": change})
    if change <= -3.0:
        debug["detail_reason"] = "BTC_CHANGE_BELOW_CRASH_THRESHOLD"
        return {"ok": False, "passed": False, "reason": "BTC_CRASH", "debug": debug}
    debug["detail_reason"] = "BTC_FILTER_PASSED"
    return {"ok": True, "passed": True, "reason": "BTC_OK", "debug": debug}

# --- 청산 관련 함수들 ---
def check_btc_market_exit(btc_15m_candles):
    from config import BTC_MA_PERIOD, BTC_VOLATILITY_LOOKBACK, BTC_VOLATILITY_EXIT_MULTIPLIER, BTC_FIXED_EXIT_DROP_PERCENT
    debug = {}
    need_closed = max(BTC_MA_PERIOD, BTC_VOLATILITY_LOOKBACK) + 1
    closed = _closed_candles(btc_15m_candles)
    if len(closed) < need_closed:
        return {"signal": "NONE", "reason": "BTC_CANDLE_SHORT", "debug": {"need_closed": need_closed, "got": len(closed)}}
    closes = [_to_float(c.get('trade_price')) for c in closed]
    ma_value = sum(closes[-BTC_MA_PERIOD:]) / BTC_MA_PERIOD
    latest = closed[-1]
    latest_open = _to_float(latest.get('opening_price'))
    latest_close = _to_float(latest.get('trade_price'))
    drop_percent = pct_change(latest_open, latest_close)
    # 평균 변동폭
    bodies = [abs(_to_float(c.get('trade_price')) - _to_float(c.get('opening_price'))) for c in closed[-BTC_VOLATILITY_LOOKBACK:]]
    avg_body = sum(bodies) / len(bodies)
    avg_body_percent = avg_body / (ma_value + 1e-8) * 100
    volatility_threshold = avg_body_percent * BTC_VOLATILITY_EXIT_MULTIPLIER
    debug.update({
        "ma_value": ma_value,
        "ma5": ma_value,
        "latest_open": latest_open,
        "latest_close": latest_close,
        "close": latest_close,
        "drop_percent": drop_percent,
        "avg_body_percent": avg_body_percent,
        "volatility_threshold": volatility_threshold
    })
    if latest_close < ma_value:
        if drop_percent <= -BTC_FIXED_EXIT_DROP_PERCENT:
            return {"signal": "EXIT", "reason": "BTC_MARKET_EXIT_FIXED", "debug": debug}
        if abs(drop_percent) >= volatility_threshold:
            return {"signal": "EXIT", "reason": "BTC_MARKET_EXIT_VOLATILITY", "debug": debug}
    return {"signal": "NONE", "reason": "BTC_MARKET_EXIT_NONE", "debug": debug}

def check_time_stop(position, current_price, eth_entry_result=None, btc_filter_result=None):
    from config import TIME_STOP_MINUTES, TIME_STOP_MIN_PROFIT_PERCENT
    import datetime

    entry_time = position.get("entry_time")
    if not entry_time:
        return {"signal": "NONE", "reason": "NO_ENTRY_TIME", "debug": {}}

    entry_dt = datetime.datetime.strptime(entry_time, "%Y-%m-%d %H:%M:%S")
    now = datetime.datetime.now()
    elapsed_min = (now - entry_dt).total_seconds() / 60

    actual_entry_price = position.get("actual_entry_price")
    pnl_pct = pct_change(actual_entry_price, current_price)
    effective_min_profit = TIME_STOP_MIN_PROFIT_PERCENT - 0.3

    debug = {
        "elapsed_min": elapsed_min,
        "elapsed_minutes": round(elapsed_min, 2),
        "pnl_pct": round(pnl_pct, 4),
        "min_profit_percent": TIME_STOP_MIN_PROFIT_PERCENT,
        "effective_min_profit_percent": effective_min_profit,
    }

    if elapsed_min < TIME_STOP_MINUTES:
        return {"signal": "WAIT", "reason": "TIME_STOP_WAIT", "debug": debug}

    if pnl_pct < effective_min_profit:
        should_defer, defer_debug = _should_defer_time_stop(
            position,
            pnl_pct=pnl_pct,
            elapsed_min=elapsed_min,
            eth_entry_result=eth_entry_result,
            btc_filter_result=btc_filter_result,
        )
        debug.update(defer_debug)

        if should_defer:
            return {
                "signal": "HOLD",
                "reason": "TIME_STOP_DEFERRED_ENTRY_VALID",
                "debug": debug,
            }

        return {"signal": "EXIT", "reason": "TIME_STOP_EXIT", "debug": debug}

    return {"signal": "HOLD", "reason": "TIME_STOP_HOLD_PROFIT", "debug": debug}

def check_eth_hard_stop(position, current_price):
    from config import ETH_HARD_STOP_LOSS_PERCENT
    actual_entry_price = position.get("actual_entry_price")
    pnl_pct = pct_change(actual_entry_price, current_price)
    debug = {
        "pnl_pct": round(pnl_pct, 4),
        "threshold": -ETH_HARD_STOP_LOSS_PERCENT,
        "hard_stop_percent": ETH_HARD_STOP_LOSS_PERCENT,
    }
    if pnl_pct <= -ETH_HARD_STOP_LOSS_PERCENT:
        return {"triggered": True, "reason": "ETH_HARD_STOP", "debug": debug}
    return {"triggered": False, "reason": "NONE", "debug": debug}

def check_partial_take_profit(position, current_price):
    from config import PARTIAL_TAKE_PROFIT_PERCENT, PARTIAL_TAKE_PROFIT_RATIO
    actual_entry_price = position.get("actual_entry_price")
    partial_taken = position.get("partial_taken", 0.0)
    pnl_pct = pct_change(actual_entry_price, current_price)
    debug = {
        "pnl_pct": round(pnl_pct, 4),
        "partial_taken": partial_taken,
        "threshold": PARTIAL_TAKE_PROFIT_PERCENT,
        "target_pct": PARTIAL_TAKE_PROFIT_PERCENT,
        "sell_ratio": PARTIAL_TAKE_PROFIT_RATIO,
    }
    if partial_taken < 1e-8 and pnl_pct >= PARTIAL_TAKE_PROFIT_PERCENT:
        return {"triggered": True, "sell_ratio": PARTIAL_TAKE_PROFIT_RATIO, "reason": "PARTIAL_TAKE_PROFIT", "debug": debug}
    return {"triggered": False, "reason": "NONE", "debug": debug}

def check_mfe_pullback_exit(position, current_price):
    debug = {
        "mfe_pct": None,
        "current_pnl_pct": None,
        "arm_percent": float(MFE_PULLBACK_ARM_PERCENT),
        "giveback_percent": float(MFE_PULLBACK_GIVEBACK_PERCENT),
        "threshold_pnl_pct": None,
    }
    if not ENABLE_MFE_PULLBACK_EXIT:
        return {"triggered": False, "reason": "NONE", "debug": debug}

    actual_entry_price = _to_float(position.get("actual_entry_price"), 0.0)
    mfe_raw = position.get("mfe_pct")
    mfe_pct = _to_float(mfe_raw, None)
    current_price_val = _to_float(current_price, 0.0)

    if actual_entry_price <= 0 or current_price_val <= 0 or mfe_raw is None or mfe_pct is None:
        return {"triggered": False, "reason": "NONE", "debug": debug}

    current_pnl_pct = pct_change(actual_entry_price, current_price_val)
    threshold_pnl_pct = float(mfe_pct) - float(MFE_PULLBACK_GIVEBACK_PERCENT)
    debug.update({
        "mfe_pct": round(float(mfe_pct), 4),
        "current_pnl_pct": round(float(current_pnl_pct), 4),
        "threshold_pnl_pct": round(float(threshold_pnl_pct), 4),
    })

    triggered = float(mfe_pct) >= float(MFE_PULLBACK_ARM_PERCENT) and float(current_pnl_pct) <= float(threshold_pnl_pct)
    return {
        "triggered": triggered,
        "reason": "MFE_PULLBACK_EXIT" if triggered else "NONE",
        "debug": debug,
    }

def check_mae_fail_exit(position, current_price):
    debug = {
        "mae_pct": None,
        "threshold": -float(MAE_FAIL_STOP_PERCENT),
        "current_pnl_pct": None,
    }
    if not ENABLE_MAE_FAIL_EXIT:
        return {"triggered": False, "reason": "NONE", "debug": debug}

    actual_entry_price = _to_float(position.get("actual_entry_price"), 0.0)
    mae_raw = position.get("mae_pct")
    mae_pct = _to_float(mae_raw, None)
    current_price_val = _to_float(current_price, 0.0)

    if actual_entry_price <= 0 or current_price_val <= 0 or mae_raw is None or mae_pct is None:
        return {"triggered": False, "reason": "NONE", "debug": debug}

    current_pnl_pct = pct_change(actual_entry_price, current_price_val)
    debug.update({
        "mae_pct": round(float(mae_pct), 4),
        "current_pnl_pct": round(float(current_pnl_pct), 4),
    })

    triggered = float(mae_pct) <= -float(MAE_FAIL_STOP_PERCENT)
    return {
        "triggered": triggered,
        "reason": "MAE_FAIL_EXIT" if triggered else "NONE",
        "debug": debug,
    }

def update_trailing_high(position, current_price):
    # 최고가/최저가, MFE/MAE 갱신
    prev_high = position.get("highest_price", current_price)
    prev_low = position.get("lowest_price_after_entry", current_price)
    actual_entry_price = position.get("actual_entry_price")
    highest = max(prev_high, current_price)
    lowest = min(prev_low, current_price)
    mfe_pct = pct_change(actual_entry_price, highest)
    mae_pct = pct_change(actual_entry_price, lowest)
    position["highest_price"] = highest
    position["lowest_price_after_entry"] = lowest
    position["mfe_pct"] = mfe_pct
    position["mae_pct"] = mae_pct
    debug = {"highest_price": highest, "lowest_price_after_entry": lowest, "mfe_pct": mfe_pct, "mae_pct": mae_pct}
    return debug

def check_eth_entry_signal(eth_entry_candles, volumes=None):
    debug = {}
    total_conditions = 6
    closed = _closed_candles(eth_entry_candles)
    need = max(ETH_VOLUME_LOOKBACK + 2, 8)

    # 기본값(항상 반환)
    entry_checklist = {
        "upper_wick": {"label": "윗꼬리", "pass": False, "value": None, "threshold": ETH_UPPER_WICK_RATIO_LIMIT},
        "change": {"label": "상승률", "pass": False, "value": None, "threshold": PUMP_THRESHOLD_PERCENT},
        "rise": {"label": "상승흐름", "pass": False, "value": None, "threshold": MIN_UP_CANDLES},
        "speed": {"label": "상승속도", "pass": False, "value": None, "threshold": MIN_TICK_SPEED_PERCENT},
        "spike": {"label": "과열아님", "pass": False, "value": None, "threshold": MAX_RECENT_SPIKE_PERCENT},
        "volume": {"label": "거래량", "pass": False, "value": None, "threshold": ETH_VOLUME_SPIKE_MULTIPLIER},
    }

    if len(closed) < need:
        debug = {"detail_reason": "CANDLE_SHORT", "need_closed": need, "got_closed": len(closed)}
        return {
            "signal": "SKIP",
            "reason": "ETH_FILTER_FAIL",
            "entry_mode": "",
            "entry_checklist": entry_checklist,
            "matched_conditions": 0,
            "total_conditions": total_conditions,
            "debug": debug,
        }

    last = closed[-1]
    upper_wick_ratio = calc_upper_wick_ratio(last)
    prices = [_to_float(c.get('trade_price')) for c in closed]
    lookback = min(6, len(prices))
    change = pct_change(prices[-lookback], prices[-1])
    recent_spike_pct = abs(pct_change(prices[-RECENT_SPIKE_TICKS-1], prices[-1])) if len(prices) >= RECENT_SPIKE_TICKS + 1 else None

    if volumes is None:
        volumes = [_to_float(c.get('candle_acc_trade_volume')) for c in closed]
    volume_ok, volume_multiplier = is_volume_ok(volumes, ETH_VOLUME_LOOKBACK, ETH_VOLUME_SPIKE_MULTIPLIER)

    rise_pass_strict = has_consecutive_rise(prices, MIN_UP_CANDLES)
    speed_pass_strict = has_min_entry_speed(prices, ENTRY_SPEED_TICKS, MIN_TICK_SPEED_PERCENT)
    spike_pass_strict = not is_too_fast_spike(prices, RECENT_SPIKE_TICKS, MAX_RECENT_SPIKE_PERCENT)

    strict = {
        "upper_wick": not has_long_upper_wick(last, ETH_UPPER_WICK_RATIO_LIMIT),
        "change": change >= PUMP_THRESHOLD_PERCENT,
        "rise": rise_pass_strict,
        "speed": speed_pass_strict,
        "spike": spike_pass_strict,
        "volume": volume_ok,
    }

    rise_pass_relaxed = has_consecutive_rise(prices, ENTRY_RELAXED_MIN_UP_CANDLES)
    speed_pass_relaxed = has_min_entry_speed(prices, ENTRY_SPEED_TICKS, ENTRY_RELAXED_MIN_TICK_SPEED_PERCENT)
    spike_pass_relaxed = not is_too_fast_spike(prices, RECENT_SPIKE_TICKS, ENTRY_RELAXED_MAX_RECENT_SPIKE_PERCENT)
    direction_guard_pass = (change > 0) if RELAXED_REQUIRE_POSITIVE_CHANGE else True
    rise_or_speed_guard_pass = (rise_pass_relaxed or speed_pass_relaxed) if RELAXED_REQUIRE_RISE_OR_SPEED else True
    relaxed = {
        "upper_wick": strict["upper_wick"],
        "change": change >= ENTRY_RELAXED_PUMP_THRESHOLD_PERCENT,
        "rise": rise_pass_relaxed,
        "speed": speed_pass_relaxed,
        "spike": spike_pass_relaxed,
        "volume": volume_multiplier >= ENTRY_RELAXED_VOLUME_MULTIPLIER,
    }

    # 기본은 strict 기준으로 표시하고, RELAXED BUY일 때 relaxed로 덮어쓴다.
    checklist_for_display = strict
    thresholds = {
        "change": PUMP_THRESHOLD_PERCENT,
        "rise": MIN_UP_CANDLES,
        "speed": MIN_TICK_SPEED_PERCENT,
        "spike": MAX_RECENT_SPIKE_PERCENT,
        "volume": ETH_VOLUME_SPIKE_MULTIPLIER,
    }

    entry_mode = ""
    signal = "SKIP"
    reason = "ETH_FILTER_FAIL"

    if all(strict.values()):
        entry_mode = "STRICT"
        signal = "BUY"
        reason = "ETH_ENTRY_READY"
    else:
        relaxed_aux_pass = bool(relaxed["upper_wick"] and relaxed["spike"] and (relaxed["change"] or relaxed["volume"]))
        relaxed_gate_pass = bool(direction_guard_pass and rise_or_speed_guard_pass and relaxed_aux_pass)
        if ENTRY_RELAX_MODE and relaxed_gate_pass:
            entry_mode = "RELAXED"
            signal = "BUY"
            reason = "ETH_ENTRY_READY"
            checklist_for_display = relaxed
            thresholds = {
                "change": ENTRY_RELAXED_PUMP_THRESHOLD_PERCENT,
                "rise": ENTRY_RELAXED_MIN_UP_CANDLES,
                "speed": ENTRY_RELAXED_MIN_TICK_SPEED_PERCENT,
                "spike": ENTRY_RELAXED_MAX_RECENT_SPIKE_PERCENT,
                "volume": ENTRY_RELAXED_VOLUME_MULTIPLIER,
            }

    entry_checklist = {
        "upper_wick": {
            "label": "윗꼬리",
            "pass": bool(checklist_for_display["upper_wick"]),
            "value": round(upper_wick_ratio, 4),
            "threshold": ETH_UPPER_WICK_RATIO_LIMIT,
        },
        "change": {
            "label": "상승률",
            "pass": bool(checklist_for_display["change"]),
            "value": round(change, 4),
            "threshold": thresholds["change"],
        },
        "rise": {
            "label": "상승흐름",
            "pass": bool(checklist_for_display["rise"]),
            "value": ENTRY_RELAXED_MIN_UP_CANDLES if entry_mode == "RELAXED" else MIN_UP_CANDLES,
            "threshold": thresholds["rise"],
        },
        "speed": {
            "label": "상승속도",
            "pass": bool(checklist_for_display["speed"]),
            "value": round(pct_change(prices[-ENTRY_SPEED_TICKS-1], prices[-1]), 4) if len(prices) >= ENTRY_SPEED_TICKS + 1 else None,
            "threshold": thresholds["speed"],
        },
        "spike": {
            "label": "과열아님",
            "pass": bool(checklist_for_display["spike"]),
            "value": round(recent_spike_pct, 4) if recent_spike_pct is not None else None,
            "threshold": thresholds["spike"],
        },
        "volume": {
            "label": "거래량",
            "pass": bool(checklist_for_display["volume"]),
            "value": round(volume_multiplier, 4),
            "threshold": thresholds["volume"],
        },
    }
    matched_conditions = sum(1 for item in entry_checklist.values() if item.get("pass"))

    debug.update({
        "upper_wick_ratio": upper_wick_ratio,
        "change_percent": change,
        "volume_multiplier": volume_multiplier,
        "strict": strict,
        "relaxed": relaxed,
        "direction_guard_pass": direction_guard_pass,
        "rise_or_speed_guard_pass": rise_or_speed_guard_pass,
        "relaxed_gate_pass": bool(direction_guard_pass and rise_or_speed_guard_pass and (relaxed["upper_wick"] and relaxed["spike"] and (relaxed["change"] or relaxed["volume"]))),
        "entry_mode": entry_mode,
        "matched_conditions": matched_conditions,
        "total_conditions": total_conditions,
        "rise_pass": entry_checklist["rise"]["pass"],
        "speed_pass": entry_checklist["speed"]["pass"],
        "spike_pass": entry_checklist["spike"]["pass"],
        "volume_pass": entry_checklist["volume"]["pass"],
    })

    if signal == "SKIP":
        failed_strict = [k for k, v in strict.items() if not v]
        failed_relaxed = [k for k, v in relaxed.items() if not v]
        debug["failed_strict"] = failed_strict
        debug["failed_relaxed"] = failed_relaxed
        if ENTRY_RELAX_MODE and not direction_guard_pass:
            debug["detail_reason"] = "ETH_RELAXED_BLOCKED_NEGATIVE_CHANGE"
        elif ENTRY_RELAX_MODE and not rise_or_speed_guard_pass:
            debug["detail_reason"] = "ETH_RELAXED_BLOCKED_NO_RISE_NO_SPEED"
        else:
            debug["detail_reason"] = "ENTRY_REJECTED_STRICT_RELAXED" if ENTRY_RELAX_MODE else "ENTRY_REJECTED_STRICT"
    else:
        if entry_mode == "RELAXED":
            debug["detail_reason"] = "ETH_ENTRY_RELAXED_CONFIRMED"
        elif entry_mode == "STRICT":
            debug["detail_reason"] = "ETH_ENTRY_STRICT_CONFIRMED"
        else:
            debug["detail_reason"] = f"ENTRY_ACCEPTED_{entry_mode or 'UNKNOWN'}"

    return {
        "signal": signal,
        "reason": reason,
        "entry_mode": entry_mode,
        "entry_checklist": entry_checklist,
        "matched_conditions": matched_conditions,
        "total_conditions": total_conditions,
        "debug": debug,
    }


# 현재 운영 기준은 ETH 진입 로직이며, 아래 함수는 과거 호출부 호환만 유지한다.
def check_sol_entry_signal(sol_entry_candles, volumes=None):
    """레거시 호환용 wrapper.

    신규 운영 흐름에서는 사용하지 않으며, 현재 운영 기준은 `check_eth_entry_signal`이다.
    과거 SOL 네이밍 호출부와의 호환을 위해 ETH 로직 결과를 SOL naming으로 매핑하는
    호환 계층만 제공한다.
    """
    result = check_eth_entry_signal(sol_entry_candles, volumes=volumes)

    # 과거 호출부가 SOL_* reason 문자열을 그대로 참조할 수 있도록 reason만 치환한다.
    # 실제 신호 판정과 debug 구조는 ETH 진입 로직 결과를 그대로 유지한다.
    reason_map = {
        "ETH_ENTRY_READY": "SOL_ENTRY_READY",
        "ETH_FILTER_FAIL": "SOL_FILTER_FAIL",
    }

    mapped = dict(result)
    mapped["reason"] = reason_map.get(result.get("reason"), result.get("reason"))
    return mapped
