
import os
import queue
import threading
import time
import requests
from dotenv import load_dotenv

# .env에서 환경 변수 로드
load_dotenv()
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')

_message_queue = queue.Queue(maxsize=1000)
_worker_started = False
_worker_lock = threading.Lock()

def _send_message_sync(text: str) -> bool:
    url = f'https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage'
    data = {
        'chat_id': TELEGRAM_CHAT_ID,
        'text': text
    }
    retry_statuses = {429, 500, 502, 503, 504}
    backoffs = [1, 2, 4]

    for attempt in range(len(backoffs) + 1):
        try:
            resp = requests.post(url, data=data, timeout=10)
            if resp.status_code == 200:
                return True

            if resp.status_code in retry_statuses:
                if attempt < len(backoffs):
                    wait_sec = backoffs[attempt]
                    print(f'❌ 메시지 전송 실패 ({resp.status_code}) - {wait_sec}초 후 재시도')
                    time.sleep(wait_sec)
                    continue
                print(f'❌ 메시지 전송 실패 ({resp.status_code}) {resp.text}')
                return False

            print(f'❌ 메시지 전송 실패 ({resp.status_code}) {resp.text}')
            return False
        except requests.RequestException as e:
            if attempt < len(backoffs):
                wait_sec = backoffs[attempt]
                print(f'❌ 전송 예외 발생: {e} - {wait_sec}초 후 재시도')
                time.sleep(wait_sec)
                continue
            print(f'❌ 전송 예외 발생: {e}')
            return False

    return False

def _message_worker():
    while True:
        text = _message_queue.get()
        try:
            _send_message_sync(text)
        except Exception as e:
            print(f'❌ 워커 예외 발생: {e}')
        finally:
            _message_queue.task_done()

def _ensure_worker_started():
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return
        worker = threading.Thread(target=_message_worker, daemon=True)
        worker.start()
        _worker_started = True

def send_message(text: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print('❌ TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID가 .env에 없습니다.')
        return False

    _ensure_worker_started()

    try:
        _message_queue.put_nowait(text)
        return True
    except queue.Full:
        print('❌ 메시지 큐가 가득 차서 알림을 드롭합니다.')
        return False
    except Exception as e:
        print(f'❌ 예외 발생: {e}')
        return False

from datetime import datetime

def _fmt(v) -> str:
    try:
        return f"{int(float(v)):,}"
    except (TypeError, ValueError):
        return "-"

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

from config import DRY_RUN

def notify_start():
    mode_str = 'DRY_RUN' if DRY_RUN else 'LIVE'
    msg = (
        "🚀 업비트 ETH 자동매매 봇 시작\n"
        f"모드: {mode_str}\n"
        "대시보드: http://localhost:5000"
    )
    send_message(msg)

def _short_trade_id(trade_id: str) -> str:
    if not trade_id:
        return ""
    text = str(trade_id)
    if "_" in text:
        text = text.split("_")[-1]
    return text[:8]

def _fmt_qty(qty) -> str:
    try:
        return f"{float(qty):.8f}"
    except (TypeError, ValueError):
        return "-"

def _safe_pct(v, digits=2):
    try:
        return f"{float(v):.{digits}f}%"
    except (TypeError, ValueError):
        return "-"

def _num(v, default=0.0):
    if v is None:
        return float(default)
    if isinstance(v, str) and v.strip().lower() in {"", "null", "none"}:
        return float(default)
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)

def _format_check_icon(passed):
    return "🟢" if passed else "⚪"

def _format_entry_checklist(checklist: dict, matched: int, total: int) -> str:
    if not isinstance(checklist, dict) or not checklist:
        return "진입판정: 상세 없음"

    order = ["upper_wick", "change", "rise", "speed", "spike", "volume"]
    lines = [f"진입판정: {matched}/{total} 충족"]
    for key in order:
        item = checklist.get(key, {})
        label = item.get("label", key)
        passed = bool(item.get("pass", False))
        value = item.get("value")
        threshold = item.get("threshold")
        lines.append(
            f"{_format_check_icon(passed)} {label}: 값={value} / 기준={threshold}"
        )
    return "\n".join(lines)

def _format_exit_checklist(checklist: dict, matched: int, total: int) -> str:
    if not isinstance(checklist, dict) or not checklist:
        return "청산체크: 상세 없음"

    order = [
        "hard_stop",
        "btc_exit",
        "time_stop",
        "partial_take_profit",
        "breakeven_stop",
        "trailing_stop",
        "stop_loss",
    ]
    lines = [f"청산판정: {matched}/{total} 충족"]
    for key in order:
        item = checklist.get(key, {})
        label = item.get("label", key)
        passed = bool(item.get("pass", False))
        value = item.get("value")
        threshold = item.get("threshold")
        lines.append(f"{_format_check_icon(passed)} {label}: 값={value} / 기준={threshold}")
    return "\n".join(lines)

def _format_entry_detail(market_context: dict) -> str:
    if not isinstance(market_context, dict):
        return "상세 없음"
    btc_filter = market_context.get("btc_filter", {})
    eth_signal = market_context.get("eth_signal", {})
    btc_reason = str(btc_filter.get("reason", "-"))
    entry_reason = str(eth_signal.get("reason", "-"))
    entry_mode = str(eth_signal.get("entry_mode", "") or "-")
    debug = eth_signal.get("debug", {}) if isinstance(eth_signal.get("debug", {}), dict) else {}
    change_pct = debug.get("change_percent", debug.get("eth_change_percent"))
    volume_mul = debug.get("volume_multiplier", debug.get("eth_volume_multiplier"))
    upper_wick_ratio = debug.get("upper_wick_ratio")
    matched_conditions = debug.get("matched_conditions")
    passes = []
    if debug.get("rise_pass") is True:
        passes.append("상승흐름")
    if debug.get("speed_pass") is True:
        passes.append("상승속도")
    if debug.get("spike_pass") is True:
        passes.append("과열아님")
    if debug.get("volume_pass") is True:
        passes.append("거래량")
    pass_text = ", ".join(passes) if passes else "-"
    parts = [
        f"진입판정: {entry_reason} ({entry_mode})",
        f"BTC필터: {btc_reason}",
        f"통과항목: {pass_text}",
    ]
    detail_items = []
    if change_pct is not None:
        detail_items.append(f"상승률={float(change_pct):.4f}%")
    if volume_mul is not None:
        detail_items.append(f"거래량={float(volume_mul):.3f}배")
    if upper_wick_ratio is not None:
        detail_items.append(f"윗꼬리={float(upper_wick_ratio):.4f}")
    if matched_conditions is not None:
        detail_items.append(f"충족개수={matched_conditions}")
    if detail_items:
        parts.append("상세: " + " / ".join(detail_items))
    return "\n".join(parts)

def _format_exit_detail(reason: str, exit_context: dict) -> str:
    if not isinstance(exit_context, dict):
        return reason
    if reason == "TIME_STOP_EXIT":
        elapsed = exit_context.get("elapsed_minutes", exit_context.get("elapsed_min"))
        pnl_pct = exit_context.get("pnl_pct")
        min_profit = exit_context.get("min_profit_percent", exit_context.get("effective_min_profit_percent"))
        return (
            f"시간손절 / 경과분={elapsed} / 현재손익={pnl_pct}% / 최소유지수익={min_profit}%"
        )
    if reason == "ETH_HARD_STOP":
        return (
            f"하드손절 / 현재손익={exit_context.get('pnl_pct')}% / 하드손절기준={exit_context.get('threshold', exit_context.get('hard_stop_percent'))}%"
        )
    if reason == "STOP_LOSS":
        return (
            f"일반손절 / 현재손익={exit_context.get('pnl_pct')}% / 손절기준=-{exit_context.get('stop_loss_percent')}%"
        )
    if reason == "TRAILING_STOP":
        return (
            f"트레일링 / 고점대비하락폭={exit_context.get('drawdown_pct')}% / 기준=-{exit_context.get('trailing_stop_percent')}%"
        )
    if reason == "PARTIAL_TAKE_PROFIT":
        return (
            f"분할익절 / 현재손익={exit_context.get('pnl_pct')}% / 목표={exit_context.get('target_pct', exit_context.get('threshold', '-'))}% / 비율={exit_context.get('sell_ratio')}"
        )
    if reason == "BREAKEVEN_STOP":
        return (
            f"본전보호 / 현재손익={exit_context.get('pnl_pct')}% / 부분익절후 보호청산"
        )
    if reason in {"BTC_MARKET_EXIT_FIXED", "BTC_MARKET_EXIT_VOLATILITY"}:
        return (
            f"BTC이탈 / 종가={exit_context.get('latest_close', exit_context.get('close'))} / MA={exit_context.get('ma_value', exit_context.get('ma5'))} / 하락률={exit_context.get('drop_percent')}%"
        )
    if reason == "EMERGENCY_STOP":
        return (
            f"긴급정지 / source={exit_context.get('source', 'telegram_control')}"
        )
    return reason

def notify_buy(
    market,
    entry_price,
    amount_krw,
    sl_pct,
    tp_pct,
    applied_entry_price=None,
    fee_krw=0.0,
    entry_reason="",
    market_context=None,
    trade_id="",
    qty=0.0,
    entry_checklist=None,
    matched_conditions=0,
    total_conditions=0,
):
    coin = market.split("-")[1] if isinstance(market, str) and "-" in market else str(market)
    base = applied_entry_price if applied_entry_price else entry_price
    stop_price = base * (1 - sl_pct / 100)
    target_price = base * (1 + tp_pct / 100)
    fee_line = f"\n수수료(매수):   {_fmt(fee_krw)}원" if fee_krw else ""
    qty_line = f"\n체결수량:      {_fmt_qty(qty)} {coin}" if qty else ""
    trade_id_line = f"\n거래ID:        {_short_trade_id(trade_id)}" if trade_id else ""
    detail_block = _format_entry_checklist(
        entry_checklist or {},
        int(matched_conditions or 0),
        int(total_conditions or 0),
    )
    msg = (
        f"🟢 매수 체결 [{coin}]\n"
        f"실제 체결가:   {_fmt(base)}원\n"
        f"투입금:        {_fmt(amount_krw)}원"
        f"{qty_line}"
        f"{fee_line}\n"
        f"{detail_block}"
        f"{trade_id_line}\n"
        f"손절가:        {_fmt(stop_price)}원 (-{sl_pct}%)\n"
        f"목표가:        {_fmt(target_price)}원 (+{tp_pct}%)\n"
        f"시간:          {_now()}"
    )
    send_message(msg)

def notify_sell(
    market,
    entry_price,
    exit_price,
    pnl_pct,
    pnl_krw,
    reason,
    hold_seconds,
    applied_entry_price=None,
    applied_exit_price=None,
    fee_krw=0.0,
    partial_taken=False,
    partial_exit_price=0.0,
    final_exit_price=0.0,
    trade_id="",
    qty=0.0,
    remaining_qty=0.0,
    sold_value_krw=0.0,
    remaining_value_krw=0.0,
    exit_context=None,
    exit_checklist=None,
):
    coin = market.split("-")[1] if isinstance(market, str) and "-" in market else str(market)
    reason_map = {
        "STOP_LOSS": "🔴 손절",
        "TAKE_PROFIT": "🤑 익절",
        "TRAILING_STOP": "🟡 트레일링 스탑",
        "ETH_HARD_STOP": "🔴 ETH 하드손절",
        "BTC_MARKET_EXIT_FIXED": "🔴 BTC 시장이탈(고정)",
        "BTC_MARKET_EXIT_VOLATILITY": "🔴 BTC 시장이탈(변동성)",
        "TIME_STOP_EXIT": "🟠 시간 손절",
        "PARTIAL_TAKE_PROFIT": "🟢 1차 분할 익절",
        "BREAKEVEN_STOP": "🟡 본전 보호 청산",
    }
    reason_label = reason_map.get(reason, reason)
    sign = "+" if pnl_pct >= 0 else ""
    hours, rem = divmod(int(hold_seconds or 0), 3600)
    minutes, secs = divmod(rem, 60)
    hold_str = f"{hours}h {minutes}m {secs}s" if hours else f"{minutes}m {secs}s"
    display_entry = applied_entry_price if applied_entry_price else entry_price
    display_exit = applied_exit_price if applied_exit_price else exit_price
    fee_line = f"\n수수료(매수+매도): {_fmt(fee_krw)}원" if fee_krw else ""
    partial_line = f"\n분할익절 여부:    {'Y' if partial_taken else 'N'}"
    partial_price_line = f"\n부분익절가:      {_fmt(partial_exit_price)}원" if partial_exit_price else ""
    final_exit_line = f"\n최종청산가:      {_fmt(final_exit_price)}원" if final_exit_price else ""
    trade_id_line = f"\n거래ID:          {_short_trade_id(trade_id)}" if trade_id else ""
    qty_line = f"\n청산수량:        {_fmt_qty(qty)} {coin}" if qty else ""
    sold_value_line = f"\n청산금액:        {_fmt(sold_value_krw)}원" if sold_value_krw else ""
    remaining_qty_line = f"\n잔여수량:        {_fmt_qty(remaining_qty)} {coin}" if remaining_qty else "\n잔여수량:        0"
    remaining_value_line = f"\n잔여보유금액:    {_fmt(remaining_value_krw)}원"
    exit_checklist_block = _format_exit_checklist(
        exit_checklist or {},
        sum(1 for item in (exit_checklist or {}).values() if bool(item.get("pass", False))),
        len(exit_checklist or {}),
    )
    exit_detail = _format_exit_detail(reason, exit_context or {})
    msg = (
        f"{reason_label} 매도 [{coin}]\n"
        f"실제 매도가:     {_fmt(display_exit)}원\n"
        f"실제 진입가:     {_fmt(display_entry)}원"
        f"{qty_line}"
        f"{sold_value_line}"
        f"{remaining_qty_line}"
        f"{remaining_value_line}\n"
        f"수익률:          {sign}{pnl_pct:.2f}%\n"
        f"수익금:          {sign}{_fmt(pnl_krw)}원"
        f"{fee_line}\n"
        f"매도판정상세:    {exit_detail}"
        f"\n{exit_checklist_block}"
        f"{partial_line}"
        f"{partial_price_line}"
        f"{final_exit_line}"
        f"{trade_id_line}\n"
        f"보유시간:        {hold_str}\n"
        f"시간:            {_now()}"
    )
    send_message(msg)

def notify_error(msg: str):
    text = (
        "❌ 에러 발생\n"
        f"{msg}"
    )
    send_message(text)

def notify_critical(msg: str):
    text = (
        "🚨 치명적 에러\n"
        f"{msg}"
    )
    send_message(text)

def notify_daily_report(report, persistent_trades=None):
    from datetime import datetime

    report = report or {}

    def _now():
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    report_date = str(report.get("date", _now()[:10]))
    daily_pnl = _num(report.get('today_pnl_krw', report.get('daily_pnl', 0)), 0.0)
    daily_invested = _num(report.get('daily_invested_krw', report.get('daily_invested', 0)), 0.0)
    msg = (
        f"📊 일간 리포트 [{report_date}]\n"
        f"- 손익: {daily_pnl:,.0f}원\n"
        f"- 투자금: {daily_invested:,.0f}원\n"
        f"- 중단여부: {'중단' if report.get('daily_halt') else '진행'}\n"
        f"- 연속손실: {int(_num(report.get('consecutive_losses', 0), 0))}회"
    )
    send_message(msg)

def notify_daily_loss_halt(report):
    report = report or {}
    loss_pct = _num(report.get('loss_pct', report.get('today_pnl_pct', 0)), 0.0)
    daily_pnl = _num(report.get('today_pnl_krw', report.get('daily_pnl', 0)), 0.0)
    msg = (
        "🚫 일일 손실 한도 초과, 거래 중단\n"
        f"- 손실률: {loss_pct:.2f}%\n"
        f"- 누적손실: {daily_pnl:,.0f}원"
    )
    send_message(msg)

def notify_hourly_report(report):
    report = report or {}
    hourly_pnl = _num(report.get('hourly_pnl', report.get('today_pnl_krw', report.get('daily_pnl', 0))), 0.0)
    trade_count = int(_num(report.get('today_trade_count', report.get('trade_count', 0)), 0))
    msg = (
        "⏰ 시간별 요약\n"
        f"- 손익: {hourly_pnl:,.0f}원\n"
        f"- 거래수: {trade_count}"
    )
    send_message(msg)

def notify_daily_trade_report(trade_report):
    trade_report = trade_report or {}
    entry_mode_stats = trade_report.get('entry_mode_stats', {})
    exit_reason_stats = trade_report.get('exit_reason_stats', {})
    msg = (
        "📋 일일 거래 상세\n"
        f"- 총 거래수: {trade_report.get('trade_count', 0)}\n"
        f"- 진입모드: {entry_mode_stats}\n"
        f"- 청산사유: {exit_reason_stats}\n"
        f"- MFE평균: {trade_report.get('mfe_avg', 0):.2f}%\n"
        f"- MAE평균: {trade_report.get('mae_avg', 0):.2f}%"
    )
    send_message(msg)
