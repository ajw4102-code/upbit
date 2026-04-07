# state.py
import threading
import time
from datetime import datetime
from collections import deque, defaultdict
from config import BTC_MARKET, ETH_MARKET
from config import SIGNAL_COOLDOWN_SECONDS

class BotState:
    """자동매매 봇의 실행 상태, 리스크 상태, 대시보드 보조 명령을 관리한다."""

    def __init__(self, markets: list[str] = None, initial_capital_krw: float = 1000000):
        self._lock = threading.Lock()
        self.lock = self._lock
        self.markets = list(markets or [])
        self.initial_capital_krw = float(initial_capital_krw)
        self.available_cash_krw = float(initial_capital_krw)
        self.last_signal_time = {}
        self.last_signal_ts_by_market = {}
        self.last_exit_ts_by_market = {}
        self.ignore_cooldown = {}
        self.pending_signals = set()
        self.command_queue = deque()
        self.trades = deque(maxlen=500)
        self.post_exit_reviews = {}
        self.daily_pnl = 0.0
        self.daily_invested = 0.0
        self.daily_halt = False
        self._consecutive_losses = 0
        # TODO(maintenance): _last_loss_ts is currently reserved for future risk-timing rules.
        # Keep for compatibility until all call sites/features are confirmed.
        self._last_loss_ts = 0.0
        # TODO(deprecated): legacy global cooldown window kept for compatibility.
        # Market-scoped reentry cooldown now uses last_exit_ts_by_market.
        self._reentry_cooldown_until = 0.0
        self.market_state = {}
        self.bot_running = True
        self.last_update_time = None
        self.strategy_status = {
            "btc_filter": {
                "ok": None,
                "reason": "대기 중",
                "debug": {},
            },
            "eth_entry": {
                "signal": None,
                "reason": "대기 중",
                "entry_mode": "",
                "matched_conditions": 0,
                "total_conditions": 0,
                "entry_checklist": {},
                "debug": {},
            },
            "eth_exit": self._empty_eth_exit_status(),
        }
        self.strategy_status_by_market = {
            ETH_MARKET: {
                "entry": self._empty_market_entry_status(),
                "exit": self._empty_market_exit_status(),
            }
        }
        self.early_move_summaries = {}
        self.position_journal = {}
        self.exit_reason_stats = defaultdict(int)
        self.entry_mode_stats = defaultdict(int)
        self.mfe_sum = 0.0
        self.mae_sum = 0.0
        self.mfe_count = 0
        self.mae_count = 0

    @property
    def consecutive_losses(self) -> int:
        return int(self._consecutive_losses)

    @consecutive_losses.setter
    def consecutive_losses(self, value: int):
        try:
            self._consecutive_losses = max(0, int(value))
        except Exception:
            self._consecutive_losses = 0

    def _is_blank(self, v) -> bool:
        if v is None:
            return True
        if isinstance(v, str) and v.strip().lower() in {"", "null", "none"}:
            return True
        return False

    def _to_float(self, v, default=0.0) -> float:
        if self._is_blank(v):
            return float(default)
        try:
            return float(v)
        except Exception:
            return float(default)

    def _trade_time_text(self, trade: dict) -> str:
        t = trade or {}
        return str(t.get('exit_time') or t.get('entry_time') or t.get('time') or '-')

    def _trade_closed(self, trade: dict) -> bool:
        t = trade or {}
        if 'closed' in t and not self._is_blank(t.get('closed')):
            return bool(t.get('closed'))
        side = str(t.get('side', '') or '').upper()
        if side == 'SELL':
            return True
        if not self._is_blank(t.get('actual_exit_price')) or not self._is_blank(t.get('exit_time')):
            return True
        return False

    def _log_state(self, event: str, **kwargs):
        parts = []
        for k, v in kwargs.items():
            if v is None:
                continue
            if isinstance(v, str) and not v.strip():
                continue
            parts.append(f"{k}={v}")
        body = " | ".join(parts)
        print(f"[STATE_CHANGE] {event} | {body}" if body else f"[STATE_CHANGE] {event}")

    def set_bot_running(self, running=True):
        with self.lock:
            prev = self.bot_running
            self.bot_running = running
            self.market_state['bot_running'] = running
            if prev != running:
                self._log_state("bot_running", previous=prev, current=running)

    def touch_update_time(self, market):
        with self.lock:
            self.market_state[market] = {'last_update': time.time()}

    def can_send_signal(self, market):
        """신호 전송 가능 여부를 반환한다.

        조건:
        - ignore_cooldown 만료
        - pending signal 아님
        - SIGNAL_COOLDOWN_SECONDS 경과
        """
        with self.lock:
            now = time.time()
            ignore_until = self.ignore_cooldown.get(market, 0)
            if now <= ignore_until:
                return False
            if market in self.pending_signals:
                return False

            last_ts = float(self.last_signal_ts_by_market.get(market, 0.0) or 0.0)
            if SIGNAL_COOLDOWN_SECONDS > 0 and last_ts > 0:
                return (now - last_ts) >= float(SIGNAL_COOLDOWN_SECONDS)
            return True

    def mark_signal_sent(self, market):
        self.register_signal_timestamp(market)
        self.set_pending_signal(market, True)

    def register_signal_timestamp(self, market, ts=None):
        """시장별 마지막 신호 시각을 기록한다 (signal cooldown 기준)."""
        with self.lock:
            now_ts = float(ts if ts is not None else time.time())
            self.last_signal_time[market] = now_ts
            self.last_signal_ts_by_market[market] = now_ts

    def register_exit_timestamp(self, market, ts=None):
        """시장별 마지막 청산 시각을 기록한다 (reentry cooldown 기준)."""
        with self.lock:
            now_ts = float(ts if ts is not None else time.time())
            self.last_exit_ts_by_market[market] = now_ts

    def get_signal_cooldown_remaining(self, market):
        with self.lock:
            if SIGNAL_COOLDOWN_SECONDS <= 0:
                return 0
            last_ts = float(self.last_signal_ts_by_market.get(market, 0.0) or 0.0)
            if last_ts <= 0:
                return 0
            remaining = int((last_ts + float(SIGNAL_COOLDOWN_SECONDS)) - time.time())
            return max(0, remaining)

    def get_reentry_cooldown_remaining(self, market, reentry_cooldown_seconds):
        with self.lock:
            if reentry_cooldown_seconds <= 0:
                return 0
            last_exit_ts = float(self.last_exit_ts_by_market.get(market, 0.0) or 0.0)
            if last_exit_ts <= 0:
                return 0
            remaining = int((last_exit_ts + float(reentry_cooldown_seconds)) - time.time())
            return max(0, remaining)

    def set_pending_signal(self, market, pending=True):
        with self.lock:
            before = market in self.pending_signals
            if pending:
                self.pending_signals.add(market)
            else:
                self.pending_signals.discard(market)
            after = market in self.pending_signals
            if before != after:
                self._log_state("pending_signal", market=market, previous=before, current=after)

    def clear_pending_signal(self, market):
        with self.lock:
            before = market in self.pending_signals
            self.pending_signals.discard(market)
            after = market in self.pending_signals
            if before != after:
                self._log_state("pending_signal", market=market, previous=before, current=after)

    def is_pending_signal(self, market):
        with self.lock:
            return market in self.pending_signals

    def extend_ignore_cooldown(self, market, seconds):
        with self.lock:
            self.ignore_cooldown[market] = max(self.ignore_cooldown.get(market, 0), time.time() + seconds)

    def enqueue_command(self, cmd):
        """대시보드 등 외부 입력에서 들어온 보조 명령을 큐에 추가한다."""
        with self.lock:
            self.command_queue.append(cmd)

    def pop_commands(self):
        """누적된 보조 명령을 현재 루프에서 처리할 수 있도록 일괄 반환한다."""
        with self.lock:
            cmds = list(self.command_queue)
            self.command_queue.clear()
            return cmds

    def update_cash_on_buy(self, amount_krw: float, fee_krw: float = 0.0):
        """매수 시 즉시 재사용 가능한 현금을 차감"""
        with self._lock:
            self.available_cash_krw -= float(amount_krw or 0.0) + float(fee_krw or 0.0)

    def update_cash_on_sell(self, recovered_krw: float):
        """매도 시(부분/최종) 수수료 차감 후 회수 현금을 즉시 반영"""
        with self._lock:
            self.available_cash_krw += float(recovered_krw or 0.0)

    def _portfolio_unlocked(self) -> dict:
        """lock 없이 포트폴리오 계산 (이미 lock 보유 중인 호출자용)"""
        holding_value = 0.0
        unrealized_pnl = 0.0
        for m in self.market_state.values():
            if isinstance(m, dict) and m.get("status") == "보유중":
                price = float(m.get("price") or 0.0)
                qty = float(m.get("remaining_qty") or 0.0)
                entry = float(m.get("entry_price") or 0.0)
                if price > 0 and qty > 0:
                    holding_value += price * qty
                    if entry > 0:
                        unrealized_pnl += (price - entry) * qty
        total_equity = self.available_cash_krw + holding_value
        return {
            "initial_capital_krw": round(self.initial_capital_krw),
            "available_cash_krw": round(self.available_cash_krw),
            "holding_value_krw": round(holding_value),
            "open_position_value_krw": round(holding_value),
            "unrealized_pnl_krw": round(unrealized_pnl),
            "total_equity_krw": round(total_equity),
        }

    def get_portfolio_snapshot(self) -> dict:
        """외부에서 호출하는 포트폴리오 스냅샷 (lock 획득 포함)"""
        with self._lock:
            return self._portfolio_unlocked()

    def update_market_state(self, market, state=None, price=None, position=None, sl_pct=None, tp_pct=None):
        """market_state를 갱신한다.
        - state(dict) 전달 시: 그대로 저장 (기존 방식)
        - position 전달 시: 포지션 정보에서 '보유중' 상태를 구성해 저장
        """
        with self.lock:
            if position is not None:
                entry = self.market_state.get(market) or {}
                pending_signal = bool(entry.get("pending_signal", False) or (market in self.pending_signals))

                if position:
                    actual_entry = float(
                        position.get("actual_entry_price", position.get("entry_price", 0.0)) or 0.0
                    )
                    fee_krw = position.get("buy_fee_krw")
                    partial_taken = bool(position.get("partial_taken", False))
                    remaining_qty = position.get("remaining_qty", position.get("qty"))

                    # 손익률은 반드시 현재가와 실제 체결가 기준으로 매 호출마다 재계산
                    pnl_pct = ((float(price) - actual_entry) / actual_entry) * 100 if actual_entry > 0 else 0.0

                    stop_price = actual_entry * (1 - sl_pct / 100) if actual_entry > 0 else None
                    target_price = actual_entry * (1 + tp_pct / 100) if actual_entry > 0 else None
                    entry_price = actual_entry
                    status = "보유중"
                elif pending_signal:
                    entry_price = None
                    fee_krw = None
                    pnl_pct = None
                    partial_taken = False
                    remaining_qty = None
                    stop_price = None
                    target_price = None
                    status = "신호감지"
                else:
                    entry_price = None
                    fee_krw = None
                    pnl_pct = None
                    partial_taken = False
                    remaining_qty = None
                    stop_price = None
                    target_price = None
                    status = "대기중"

                entry.update({
                    "status": status,
                    "entry_price": entry_price,
                    "fee_krw": fee_krw,
                    "pnl_pct": round(pnl_pct, 4) if pnl_pct is not None else None,
                    "partial_taken": partial_taken,
                    "remaining_qty": float(remaining_qty) if remaining_qty is not None else None,
                    "stop_loss_price": round(stop_price) if stop_price else None,
                    "take_profit_price": round(target_price) if target_price else None,
                    "risk_status": "정상" if status == "보유중" else "-",
                })
                self.market_state[market] = entry
            elif state is not None:
                self.market_state[market] = state

    def clear_market_position(self, market: str):
        """청산 완료 후 market_state를 '대기중'으로 초기화, eth_exit 상태도 리셋"""
        with self.lock:
            entry = self.market_state.get(market) or {}
            prev_status = entry.get("status")
            entry.update({
                "status": "대기중",
                "entry_price": None,
                "pnl_pct": None,
                "partial_taken": False,
                "remaining_qty": 0.0,
                "stop_loss_price": None,
                "take_profit_price": None,
                "risk_status": "-",
            })
            self.market_state[market] = entry
            if prev_status != "대기중":
                self._log_state("position_status", market=market, previous=prev_status, current="대기중")
            
            self._ensure_market_strategy_status(market)
            self.strategy_status_by_market[market]["exit"] = self._empty_market_exit_status()
            # ETH 시장 최종 청산 시 대시보드 eth_exit 상태도 빈 상태로 리셋
            if market == ETH_MARKET:
                self.strategy_status["eth_exit"] = self._empty_eth_exit_status()

    def update_market_snapshot(self, tickers: dict):
        """시세 조회 결과로 market_state 가격 정보를 갱신하고 last_update_time을 기록"""
        with self._lock:
            for market, t in tickers.items():
                if not isinstance(t, dict):
                    continue
                entry = self.market_state.get(market) or {}
                entry["price"] = t.get("price")
                rate = t.get("signed_change_rate")
                entry["day_change_pct"] = round(rate * 100, 2) if rate is not None else None
                self.market_state[market] = entry
            self.last_update_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def update_strategy_status(self, btc_filter_result: dict, eth_entry_result: dict):
        """대시보드 표시용 전략 상태(BTC 필터 / ETH 진입 상태) 갱신"""
        with self._lock:
            prev_eth_exit = self.strategy_status.get("eth_exit")
            if not isinstance(prev_eth_exit, dict):
                prev_eth_exit = self._empty_eth_exit_status()
            normalized_exit_checklist = prev_eth_exit.get("exit_checklist")
            if not isinstance(normalized_exit_checklist, dict):
                normalized_exit_checklist = self._default_exit_checklist()
            else:
                normalized_exit_checklist = self._normalize_exit_checklist(normalized_exit_checklist)

            self.strategy_status = {
                "btc_filter": {
                    "ok": bool(btc_filter_result.get("passed", btc_filter_result.get("ok", False))) if isinstance(btc_filter_result, dict) else None,
                    "reason": str(btc_filter_result.get("reason", "대기 중")) if isinstance(btc_filter_result, dict) else "대기 중",
                    "debug": btc_filter_result.get("debug", {}) if isinstance(btc_filter_result, dict) else {},
                },
                "eth_entry": {
                    "signal": eth_entry_result.get("signal") if isinstance(eth_entry_result, dict) else None,
                    "reason": str(eth_entry_result.get("reason", "대기 중")) if isinstance(eth_entry_result, dict) else "대기 중",
                    "entry_mode": str(eth_entry_result.get("entry_mode", "")) if isinstance(eth_entry_result, dict) else "",
                    "matched_conditions": int(eth_entry_result.get("matched_conditions", 0)) if isinstance(eth_entry_result, dict) else 0,
                    "total_conditions": int(eth_entry_result.get("total_conditions", 0)) if isinstance(eth_entry_result, dict) else 0,
                    "entry_checklist": eth_entry_result.get("entry_checklist", {}) if isinstance(eth_entry_result, dict) else {},
                    "debug": eth_entry_result.get("debug", {}) if isinstance(eth_entry_result, dict) else {},
                },
                "eth_exit": {
                    "reason": str(prev_eth_exit.get("reason", "") or ""),
                    "matched_conditions": int(prev_eth_exit.get("matched_conditions", 0) or 0),
                    "total_conditions": int(prev_eth_exit.get("total_conditions", 0) or 0),
                    "exit_checklist": normalized_exit_checklist,
                    "detail": prev_eth_exit.get("detail", {}) if isinstance(prev_eth_exit.get("detail"), dict) else {},
                },
            }
            self._ensure_market_strategy_status(ETH_MARKET)
            self.strategy_status_by_market[ETH_MARKET]["entry"] = dict(self.strategy_status["eth_entry"])

    def update_exit_status(self, reason: str, exit_checklist: dict, detail: dict):
        """대시보드/알림 공용 매도 상태 스냅샷 갱신"""
        with self._lock:
            normalized_checklist = self._normalize_exit_checklist(exit_checklist)
            matched = 0
            total = len(normalized_checklist)
            matched = sum(1 for item in normalized_checklist.values() if bool(item.get("pass", False)))
            self.strategy_status["eth_exit"] = {
                "reason": str(reason or ""),
                "matched_conditions": matched,
                "total_conditions": total,
                "exit_checklist": normalized_checklist,
                "detail": detail if isinstance(detail, dict) else {},
            }
            self._ensure_market_strategy_status(ETH_MARKET)
            self.strategy_status_by_market[ETH_MARKET]["exit"] = dict(self.strategy_status["eth_exit"])

    def update_last_exit_status(self, reason: str, detail: dict):
        # backward compatibility
        self.update_exit_status(reason, {}, detail)

    def summarize_early_move(self, trade_id, summary):
        with self.lock:
            self.early_move_summaries[trade_id] = summary

    def update_position_journal_metrics(self, trade_id, mfe, mae):
        with self.lock:
            if not trade_id:
                return
            self.position_journal[trade_id] = {
                'mfe': self._to_float(mfe, 0.0),
                'mae': self._to_float(mae, 0.0),
            }

    def _position_journal_summary_unlocked(self):
        entries = [v for v in self.position_journal.values() if isinstance(v, dict)]
        if not entries:
            return {
                'mfe_avg': 0.0,
                'mae_avg': 0.0,
                'count': 0,
            }

        mfe_values = [self._to_float(e.get('mfe', 0.0), 0.0) for e in entries]
        mae_values = [self._to_float(e.get('mae', 0.0), 0.0) for e in entries]
        count = len(entries)
        return {
            'mfe_avg': (sum(mfe_values) / count) if count else 0.0,
            'mae_avg': (sum(mae_values) / count) if count else 0.0,
            'count': count,
        }

    def get_position_journal_summary(self):
        with self.lock:
            return self._position_journal_summary_unlocked()

    def register_post_exit_review(self, trade_id, review):
        with self.lock:
            self.post_exit_reviews[trade_id] = review

    # main.py, dashboard.py와 호환: 자동매매 후속 리뷰 업데이트용 다양한 호출 방식 지원
    # tickers_by_market(dict) 또는 update(dict) 인자를 모두 허용
    def update_post_exit_reviews(self, tickers_by_market=None, update=None):
        """
        tickers_by_market: dict (기본)
        update: dict (호환성)
        둘 다 None이면 아무 작업 안 함
        """
        with self.lock:
            # tickers_by_market가 dict면 그 값을 사용
            if isinstance(tickers_by_market, dict):
                for trade_id, review in tickers_by_market.items():
                    if trade_id in self.post_exit_reviews and isinstance(review, dict):
                        self.post_exit_reviews[trade_id].update(review)
            # update가 dict이고 tickers_by_market가 None이면 update를 사용
            elif tickers_by_market is None and isinstance(update, dict):
                for trade_id, review in update.items():
                    if trade_id in self.post_exit_reviews and isinstance(review, dict):
                        self.post_exit_reviews[trade_id].update(review)
            # 둘 다 None이면 아무 작업 안 함
            else:
                return

    def add_execution_log(self, log):
        with self.lock:
            self.trades.append(log)

    def _coerce_trade_side(self, trade: dict) -> str:
        side = str((trade or {}).get('side', '') or '').upper()
        if side in ('BUY', 'SELL'):
            return side
        if self._trade_closed(trade):
            return 'SELL'
        if (trade or {}).get('exit_time') or (trade or {}).get('exit_reason'):
            return 'SELL'
        if (trade or {}).get('actual_exit_price') or (trade or {}).get('exit_price'):
            return 'SELL'
        if (trade or {}).get('entry_time'):
            return 'BUY'
        return ''

    def _is_final_sell_trade(self, trade: dict) -> bool:
        """
        최종 청산 거래 판별: 집계 대상 SELL 거래만 True 반환
        부분청산(partial_taken > 0, remaining_qty > 0)은 False 반환
        """
        if not isinstance(trade, dict):
            return False
        
        # side == "SELL" 또는 closed == True 필수
        side = str(trade.get('side', '') or '').upper()
        is_closed = bool(trade.get('closed', False))
        if side != 'SELL' and not is_closed:
            return False
        
        # partial_taken > 0은 부분청산 레코드이므로 제외
        partial_taken = self._to_float(trade.get('partial_taken', 0.0), 0.0)
        if partial_taken > 0:
            return False
        
        # remaining_qty > 0이면 아직 청산되지 않은 거래이므로 제외
        remaining_qty = self._to_float(trade.get('remaining_qty', 0.0), 0.0)
        if remaining_qty > 0:
            return False
        
        return True

    def _default_exit_checklist(self) -> dict:
        """ETH 청산 체크리스트 기본 템플릿(항목 고정)."""
        return {
            "hard_stop": {
                "label": "ETH하드손절",
                "pass": False,
                "value": None,
                "threshold": None,
            },
            "btc_exit": {
                "label": "BTC시장이탈",
                "pass": False,
                "value": None,
                "threshold": None,
            },
            "time_stop": {
                "label": "시간손절",
                "pass": False,
                "value": None,
                "threshold": None,
            },
            "partial_take_profit": {
                "label": "분할익절",
                "pass": False,
                "value": None,
                "threshold": None,
            },
            "breakeven_stop": {
                "label": "본전보호",
                "pass": False,
                "value": None,
                "threshold": None,
            },
            "trailing_stop": {
                "label": "트레일링",
                "pass": False,
                "value": None,
                "threshold": None,
            },
            "stop_loss": {
                "label": "일반손절",
                "pass": False,
                "value": None,
                "threshold": None,
            },
        }

    def _empty_market_entry_status(self) -> dict:
        return {
            "signal": None,
            "reason": "대기 중",
            "entry_mode": "",
            "matched_conditions": 0,
            "total_conditions": 0,
            "entry_checklist": {},
            "debug": {},
        }

    def _empty_market_exit_status(self) -> dict:
        return {
            "reason": "",
            "matched_conditions": 0,
            "total_conditions": len(self._default_exit_checklist()),
            "exit_checklist": self._default_exit_checklist(),
            "detail": {},
        }

    def _ensure_market_strategy_status(self, market: str):
        if market not in self.strategy_status_by_market or not isinstance(self.strategy_status_by_market.get(market), dict):
            self.strategy_status_by_market[market] = {
                "entry": self._empty_market_entry_status(),
                "exit": self._empty_market_exit_status(),
            }
        else:
            self.strategy_status_by_market[market].setdefault("entry", self._empty_market_entry_status())
            self.strategy_status_by_market[market].setdefault("exit", self._empty_market_exit_status())

    def _normalize_exit_checklist(self, exit_checklist: dict) -> dict:
        """입력 체크리스트를 기본 템플릿 기준으로 안전 정규화."""
        base = self._default_exit_checklist()
        if not isinstance(exit_checklist, dict):
            return base
        for key in base.keys():
            src = exit_checklist.get(key)
            if isinstance(src, dict):
                item = dict(base[key])
                if "label" in src and src.get("label"):
                    item["label"] = src.get("label")
                if "pass" in src:
                    item["pass"] = bool(src.get("pass", False))
                if "value" in src:
                    item["value"] = src.get("value")
                if "threshold" in src:
                    item["threshold"] = src.get("threshold")
                base[key] = item
        return base

    def _empty_eth_exit_status(self) -> dict:
        """대시보드 표시용 빈 eth_exit 상태 반환"""
        return self._empty_market_exit_status()

    def record_trade(self, trade):
        with self.lock:
            if not isinstance(trade, dict):
                return

            # Cash is reflected explicitly via update_cash_on_buy/update_cash_on_sell in execution flow.
            # Do not mutate available_cash_krw here to avoid double counting.

            saved_trade = dict(trade)
            side = self._coerce_trade_side(saved_trade)
            if side:
                saved_trade['side'] = side
            self.trades.append(saved_trade)

            if side != 'SELL':
                return

            self.exit_reason_stats[saved_trade.get('exit_reason', 'UNKNOWN')] += 1
            self.entry_mode_stats[saved_trade.get('entry_mode', 'UNKNOWN')] += 1

            if 'mfe_pct' in saved_trade:
                self.mfe_sum += self._to_float(saved_trade.get('mfe_pct', 0.0), 0.0)
                self.mfe_count += 1
            if 'mae_pct' in saved_trade:
                self.mae_sum += self._to_float(saved_trade.get('mae_pct', 0.0), 0.0)
                self.mae_count += 1

            pnl_krw = self._to_float(saved_trade.get('realized_pnl_krw', saved_trade.get('pnl_krw', 0.0)), 0.0)
            qty = self._to_float(saved_trade.get('qty', 0.0), 0.0)
            entry_price = self._to_float(saved_trade.get('actual_entry_price') or saved_trade.get('entry_price') or 0.0, 0.0)
            invested_krw = entry_price * qty

            self.daily_pnl += pnl_krw
            if invested_krw > 0:
                self.daily_invested += invested_krw

            prev_losses = self._consecutive_losses
            if pnl_krw < 0:
                self._consecutive_losses += 1
            else:
                self._consecutive_losses = 0
            if prev_losses != self._consecutive_losses:
                self._log_state("consecutive_losses", previous=prev_losses, current=self._consecutive_losses, trade_id=saved_trade.get('trade_id'), pnl_krw=round(pnl_krw, 2))

            cfg = __import__('config')
            max_daily_loss_percent = float(
                getattr(cfg, 'MAX_DAILY_LOSS_PERCENT', getattr(cfg, 'DAY_MAX_LOSS_PERCENT', 0.0)) or 0.0
            )
            if self.daily_invested > 0 and max_daily_loss_percent > 0:
                loss_pct = (self.daily_pnl / self.daily_invested) * 100
                if loss_pct <= -max_daily_loss_percent:
                    if not self.daily_halt:
                        self.daily_halt = True
                        self._log_state("daily_halt", loss_pct=round(loss_pct, 4), threshold=-max_daily_loss_percent, trade_id=saved_trade.get('trade_id'))

    def _get_closed_sell_trades_for_date(self, target_date=None) -> list:
        date_str = str(target_date or datetime.now().date())
        return [
            t
            for t in self.trades
            if self._coerce_trade_side(t) == 'SELL'
            and self._trade_time_text(t).startswith(date_str)
        ]

    def _get_sell_trades_for_date(self, report_date=None):
        with self.lock:
            return self._get_closed_sell_trades_for_date(report_date)

    def increment_consecutive_loss(self):
        with self.lock:
            self._consecutive_losses += 1

    def reset_consecutive_losses(self):
        with self.lock:
            self._consecutive_losses = 0

    def get_consecutive_losses(self):
        with self.lock:
            return self._consecutive_losses

    def can_open_position(
        self,
        max_open_positions: int,
        max_consecutive_losses: int,
        reentry_cooldown_seconds: int,
        current_open_positions: int = 0,
        market: str = "",
    ) -> dict:
        """
        신규 포지션 진입 가능 여부 판단

        다음 조건을 모두 만족해야 진입 가능:
        1. 현재 보유 포지션 수 < max_open_positions
        2. 연속 손실 횟수 < max_consecutive_losses
        3. 연속 손실 cooldown 종료 후 다시 진입 가능
        """
        now = time.time()
        with self._lock:
            if current_open_positions >= max_open_positions:
                return {
                    "can_open": False,
                    "reason": f"MAX_OPEN_POSITIONS_LIMIT_{current_open_positions}/{max_open_positions}",
                    "consecutive_losses": self._consecutive_losses,
                }

            if market:
                market_remaining = 0
                if reentry_cooldown_seconds > 0:
                    last_exit_ts = float(self.last_exit_ts_by_market.get(market, 0.0) or 0.0)
                    if last_exit_ts > 0:
                        market_remaining = int((last_exit_ts + float(reentry_cooldown_seconds)) - now)
                        market_remaining = max(0, market_remaining)
                if market_remaining > 0:
                    return {
                        "can_open": False,
                        "reason": f"REENTRY_COOLDOWN_{market_remaining}s",
                        "detail": "MARKET_REENTRY_COOLDOWN_ACTIVE",
                        "consecutive_losses": self._consecutive_losses,
                    }

            if now < self._reentry_cooldown_until:
                remaining = int(self._reentry_cooldown_until - now)
                return {
                    "can_open": False,
                    "reason": f"REENTRY_COOLDOWN_{remaining}s",
                    "detail": "LEGACY_GLOBAL_REENTRY_COOLDOWN_ACTIVE",
                    "consecutive_losses": self._consecutive_losses,
                }

            if (
                self._reentry_cooldown_until > 0
                and now >= self._reentry_cooldown_until
                and self._consecutive_losses >= max_consecutive_losses
            ):
                self._consecutive_losses = 0
                self._reentry_cooldown_until = 0.0

            if self._consecutive_losses >= max_consecutive_losses:
                if self._reentry_cooldown_until <= 0:
                    self._reentry_cooldown_until = now + reentry_cooldown_seconds
                return {
                    "can_open": False,
                    "reason": f"CONSECUTIVE_LOSS_LIMIT_{self._consecutive_losses}",
                    "detail": "CONSECUTIVE_LOSS_LIMIT_REACHED",
                    "consecutive_losses": self._consecutive_losses,
                }

            return {
                "can_open": True,
                "reason": "OK",
                "detail": "RISK_CHECK_PASSED",
                "consecutive_losses": self._consecutive_losses,
            }

    def get_risk_status(self):
        with self.lock:
            return {
                'daily_halt': self.daily_halt,
                'consecutive_losses': self.consecutive_losses
            }

    def is_daily_halt(self):
        with self.lock:
            return self.daily_halt

    def get_daily_loss_pct(self):
        with self.lock:
            if self.daily_invested == 0:
                return 0.0
            return self.daily_pnl / self.daily_invested * 100

    def _trade_fee_krw(self, trade: dict) -> float:
        fee = trade.get('fee_krw')
        if not self._is_blank(fee):
            return self._to_float(fee, 0.0)
        buy_fee = trade.get('buy_fee_krw')
        sell_fee = trade.get('sell_fee_krw')
        buy_val = self._to_float(buy_fee, 0.0)
        sell_val = self._to_float(sell_fee, 0.0)
        if not self._is_blank(buy_fee) and not self._is_blank(sell_fee):
            return buy_val + sell_val
        if not self._is_blank(buy_fee):
            return buy_val
        if not self._is_blank(sell_fee):
            return sell_val
        return 0.0

    def _build_daily_report_unlocked(self, target_date=None) -> dict:
        date_str = str(target_date or datetime.now().date())
        today_str = str(datetime.now().date())
        sell_trades = self._get_closed_sell_trades_for_date(date_str)
        
        # 최종 청산 거래만 집계 (부분청산 제외)
        final_sell_trades = [t for t in sell_trades if self._is_final_sell_trade(t)]

        total = len(final_sell_trades)
        win_count = sum(1 for t in final_sell_trades if self._to_float(t.get('pnl_krw', 0.0), 0.0) > 0)
        loss_count = sum(1 for t in final_sell_trades if self._to_float(t.get('pnl_krw', 0.0), 0.0) < 0)

        pnl_from_trades = sum(self._to_float(t.get('pnl_krw', 0.0), 0.0) for t in final_sell_trades)
        invested_from_trades = sum(
            self._to_float(t.get('actual_entry_price') or t.get('entry_price') or 0.0, 0.0)
            * self._to_float(t.get('qty', 0.0), 0.0)
            for t in final_sell_trades
        )
        today_fee_krw = sum(self._trade_fee_krw(t) for t in final_sell_trades)

        # 오늘 리포트는 state 집계값 우선, 과거 날짜는 trade 합산값 사용
        today_pnl_krw = float(self.daily_pnl if date_str == today_str else pnl_from_trades)
        daily_invested_krw = float(self.daily_invested if date_str == today_str else invested_from_trades)
        today_pnl_pct = (today_pnl_krw / daily_invested_krw * 100) if daily_invested_krw > 0 else 0.0

        portfolio = self._portfolio_unlocked()
        estimated_asset_krw = float(portfolio.get('total_equity_krw', 0.0) or 0.0)

        report = {
            'date': date_str,
            'today_pnl_krw': today_pnl_krw,
            'today_pnl_pct': today_pnl_pct,
            'today_fee_krw': today_fee_krw,
            'today_trade_count': total,
            'today_win_count': win_count,
            'today_loss_count': loss_count,
            'win_rate': (win_count / total * 100) if total else 0.0,
            'estimated_asset_krw': estimated_asset_krw,
            'available_cash_krw': float(portfolio.get('available_cash_krw', 0.0) or 0.0),
            'open_position_value_krw': float(portfolio.get('open_position_value_krw', 0.0) or 0.0),
            'unrealized_pnl_krw': float(portfolio.get('unrealized_pnl_krw', 0.0) or 0.0),
            'daily_invested_krw': daily_invested_krw,
            'daily_halt': self.daily_halt,
            'consecutive_losses': self.consecutive_losses,
            'hourly_pnl': today_pnl_krw,
            'loss_pct': today_pnl_pct,
            # backward compatibility keys
            'daily_pnl': today_pnl_krw,
            'daily_invested': daily_invested_krw,
            'trade_count': total,
            'wins': win_count,
            'total_pnl_krw': today_pnl_krw,
        }
        return report

    def get_daily_report(self, target_date=None):
        with self.lock:
            return self._build_daily_report_unlocked(target_date)

    def get_daily_trade_report(self, target_date=None):
        with self.lock:
            date_str = str(target_date or datetime.now().date())
            trades = self._get_closed_sell_trades_for_date(date_str)
            entry_mode_stats = defaultdict(int)
            exit_reason_stats = defaultdict(int)
            win_count = 0

            for trade in trades:
                entry_mode_stats[trade.get('entry_mode', 'UNKNOWN')] += 1
                exit_reason_stats[trade.get('exit_reason', 'UNKNOWN')] += 1
                if self._to_float(trade.get('pnl_krw', 0), 0.0) > 0:
                    win_count += 1

            journal_summary = self._position_journal_summary_unlocked()
            return {
                'trade_count': len(trades),
                'entry_mode_stats': dict(entry_mode_stats),
                'exit_reason_stats': dict(exit_reason_stats),
                'mfe_avg': journal_summary['mfe_avg'],
                'mae_avg': journal_summary['mae_avg'],
                'win_rate': (win_count / len(trades) * 100) if trades else 0.0,
                'daily_pnl': sum(self._to_float(t.get('pnl_krw', 0), 0.0) for t in trades),
                'today_fee_krw': sum(self._trade_fee_krw(t) for t in trades),
            }

    def get_exit_reason_stats(self):
        with self.lock:
            return dict(self.exit_reason_stats)

    def get_entry_mode_stats(self):
        with self.lock:
            return dict(self.entry_mode_stats)

    def reset_daily(self):
        with self.lock:
            self.daily_pnl = 0.0
            self.daily_invested = 0.0
            self.daily_halt = False
            self._consecutive_losses = 0
            self._reentry_cooldown_until = 0.0
            self.exit_reason_stats.clear()
            self.entry_mode_stats.clear()
            self.mfe_sum = 0.0
            self.mae_sum = 0.0
            self.mfe_count = 0
            self.mae_count = 0
            self.position_journal.clear()

    def get_dashboard_data(self, buy_amount_krw: float) -> dict:
        """대시보드용 전체 상태 데이터를 dict로 반환"""
        with self._lock:
            try:
                buy_amount_krw = float(buy_amount_krw)
            except Exception:
                buy_amount_krw = 0.0
            today_report = self._build_daily_report_unlocked(str(datetime.now().date()))
            daily_pnl = self._to_float(today_report.get("today_pnl_krw", 0.0), 0.0)
            total_pnl_pct = self._to_float(today_report.get("today_pnl_pct", 0.0), 0.0)
            total = int(self._to_float(today_report.get("today_trade_count", 0), 0.0))
            win_rate = self._to_float(today_report.get("win_rate", 0.0), 0.0)
            estimated_asset = self._to_float(today_report.get("estimated_asset_krw", 0.0), 0.0)
            # 보유 중인 마켓 수 (market_state 중 dict이고 status == "보유중")
            market_dicts = [
                v for v in self.market_state.values()
                if isinstance(v, dict) and v.get("status") == "보유중"
            ]
            # TODO(maintenance): holdings is currently informational only and not returned.
            # Verify external usage before removal.
            holdings = len(market_dicts)

            btc_market = self.market_state.get(BTC_MARKET, {})
            eth_market = self.market_state.get(ETH_MARKET, {})
            if not isinstance(btc_market, dict):
                btc_market = {}
            if not isinstance(eth_market, dict):
                eth_market = {}

            # markets 리스트: dict 형태 market_state 값만 (bot_running 같은 bool 제외)
            markets_list = [
                dict(v, market=k)
                for k, v in self.market_state.items()
                if isinstance(v, dict)
            ]

            portfolio = self._portfolio_unlocked()  # 이미 _lock 보유 중 → 내부 메서드 사용
            self._ensure_market_strategy_status(ETH_MARKET)
            eth_entry = self.strategy_status_by_market.get(ETH_MARKET, {}).get("entry", self._empty_market_entry_status())
            eth_exit = self.strategy_status_by_market.get(ETH_MARKET, {}).get("exit", self.strategy_status.get("eth_exit"))
            if not isinstance(eth_exit, dict):
                eth_exit = self._empty_eth_exit_status()
            eth_exit_checklist = self._normalize_exit_checklist(eth_exit.get("exit_checklist"))
            eth_exit_reason = str(eth_exit.get("reason", "") or "")
            eth_exit_detail = eth_exit.get("detail", {}) if isinstance(eth_exit.get("detail"), dict) else {}
            eth_exit_matched = int(eth_exit.get("matched_conditions", 0) or 0)
            eth_exit_total = int(eth_exit.get("total_conditions", len(eth_exit_checklist)) or 0)
            if eth_exit_total <= 0:
                eth_exit_total = len(eth_exit_checklist)

            return {
                "bot_status": "운영 중" if self.bot_running else "중단",
                "current_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "last_update_time": self.last_update_time,
                "summary": {
                    "today_pnl_krw": round(daily_pnl),
                    "today_pnl_pct": round(total_pnl_pct, 2),
                    "today_fee_krw": round(self._to_float(today_report.get("today_fee_krw", 0.0), 0.0)),
                    "estimated_asset_krw": round(estimated_asset),
                    "today_trade_count": total,
                    "today_win_rate": round(win_rate, 1),
                    "available_cash_krw": portfolio["available_cash_krw"],
                    "holding_value_krw": portfolio["holding_value_krw"],
                    "open_position_value_krw": portfolio["open_position_value_krw"],
                    "unrealized_pnl_krw": portfolio["unrealized_pnl_krw"],
                    "total_equity_krw": portfolio["total_equity_krw"],
                },
                "overview": {
                    "btc_price": btc_market.get("price"),
                    "eth_price": eth_market.get("price"),
                    "btc_day_change_pct": btc_market.get("day_change_pct"),
                    "eth_day_change_pct": eth_market.get("day_change_pct"),
                    "btc_filter_ok": self.strategy_status.get("btc_filter", {}).get("ok"),
                    "btc_filter_reason": self.strategy_status.get("btc_filter", {}).get("reason"),
                    "eth_entry_signal": eth_entry.get("signal"),
                    "eth_entry_reason": eth_entry.get("reason"),
                    "eth_entry_mode": eth_entry.get("entry_mode"),
                    "eth_entry_matched_conditions": eth_entry.get("matched_conditions", 0),
                    "eth_entry_total_conditions": eth_entry.get("total_conditions", 0),
                    "eth_entry_checklist": eth_entry.get("entry_checklist", {}),
                    "last_exit_reason": eth_exit_reason,
                    "last_exit_detail": eth_exit_detail,
                    "eth_exit_reason": eth_exit_reason,
                    "eth_exit_matched_conditions": eth_exit_matched,
                    "eth_exit_total_conditions": eth_exit_total,
                    "eth_exit_checklist": eth_exit_checklist,
                    "eth_exit_detail": eth_exit_detail,
                    "market_strategy_status": dict(self.strategy_status_by_market),
                },
                "markets": markets_list,
                "recent_trades": list(reversed(list(self.trades)[-20:])),
            }
