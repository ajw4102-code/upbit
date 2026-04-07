# trade_logger.py

import json
import os
import shutil
import threading
from datetime import datetime


class TradeLogger:
    def __init__(self, path='trades.json'):
        self.path = path
        self.lock = threading.RLock()
        if not os.path.exists(self.path):
            with open(self.path, 'w', encoding='utf-8') as f:
                json.dump([], f, ensure_ascii=False)

    def _normalize_trade_record(self, trade):
        # 모든 필드를 안전하게 포함, 없으면 기본값
        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        def safe_float(x):
            try:
                return float(x)
            except Exception:
                return 0.0
        def safe_int(x):
            try:
                return int(x)
            except Exception:
                return 0
        def safe_str(x):
            return str(x) if x is not None else ''
        def safe_bool(x):
            if isinstance(x, bool):
                return x
            if isinstance(x, str):
                return x.lower() in ['1', 'true', 'yes', 'on']
            return bool(x)

        fields = [
            'trade_id', 'market', 'side', 'entry_time', 'exit_time', 'entry_price', 'actual_entry_price',
            'exit_price', 'actual_exit_price', 'partial_exit_price', 'final_exit_price',
            'qty', 'remaining_qty', 'pnl_pct', 'pnl_krw', 'fee_krw', 'buy_fee_krw', 'sell_fee_krw',
            'realized_pnl_krw', 'realized_sell_fee_krw', 'recovered_cash_krw', 'partial_exit_count',
            'hold_seconds', 'hold_minutes', 'entry_reason', 'exit_reason', 'entry_mode', 'signal',
            'entry_signal_snapshot', 'market_context', 'partial_taken', 'breakeven_armed',
            'mfe_pct', 'mae_pct', 'highest_price', 'lowest_price_after_entry', 'early_move_summary',
            'post_exit_5m_price', 'post_exit_15m_price', 'post_exit_1h_price',
            'post_exit_upside_pct', 'post_exit_downside_pct', 'partial_exits', 'closed', 'created_at', 'updated_at'
        ]
        norm = {}
        for f in fields:
            if f in trade:
                norm[f] = trade[f]
            else:
                # 기본값 지정
                if f in ['pnl_pct', 'pnl_krw', 'fee_krw', 'buy_fee_krw', 'sell_fee_krw', 'realized_pnl_krw', 'realized_sell_fee_krw', 'recovered_cash_krw', 'partial_exit_count', 'hold_seconds', 'hold_minutes', 'qty', 'remaining_qty', 'mfe_pct', 'mae_pct', 'highest_price', 'lowest_price_after_entry', 'post_exit_5m_price', 'post_exit_15m_price', 'post_exit_1h_price', 'post_exit_upside_pct', 'post_exit_downside_pct', 'partial_exit_price', 'final_exit_price', 'actual_entry_price', 'actual_exit_price', 'entry_price', 'exit_price', 'partial_taken']:
                    norm[f] = 0.0
                elif f in ['closed', 'breakeven_armed']:
                    norm[f] = False
                elif f in ['market_context', 'entry_signal_snapshot', 'early_move_summary']:
                    norm[f] = {}
                elif f in ['partial_exits']:
                    norm[f] = []
                elif f in ['created_at', 'updated_at']:
                    norm[f] = now_str
                else:
                    norm[f] = ''
        side_val = safe_str(norm.get('side', '')).upper()
        if side_val not in ['BUY', 'SELL']:
            side_val = ''
        norm['side'] = side_val
        # 타입 보정
        norm['pnl_pct'] = safe_float(norm['pnl_pct'])
        norm['pnl_krw'] = safe_float(norm['pnl_krw'])
        norm['fee_krw'] = safe_float(norm['fee_krw'])
        norm['buy_fee_krw'] = safe_float(norm['buy_fee_krw'])
        norm['sell_fee_krw'] = safe_float(norm['sell_fee_krw'])
        norm['realized_pnl_krw'] = safe_float(norm['realized_pnl_krw'])
        norm['realized_sell_fee_krw'] = safe_float(norm['realized_sell_fee_krw'])
        norm['recovered_cash_krw'] = safe_float(norm['recovered_cash_krw'])
        norm['partial_exit_count'] = safe_int(norm['partial_exit_count'])
        norm['hold_seconds'] = safe_float(norm['hold_seconds'])
        norm['hold_minutes'] = safe_float(norm['hold_minutes'])
        norm['qty'] = safe_float(norm['qty'])
        norm['remaining_qty'] = safe_float(norm['remaining_qty'])
        # For open BUY records (not closed), ensure remaining_qty == qty
        if norm.get('side') == 'BUY' and not norm.get('closed', False):
            if norm['remaining_qty'] == 0.0 or norm['remaining_qty'] is None:
                norm['remaining_qty'] = norm['qty']
        # For closed SELL records, remaining_qty must be 0
        if norm.get('side') == 'SELL' and norm.get('closed', False):
            norm['remaining_qty'] = 0.0
        norm['mfe_pct'] = safe_float(norm['mfe_pct'])
        norm['mae_pct'] = safe_float(norm['mae_pct'])
        norm['highest_price'] = safe_float(norm['highest_price'])
        norm['lowest_price_after_entry'] = safe_float(norm['lowest_price_after_entry'])
        norm['post_exit_5m_price'] = safe_float(norm['post_exit_5m_price'])
        norm['post_exit_15m_price'] = safe_float(norm['post_exit_15m_price'])
        norm['post_exit_1h_price'] = safe_float(norm['post_exit_1h_price'])
        norm['post_exit_upside_pct'] = safe_float(norm['post_exit_upside_pct'])
        norm['post_exit_downside_pct'] = safe_float(norm['post_exit_downside_pct'])
        norm['partial_exit_price'] = safe_float(norm['partial_exit_price'])
        norm['final_exit_price'] = safe_float(norm['final_exit_price'])
        norm['actual_entry_price'] = safe_float(norm['actual_entry_price'])
        norm['actual_exit_price'] = safe_float(norm['actual_exit_price'])
        norm['entry_price'] = safe_float(norm['entry_price'])
        norm['exit_price'] = safe_float(norm['exit_price'])
        norm['partial_taken'] = safe_float(norm['partial_taken'])
        norm['closed'] = safe_bool(norm['closed'])
        norm['breakeven_armed'] = safe_bool(norm['breakeven_armed'])
        if not isinstance(norm.get('partial_exits'), list):
            norm['partial_exits'] = []
        # created_at/updated_at
        if not norm.get('created_at'):
            norm['created_at'] = now_str
        norm['updated_at'] = now_str
        return norm

    def _write_all(self, trades):
        tmp_path = f"{self.path}.tmp"
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(trades, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.path)

    def _log(self, event, **kwargs):
        parts = []
        for k, v in kwargs.items():
            if v is None:
                continue
            if isinstance(v, str) and not v.strip():
                continue
            parts.append(f"{k}={v}")
        body = " | ".join(parts)
        print(f"[TRADE_LOG] {event} | {body}" if body else f"[TRADE_LOG] {event}")

    def _is_effective_update_value(self, key, old_value, new_value):
        if new_value is None:
            return False

        # 빈 문자열은 기존 유효 문자열을 덮지 않음
        if isinstance(new_value, str) and new_value.strip() == "":
            return old_value in (None, "", 0, 0.0)

        numeric_keys = {
            'entry_price', 'actual_entry_price', 'exit_price', 'actual_exit_price',
            'qty', 'remaining_qty', 'pnl_pct', 'pnl_krw', 'fee_krw', 'buy_fee_krw',
            'sell_fee_krw', 'realized_pnl_krw', 'realized_sell_fee_krw', 'recovered_cash_krw', 'partial_exit_count',
            'hold_seconds', 'hold_minutes', 'partial_exit_price', 'final_exit_price',
        }
        if key in numeric_keys:
            try:
                new_num = float(new_value)
            except Exception:
                return False
            if new_num == 0.0 and old_value not in (None, "", 0, 0.0):
                return False
            return True

        if key == 'closed':
            return bool(new_value) != bool(old_value)

        return True

    def _find_trade_index(self, trades, trade_id, update):
        def _to_float(v, default=0.0):
            if v is None:
                return float(default)
            if isinstance(v, str) and v.strip().lower() in {'', 'null', 'none'}:
                return float(default)
            try:
                return float(v)
            except Exception:
                return float(default)

        if trade_id:
            for idx, t in enumerate(trades):
                if t.get('trade_id') == trade_id:
                    return idx

        # 제한적 fallback: market + entry_time + closed + entry_price/actual_entry_price
        market = (update or {}).get('market')
        entry_time = (update or {}).get('entry_time')
        closed = (update or {}).get('closed')
        actual_entry_price = (update or {}).get('actual_entry_price')
        entry_price = (update or {}).get('entry_price')
        if market and entry_time:
            for idx, t in enumerate(trades):
                if t.get('market') != market:
                    continue
                if t.get('entry_time') != entry_time:
                    continue
                if closed is not None and bool(t.get('closed', False)) != bool(closed):
                    continue
                if actual_entry_price not in (None, '', 0, 0.0):
                    if _to_float(t.get('actual_entry_price', 0), 0.0) != _to_float(actual_entry_price, 0.0):
                        continue
                elif entry_price not in (None, '', 0, 0.0):
                    if _to_float(t.get('entry_price', 0), 0.0) != _to_float(entry_price, 0.0):
                        continue
                return idx
        return None

    def append_trade(self, trade):
        with self.lock:
            if "entry_price" not in trade or trade.get("entry_price") in [0, 0.0, None, ""]:
                trade["entry_price"] = trade.get("actual_entry_price", 0)
            if not str(trade.get("side", "") or "").upper() in ["BUY", "SELL"]:
                trade["side"] = "BUY"
            trade.setdefault("partial_exits", [])
            trades = self.all_trades()
            trade_id = trade.get('trade_id')
            if trade_id:
                idx = self._find_trade_index(trades, trade_id, trade)
                if idx is not None:
                    existing = trades[idx].copy()
                    for k, v in trade.items():
                        if self._is_effective_update_value(k, existing.get(k), v):
                            existing[k] = v
                    trades[idx] = self._normalize_trade_record(existing)
                    self._write_all(trades)
                    self._log("append_upsert", trade_id=trade_id, market=existing.get("market"), closed=existing.get("closed"))
                    return
            norm_trade = self._normalize_trade_record(trade)
            trades.append(norm_trade)
            self._write_all(trades)
            self._log("append_create", trade_id=norm_trade.get("trade_id"), market=norm_trade.get("market"), side=norm_trade.get("side"), closed=norm_trade.get("closed"))

    def update_trade(self, trade_id, update):
        with self.lock:
            if not trade_id and not isinstance(update, dict):
                self._log("update_skip", reason="invalid_args", trade_id=trade_id)
                return
            trades = self.all_trades()
            idx = self._find_trade_index(trades, trade_id, update or {})
            if idx is None:
                self._log("update_skip", reason="target_not_found", trade_id=trade_id, market=(update or {}).get("market"), entry_time=(update or {}).get("entry_time"))
                return

            base = trades[idx].copy()
            patch = {k: v for k, v in (update or {}).items() if v is not None}
            partial_leg_qty = patch.get('qty', 0.0)

            # 기존 total qty가 유효하면 부분/최종 청산의 체결수량으로 덮어쓰지 않음
            if 'qty' in patch:
                try:
                    old_qty = float(base.get('qty', 0.0) or 0.0)
                    new_qty = float(patch.get('qty', 0.0) or 0.0)
                    if old_qty > 0 and new_qty > 0 and new_qty < old_qty:
                        patch.pop('qty', None)
                except Exception:
                    pass

            # 부분청산 업데이트는 qty(총 진입 수량)를 leg 수량으로 덮어쓰지 않음
            if patch.get('partial') is True and 'qty' in patch:
                patch.pop('qty', None)

            # final close 시 잔량은 미세 오차를 0으로 정리
            if patch.get('closed') is True and 'remaining_qty' in patch:
                try:
                    rem = float(patch.get('remaining_qty') or 0.0)
                    patch['remaining_qty'] = 0.0 if abs(rem) < 1e-12 else rem
                except Exception:
                    patch['remaining_qty'] = 0.0

            # partial exit 누적 정보는 final close와 분리해 누적 저장
            if patch.get('partial') is True and 'partial_exits' not in patch:
                partial_list = base.get('partial_exits')
                if not isinstance(partial_list, list):
                    partial_list = []
                partial_list.append({
                    'time': patch.get('exit_time', base.get('updated_at', '')),
                    'price': patch.get('actual_exit_price', patch.get('exit_price', 0.0)),
                    'qty': partial_leg_qty,
                    'pnl_pct': patch.get('pnl_pct', 0.0),
                    'pnl_krw': patch.get('pnl_krw', 0.0),
                    'fee_krw': patch.get('fee_krw', 0.0),
                    'exit_reason': patch.get('exit_reason', base.get('exit_reason', '')),
                    'remaining_qty': patch.get('remaining_qty', base.get('remaining_qty', 0.0)),
                })
                base['partial_exits'] = partial_list
                # partial은 final close가 아니므로 closed를 강제로 True로 바꾸지 않음
                if patch.get('closed') is True:
                    patch['closed'] = bool(base.get('closed', False))
                self._log("update_partial", trade_id=base.get('trade_id') or trade_id, market=base.get('market'), qty=patch.get('qty'), remaining_qty=patch.get('remaining_qty'), exit_reason=patch.get('exit_reason'))

            for k, v in patch.items():
                if self._is_effective_update_value(k, base.get(k), v):
                    base[k] = v

            if str(base.get('side', '') or '').upper() not in ['BUY', 'SELL']:
                if bool(base.get('closed', False)) or base.get('exit_time') or base.get('exit_reason'):
                    base['side'] = 'SELL'

            trades[idx] = self._normalize_trade_record(base)
            self._write_all(trades)
            self._log("update_applied", trade_id=trades[idx].get('trade_id') or trade_id, market=trades[idx].get('market'), closed=trades[idx].get('closed'), remaining_qty=trades[idx].get('remaining_qty'), exit_reason=trades[idx].get('exit_reason'))

    def get_trade(self, trade_id):
        with self.lock:
            trades = self.all_trades()
            for t in trades:
                if t.get('trade_id') == trade_id:
                    return t
            return None

    def all_trades(self):
        with self.lock:
            if not os.path.exists(self.path):
                return []
            with open(self.path, 'r', encoding='utf-8') as f:
                return json.load(f)


# ──────────────────────────────────────────────
#  Auto-Fix Phase 2 ─ trades.json 자동 정정 도구
# ──────────────────────────────────────────────

def _af_safe_float(x, default=0.0):
    """Auto-Fix 내부 전용 float 변환."""
    try:
        return float(x)
    except Exception:
        return default


def backup_trades_file(path='trades.json'):
    """
    trades.json 원본을 타임스탬프 백업 파일로 복사.
    성공 시 백업 경로 반환, 실패 시 None 반환.
    """
    if not os.path.exists(path):
        print(f"[AUTOFIX] 백업 실패: {path} 없음")
        return None
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    base = os.path.splitext(path)[0]
    backup_path = f"{base}.backup.{ts}.json"
    if os.path.exists(backup_path):
        print(f"[AUTOFIX] 백업 파일 이미 존재: {backup_path}")
        return None
    shutil.copy2(path, backup_path)
    print(f"[AUTOFIX] 백업 완료: {backup_path}")
    return backup_path


def analyze_trade_record(record):
    """
    단일 레코드를 분석해 dict 반환:
      issues              - 발견된 문제 목록
      safe_fixes          - 적용 가능한 안전 수정 목록
      unsafe_or_skipped   - 자동 수정 금지 항목 목록 (보고만)
      normalized_preview  - 수정 시 예상 결과 일부
    """
    issues = []
    safe_fixes = []
    unsafe_or_skipped = []
    preview = {}

    trade_id           = record.get('trade_id', '')
    closed             = record.get('closed', False)
    if isinstance(closed, str):
        closed = closed.lower() in ('true', '1', 'yes')

    remaining_qty_raw  = record.get('remaining_qty')
    actual_exit_price  = _af_safe_float(record.get('actual_exit_price', 0))
    final_exit_price   = _af_safe_float(record.get('final_exit_price', 0))
    exit_time          = record.get('exit_time', '') or ''
    fee_krw            = _af_safe_float(record.get('fee_krw', 0))
    buy_fee_krw        = _af_safe_float(record.get('buy_fee_krw', 0))
    sell_fee_krw       = _af_safe_float(record.get('sell_fee_krw', 0))
    side               = str(record.get('side', '') or '').upper()
    pnl_krw            = _af_safe_float(record.get('pnl_krw', 0))
    partial_exits      = record.get('partial_exits')
    entry_price        = _af_safe_float(record.get('entry_price', 0))
    actual_entry_price = _af_safe_float(record.get('actual_entry_price', 0))

    # remaining_qty float 변환 (None은 None 유지)
    rq_val = None
    if remaining_qty_raw is not None:
        try:
            rq_val = float(remaining_qty_raw)
        except Exception:
            rq_val = None

    # ── 1. closed=False 인데 종료 흔적이 충분한 레코드 ──
    has_exit_evidence = (actual_exit_price > 0 or final_exit_price > 0 or bool(exit_time.strip()))
    if (not closed) and has_exit_evidence and (rq_val is not None) and rq_val <= 0:
        issues.append('closed_mismatch')
        safe_fixes.append('set_closed_true')
        preview['closed'] = True

    # ── 2. fee_krw 누락 (buy/sell 합산으로 채울 수 있는 경우) ──
    if fee_krw == 0.0 and (buy_fee_krw > 0 or sell_fee_krw > 0):
        issues.append('fee_krw_missing')
        safe_fixes.append('fill_fee_krw')
        preview['fee_krw'] = round(buy_fee_krw + sell_fee_krw, 10)

    # ── 3. remaining_qty 비정상 ──
    if rq_val is not None and rq_val != 0.0 and abs(rq_val) < 1e-9:
        issues.append('remaining_qty_tiny_float')
        safe_fixes.append('zero_remaining_qty')
        preview['remaining_qty'] = 0.0

    if closed and remaining_qty_raw is None:
        issues.append('remaining_qty_none_closed')
        safe_fixes.append('zero_remaining_qty')
        preview['remaining_qty'] = 0.0

    # ── 4. partial_exits 구조 비정상 ──
    if partial_exits is None:
        issues.append('partial_exits_none')
        safe_fixes.append('fix_partial_exits_to_list')
        preview['partial_exits'] = []
    elif isinstance(partial_exits, dict):
        issues.append('partial_exits_dict')
        safe_fixes.append('fix_partial_exits_to_list')
        preview['partial_exits'] = [partial_exits]
    elif isinstance(partial_exits, list):
        bad = [e for e in partial_exits if not isinstance(e, dict)]
        if bad:
            issues.append('partial_exits_has_non_dict_elements')
            unsafe_or_skipped.append('partial_exits_non_dict_elements_skipped')

    # ── 5. side 누락 (종료 흔적 충분 + 충돌 없을 때만) ──
    if side not in ('BUY', 'SELL'):
        if closed and bool(exit_time.strip()) and actual_exit_price > 0 and pnl_krw != 0.0:
            issues.append('side_missing_closed')
            safe_fixes.append('set_side_sell')
            preview['side'] = 'SELL'
        else:
            unsafe_or_skipped.append('side_missing_insufficient_evidence')

    # ── unsafe: entry_price 0 (추정 불가) ──
    if entry_price == 0.0 and actual_entry_price == 0.0:
        unsafe_or_skipped.append('entry_price_zero_no_autofix')

    # ── unsafe: trade_id 없음 ──
    if not trade_id:
        unsafe_or_skipped.append('trade_id_missing_no_autofix')

    return {
        'trade_id': trade_id,
        'issues': issues,
        'safe_fixes': safe_fixes,
        'unsafe_or_skipped': unsafe_or_skipped,
        'normalized_preview': preview,
    }


def autofix_trade_record(record):
    """
    안전한 보정만 적용.
    반환: (modified: bool, changes: list[str], result: dict)
    기존 정상값은 절대 덮어쓰지 않음.
    """
    analysis = analyze_trade_record(record)
    safe_fixes = analysis['safe_fixes']
    if not safe_fixes:
        return False, [], record

    result = dict(record)
    changes = []

    if 'set_closed_true' in safe_fixes:
        result['closed'] = True
        changes.append('closed: False → True')

    if 'fill_fee_krw' in safe_fixes:
        buy_fee  = _af_safe_float(record.get('buy_fee_krw', 0))
        sell_fee = _af_safe_float(record.get('sell_fee_krw', 0))
        result['fee_krw'] = round(buy_fee + sell_fee, 10)
        changes.append(f'fee_krw: 0 → {result["fee_krw"]}')

    if 'zero_remaining_qty' in safe_fixes:
        result['remaining_qty'] = 0.0
        changes.append('remaining_qty → 0.0')

    if 'fix_partial_exits_to_list' in safe_fixes:
        pe = record.get('partial_exits')
        if pe is None:
            result['partial_exits'] = []
            changes.append('partial_exits: None → []')
        elif isinstance(pe, dict):
            result['partial_exits'] = [pe]
            changes.append('partial_exits: dict → [dict]')

    if 'set_side_sell' in safe_fixes:
        result['side'] = 'SELL'
        changes.append('side: "" → "SELL"')

    return bool(changes), changes, result


def autofix_trades_file(path='trades.json', dry_run=False):
    """
    trades.json 전체 분석 및 자동 정정.

    dry_run=True  : 파일 수정 없이 리포트만 출력 및 저장.
    dry_run=False : 백업 생성 후 안전 보정 적용, 리포트 JSON 저장.
    """
    if not os.path.exists(path):
        print(f"[AUTOFIX] {path} 파일 없음")
        return

    with open(path, 'r', encoding='utf-8') as f:
        try:
            trades = json.load(f)
        except json.JSONDecodeError as e:
            print(f"[AUTOFIX] JSON 파싱 실패: {e}")
            return

    if not isinstance(trades, list):
        print(f"[AUTOFIX] trades.json이 list 형식이 아님 - 중단")
        return

    if not dry_run:
        backup_path = backup_trades_file(path)
        if backup_path is None:
            print("[AUTOFIX] 백업 실패 - 수정 중단")
            return

    total          = len(trades)
    modified_count = 0
    skipped_count  = 0
    unsafe_count   = 0
    issue_counts   = {}
    modified_records = []
    skipped_records  = []
    fixed_trades     = []

    for i, record in enumerate(trades):
        if not isinstance(record, dict):
            skipped_count += 1
            skipped_records.append({'index': i, 'reason': 'non_dict_record'})
            fixed_trades.append(record)
            continue

        try:
            analysis = analyze_trade_record(record)
        except Exception as e:
            skipped_count += 1
            skipped_records.append({
                'index': i,
                'trade_id': record.get('trade_id', ''),
                'reason': f'analysis_error: {e}',
            })
            fixed_trades.append(record)
            continue

        for issue in analysis['issues']:
            issue_counts[issue] = issue_counts.get(issue, 0) + 1

        if analysis['unsafe_or_skipped']:
            unsafe_count += 1

        if not analysis['safe_fixes']:
            fixed_trades.append(record)
            continue

        try:
            modified, changes, patched = autofix_trade_record(record)
        except Exception as e:
            skipped_count += 1
            skipped_records.append({
                'index': i,
                'trade_id': record.get('trade_id', ''),
                'reason': f'fix_error: {e}',
            })
            fixed_trades.append(record)
            continue

        if modified:
            modified_count += 1
            modified_records.append({
                'index': i,
                'trade_id': record.get('trade_id', ''),
                'changes': changes,
                'unsafe_or_skipped': analysis['unsafe_or_skipped'],
            })
            fixed_trades.append(patched)
        else:
            fixed_trades.append(record)

    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    report = {
        'timestamp': ts,
        'dry_run': dry_run,
        'source': path,
        'total_records': total,
        'modified_count': modified_count,
        'skipped_count': skipped_count,
        'unsafe_count': unsafe_count,
        'issue_counts': issue_counts,
        'modified_records': modified_records,
        'skipped_records': skipped_records,
    }

    base        = os.path.splitext(path)[0]
    report_path = f"{base}_autofix_report_{ts}.json"

    # 리포트는 dry_run 여부와 관계없이 항상 저장
    with open(report_path, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    if dry_run:
        print(f"\n[AUTOFIX DRY-RUN] total={total} | would_modify={modified_count} | skipped={skipped_count} | unsafe_reports={unsafe_count}")
        print(f"[AUTOFIX DRY-RUN] issue_counts={issue_counts}")
        for r in modified_records:
            print(f"  [would-fix] #{r['index']} trade_id={r['trade_id']} | {r['changes']}")
        for r in skipped_records:
            print(f"  [skip] #{r['index']} reason={r['reason']}")
        print(f"[AUTOFIX DRY-RUN] 리포트 저장: {report_path}")
    else:
        tmp_path = f"{path}.tmp"
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(fixed_trades, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
        print(f"\n[AUTOFIX] 완료: total={total} | modified={modified_count} | skipped={skipped_count} | unsafe_reports={unsafe_count}")
        print(f"[AUTOFIX] issue_counts={issue_counts}")
        print(f"[AUTOFIX] 리포트 저장: {report_path}")
        for r in modified_records:
            print(f"  [fixed] #{r['index']} trade_id={r['trade_id']} | {r['changes']}")
