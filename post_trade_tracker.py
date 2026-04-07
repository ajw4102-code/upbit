# post_trade_tracker.py
import json
import os
import threading
import time
from datetime import datetime

class PostTradeTracker:
    def __init__(self, path='post_exit_prices.json'):
        self.path = path
        self.lock = threading.RLock()
        if not os.path.exists(self.path):
            with open(self.path, 'w') as f:
                json.dump([], f)

    def _safe_float(self, v, default=0.0):
        try:
            return float(v)
        except Exception:
            return default

    def _parse_time(self, value):
        if not value:
            return 0.0
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value)
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(text, fmt).timestamp()
            except Exception:
                continue
        return 0.0

    def _normalize_record(self, record):
        if not isinstance(record, dict):
            return None
        r = dict(record)
        r.setdefault('trade_id', '')
        r.setdefault('market', None)
        r.setdefault('exit_price', None)
        r.setdefault('exit_time', '')
        if not isinstance(r.get('samples'), dict):
            r['samples'] = {}
        r.setdefault('post_exit_5m_price', None)
        r.setdefault('post_exit_15m_price', None)
        r.setdefault('post_exit_1h_price', None)
        if 'pending' not in r:
            r['pending'] = str(r.get('status', 'pending')).lower() != 'completed'
        if 'status' not in r:
            r['status'] = 'pending' if bool(r.get('pending', True)) else 'completed'
        return r

    def _load_records_unlocked(self):
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, 'r') as f:
                data = json.load(f)
                if not isinstance(data, list):
                    return []
                return [r for r in (self._normalize_record(x) for x in data) if r is not None]
        except Exception:
            return []

    def _write_records_unlocked(self, records):
        safe_records = records if isinstance(records, list) else []
        with open(self.path, 'w') as f:
            json.dump(safe_records, f, ensure_ascii=False, indent=2)

    def register(self, trade_id, exit_price, exit_time, market=None):
        with self.lock:
            records = self._load_records_unlocked()
            # 동일 trade_id 재등록 시 중복 append 방지 (backward compatibility)
            for r in records:
                if r.get('trade_id') == trade_id:
                    if market and not r.get('market'):
                        r['market'] = market
                    if exit_time and self._parse_time(r.get('exit_time')) <= 0:
                        r['exit_time'] = exit_time
                    if exit_price is not None and self._safe_float(r.get('exit_price'), 0.0) <= 0:
                        r['exit_price'] = exit_price
                    r.setdefault('samples', {})
                    r.setdefault('pending', True)
                    r.setdefault('status', 'pending')
                    self._write_records_unlocked(records)
                    return

            records.append({
                'trade_id': trade_id,
                'market': market,
                'exit_price': exit_price,
                'exit_time': exit_time,
                'samples': {},
                'post_exit_5m_price': None,
                'post_exit_15m_price': None,
                'post_exit_1h_price': None,
                'pending': True,
                'status': 'pending'
            })
            self._write_records_unlocked(records)

    def sample_price(self, trade_id, label, price):
        with self.lock:
            records = self._load_records_unlocked()
            for r in records:
                if r.get('trade_id') == trade_id and bool(r.get('pending', True)):
                    samples = r.get('samples')
                    if not isinstance(samples, dict):
                        samples = {}
                        r['samples'] = samples
                    samples[label] = price
                    if len(samples) >= 3:
                        r['pending'] = False
                        r['status'] = 'completed'
            self._write_records_unlocked(records)

    def get_pending_samples(self):
        with self.lock:
            records = self._load_records_unlocked()
            return [r for r in records if bool(r.get('pending', True))]

    def update_due_samples(self, tickers_by_market, now_ts=None):
        """pending 레코드 중 목표 시각이 지난 5m/15m/1h만 1회 기록한다."""
        with self.lock:
            records = self._load_records_unlocked()
            if not isinstance(records, list) or not records:
                return {}

            if not isinstance(tickers_by_market, dict) or not tickers_by_market:
                return {}

            now_ts = float(now_ts or time.time())
            changed = False
            updates = {}
            targets = [
                ('post_exit_5m_price', '5m', 5 * 60),
                ('post_exit_15m_price', '15m', 15 * 60),
                ('post_exit_1h_price', '1h', 60 * 60),
            ]

            for r in records:
                if not isinstance(r, dict):
                    continue
                if not bool(r.get('pending', True)):
                    continue

                market = r.get('market')
                if not market:
                    # 무효 레코드는 pending 무한 대기 방지
                    if r.get('status') != 'invalid' or bool(r.get('pending', True)):
                        r['status'] = 'invalid'
                        r['pending'] = False
                        changed = True
                    continue

                ticker = tickers_by_market.get(market) or {}
                price = self._safe_float(ticker.get('price'), 0.0)
                if price <= 0:
                    continue

                exit_ts = self._parse_time(r.get('exit_time'))
                if exit_ts <= 0:
                    if r.get('status') != 'invalid' or bool(r.get('pending', True)):
                        r['status'] = 'invalid'
                        r['pending'] = False
                        changed = True
                    continue

                samples = r.get('samples')
                if not isinstance(samples, dict):
                    samples = {}
                    r['samples'] = samples

                trade_id = r.get('trade_id')
                for field, label, wait_sec in targets:
                    current = r.get(field)
                    if current is not None and self._safe_float(current, 0.0) > 0:
                        continue
                    if now_ts < (exit_ts + wait_sec):
                        continue
                    r[field] = price
                    if label not in samples:
                        samples[label] = price
                    if trade_id:
                        updates.setdefault(trade_id, {})[field] = price
                    changed = True

                done = all(self._safe_float(r.get(f), 0.0) > 0 for f, _, _ in targets)
                if done:
                    if r.get('pending', True):
                        r['pending'] = False
                        changed = True
                    if r.get('status') != 'completed':
                        r['status'] = 'completed'
                        changed = True

            if changed:
                self._write_records_unlocked(records)
            return updates

    def all_records(self):
        with self.lock:
            return self._load_records_unlocked()
