# validator.py
"""
운영 검증 및 데이터 이상 탐지 도구
기존 매매 로직 변경 없이, 시스템 상태를 자동 검증하는 헬퍼 모듈
"""

import json
import os
import time
from datetime import datetime


# ====== Helper Functions ======

def safe_float(value, default=0.0):
    """안전한 float 변환 (None, "", "null" 방어)"""
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("", "null", "none"):
            return default
        try:
            return float(text)
        except ValueError:
            return default
    return default


def safe_int(value, default=0):
    """안전한 int 변환 (None, "", "null" 방어)"""
    if value is None:
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("", "null", "none"):
            return default
        try:
            return int(float(text))  # "3.5" -> 3
        except ValueError:
            return default
    return default


def get_time_ago_minutes(time_str):
    """시간 문자열("YYYY-MM-DD HH:MM:SS")을 입력받아 경과 분 반환"""
    if not time_str or not isinstance(time_str, str):
        return None
    try:
        dt = datetime.strptime(time_str.strip(), "%Y-%m-%d %H:%M:%S")
        now = datetime.now()
        delta = now - dt
        return delta.total_seconds() / 60.0
    except Exception:
        return None


# ====== Validators ======

def validate_trades_json(trades_file='trades.json'):
    """
    trades.json 검증
    
    A. 종료 거래인데 closed=false
    B. entry_price = 0 이상 거래
    C. BUY 상태인데 remaining_qty = 0
    D. trade_id 없는 레코드
    E. partial_exits 구조 이상
    """
    result = {
        "ok": False,
        "total": 0,
        "warnings": 0,
        "path": trades_file,
    }

    if not os.path.exists(trades_file):
        print(f"[VALIDATION] trades.json not found: {trades_file}")
        result["warnings"] = 1
        return result

    try:
        with open(trades_file, 'r', encoding='utf-8') as f:
            trades = json.load(f)
    except Exception as e:
        print(f"[VALIDATION] Failed to read trades.json: {e}")
        result["warnings"] = 1
        return result

    if not isinstance(trades, list):
        print(f"[VALIDATION] trades.json is not a list")
        result["warnings"] = 1
        return result

    validation_count = {
        "total": len(trades),
        "warnings": 0,
    }

    for idx, trade in enumerate(trades):
        if not isinstance(trade, dict):
            print(f"[INVALID_SCHEMA] Record {idx} is not a dict")
            validation_count["warnings"] += 1
            continue

        trade_id = trade.get('trade_id', '')
        market = trade.get('market', 'UNKNOWN')

        # D. trade_id 없는 레코드
        if not trade_id or str(trade_id).strip() == "":
            remaining_qty = safe_float(trade.get('remaining_qty'))
            pnl_krw = safe_float(trade.get('pnl_krw'))
            print(
                f"[MISSING_TRADE_ID] market={market} | idx={idx} | remaining_qty={remaining_qty:.4f} | pnl_krw={pnl_krw}"
            )
            validation_count["warnings"] += 1
            continue

        remaining_qty = safe_float(trade.get('remaining_qty'))
        actual_exit_price = safe_float(trade.get('actual_exit_price'))
        exit_time = trade.get('exit_time', '')
        closed = trade.get('closed', False)
        entry_price = safe_float(trade.get('entry_price'))
        actual_entry_price = safe_float(trade.get('actual_entry_price'))
        side = str(trade.get('side', 'SELL')).upper()
        pnl_krw = safe_float(trade.get('pnl_krw'))

        # A. 종료 거래인데 closed=false
        # (remaining_qty==0 이고 actual_exit_price 또는 exit_time 존재)
        if (remaining_qty == 0 and
            (actual_exit_price > 0 or (exit_time and exit_time.strip()))) and not closed:
            print(
                f"[INVALID_CLOSED] trade_id={trade_id} | market={market} | "
                f"remaining_qty={remaining_qty} | actual_exit_price={actual_exit_price} | "
                f"exit_time={exit_time} | closed={closed}"
            )
            validation_count["warnings"] += 1

        # B. entry_price = 0 이상 거래
        # (entry_price==0 AND actual_entry_price==0)
        if entry_price == 0 and actual_entry_price == 0:
            qty = safe_float(trade.get('qty'))
            print(
                f"[INVALID_ENTRY_PRICE] trade_id={trade_id} | market={market} | "
                f"entry_price=0 | actual_entry_price=0 | qty={qty:.4f} | pnl_krw={pnl_krw}"
            )
            validation_count["warnings"] += 1

        # C. BUY 상태인데 remaining_qty = 0
        if side == "BUY" and remaining_qty == 0:
            qty = safe_float(trade.get('qty'))
            print(
                f"[INVALID_QTY] trade_id={trade_id} | market={market} | "
                f"side=BUY | qty={qty:.4f} | remaining_qty={remaining_qty}"
            )
            validation_count["warnings"] += 1

        # E. partial_exits 구조 이상
        partial_exits = trade.get('partial_exits')
        if partial_exits is not None:
            if not isinstance(partial_exits, list):
                print(
                    f"[INVALID_PARTIAL] trade_id={trade_id} | market={market} | "
                    f"partial_exits is not a list: {type(partial_exits)}"
                )
                validation_count["warnings"] += 1
            else:
                # partial_exits가 list이면 각 요소 검증
                for pe_idx, pe in enumerate(partial_exits):
                    if not isinstance(pe, dict):
                        print(
                            f"[INVALID_PARTIAL] trade_id={trade_id} | market={market} | "
                            f"partial_exits[{pe_idx}] is not a dict"
                        )
                        validation_count["warnings"] += 1
                        continue
                    required_keys = ['time', 'price', 'qty']
                    missing = [k for k in required_keys if k not in pe]
                    if missing:
                        print(
                            f"[INVALID_PARTIAL] trade_id={trade_id} | market={market} | "
                            f"partial_exits[{pe_idx}] missing keys: {missing}"
                        )
                        validation_count["warnings"] += 1

    print(
        f"[VALIDATION] trades.json check complete | total={validation_count['total']} | "
        f"issues={validation_count['warnings']}"
    )
    result.update({
        "ok": validation_count["warnings"] == 0,
        "total": validation_count["total"],
        "warnings": validation_count["warnings"],
    })
    return result


def validate_post_exit_prices(tracker_file='post_exit_prices.json'):
    """
    post_exit_prices.json 검증
    
    A. market 없는 레코드
    B. pending 오래 유지 (exit_time 기준 2시간 이상)
    C. 5m/15m/1h 중 일부만 채워짐
    D. completed인데 값 없음
    """
    result = {
        "ok": False,
        "total": 0,
        "warnings": 0,
        "path": tracker_file,
    }

    if not os.path.exists(tracker_file):
        print(f"[VALIDATION] post_exit_prices.json not found: {tracker_file}")
        result["warnings"] = 1
        return result

    try:
        with open(tracker_file, 'r', encoding='utf-8') as f:
            records = json.load(f)
    except Exception as e:
        print(f"[VALIDATION] Failed to read post_exit_prices.json: {e}")
        result["warnings"] = 1
        return result

    if not isinstance(records, list):
        print(f"[VALIDATION] post_exit_prices.json is not a list")
        result["warnings"] = 1
        return result

    validation_count = {
        "total": len(records),
        "warnings": 0,
    }

    for idx, record in enumerate(records):
        if not isinstance(record, dict):
            print(f"[TRACKER_INVALID] Record {idx} is not a dict")
            validation_count["warnings"] += 1
            continue

        trade_id = record.get('trade_id', 'UNKNOWN')
        market = record.get('market')
        exit_time = record.get('exit_time', '')
        pending = record.get('pending', False)
        status = record.get('status', 'pending')

        # A. market 없는 레코드
        if not market or str(market).strip().lower() in ("", "null", "none"):
            print(
                f"[TRACKER_NO_MARKET] trade_id={trade_id} | idx={idx} | "
                f"exit_time={exit_time} | pending={pending}"
            )
            validation_count["warnings"] += 1

        # B. pending 오래 유지 (exit_time 기준 2시간 이상)
        if pending or str(status).lower() == 'pending':
            if exit_time and str(exit_time).strip():
                minutes_ago = get_time_ago_minutes(str(exit_time))
                if minutes_ago is not None and minutes_ago >= 120:  # 2시간 = 120분
                    print(
                        f"[TRACKER_STUCK_PENDING] trade_id={trade_id} | market={market} | "
                        f"exit_time={exit_time} | minutes_ago={minutes_ago:.1f}"
                    )
                    validation_count["warnings"] += 1

        # C. 5m/15m/1h 중 일부만 채워짐
        if pending or str(status).lower() == 'pending':
            price_5m = record.get('post_exit_5m_price')
            price_15m = record.get('post_exit_15m_price')
            price_1h = record.get('post_exit_1h_price')

            prices_filled = sum([
                price_5m is not None and safe_float(price_5m) > 0,
                price_15m is not None and safe_float(price_15m) > 0,
                price_1h is not None and safe_float(price_1h) > 0,
            ])

            if 0 < prices_filled < 3:  # 1개 또는 2개만 채워짐
                print(
                    f"[TRACKER_INCOMPLETE] trade_id={trade_id} | market={market} | "
                    f"5m={price_5m} | 15m={price_15m} | 1h={price_1h} | filled={prices_filled}/3"
                )
                validation_count["warnings"] += 1

        # D. completed인데 값 없음
        if str(status).lower() == 'completed':
            price_5m = safe_float(record.get('post_exit_5m_price'))
            price_15m = safe_float(record.get('post_exit_15m_price'))
            price_1h = safe_float(record.get('post_exit_1h_price'))
            if price_5m == 0 or price_15m == 0 or price_1h == 0:
                print(
                    f"[TRACKER_INVALID_COMPLETE] trade_id={trade_id} | market={market} | "
                    f"5m={price_5m} | 15m={price_15m} | 1h={price_1h}"
                )
                validation_count["warnings"] += 1

    print(
        f"[VALIDATION] post_exit_prices.json check complete | total={validation_count['total']} | "
        f"issues={validation_count['warnings']}"
    )
    result.update({
        "ok": validation_count["warnings"] == 0,
        "total": validation_count["total"],
        "warnings": validation_count["warnings"],
    })
    return result
