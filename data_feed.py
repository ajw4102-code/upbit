# data_feed.py
import requests
import time
import random

# data_feed.py
from typing import Optional

# requests.Session 싱글톤
class _SessionSingleton:
    _instance = None

    @classmethod
    def get(cls):
        if cls._instance is None:
            cls._instance = requests.Session()
        return cls._instance

def _get_with_retry(url, params=None, max_retries=3, base_wait=1.0):
    """GET 요청을 재시도(backoff)하며, 실패 시 None 반환"""
    session = _SessionSingleton.get()
    for i in range(max_retries):
        wait = base_wait * (2 ** i) + random.uniform(0, 0.3)
        try:
            resp = session.get(url, params=params, timeout=5)
            if resp.status_code == 200:
                try:
                    return resp.json()
                except ValueError:
                    return None

            if resp.status_code == 429:
                time.sleep(wait)
                continue

            if 500 <= resp.status_code < 600:
                time.sleep(wait)
                continue

            # 4xx(429 제외)는 재시도하지 않고 종료
            return None
        except (requests.Timeout, requests.ConnectionError):
            time.sleep(wait)
            continue
        except requests.RequestException:
            time.sleep(wait)
            continue
    return None

def get_ticker(market: str) -> Optional[dict]:
    """단일 마켓 현재가 정보 반환 (price, signed_change_rate, signed_change_price, change)"""
    url = "https://api.upbit.com/v1/ticker"
    data = _get_with_retry(url, params={"markets": market})
    if not data or not isinstance(data, list) or not data:
        return None
    d = data[0]
    return {
        "price": d.get("trade_price"),
        "signed_change_rate": d.get("signed_change_rate"),
        "signed_change_price": d.get("signed_change_price"),
        "change": d.get("change"),
    }

def get_tickers_batch(markets: list[str]) -> dict[str, dict]:
    """여러 마켓 현재가를 한 번에 조회, {market: {...}} 형태로 반환"""
    url = "https://api.upbit.com/v1/ticker"
    market_str = ",".join(markets)
    data = _get_with_retry(url, params={"markets": market_str})
    result = {}
    if not data or not isinstance(data, list):
        return result
    for d in data:
        market = d.get("market")
        result[market] = {
            "price": d.get("trade_price"),
            "signed_change_rate": d.get("signed_change_rate"),
            "signed_change_price": d.get("signed_change_price"),
            "change": d.get("change"),
        }
    return result

def get_minute_candles(market: str, unit: int = 1, count: int = 21) -> list:
    """
    분봉 데이터 조회 (최신→과거 순)
    candles[0]은 '진행 중' 봉일 수 있음. 확정 마감 봉은 candles[1]부터 사용해야 함.
    """
    url = f"https://api.upbit.com/v1/candles/minutes/{unit}"
    data = _get_with_retry(url, params={"market": market, "count": count})
    return data if isinstance(data, list) else []

def get_last_closed_candle(candles: list[dict]) -> Optional[dict]:
    """
    candles[0]은 진행 중 봉일 수 있으므로, 확정 마감 봉은 candles[1]을 반환.
    """
    if len(candles) > 1:
        return candles[1]
    return None

def get_last_n_closed_candles(candles: list[dict], n: int) -> list[dict]:
    """
    최근 n개 확정 마감 봉 반환 (candles[1:n+1])
    """
    return candles[1:n+1] if len(candles) > n else []
