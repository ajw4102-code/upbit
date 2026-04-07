# utils.py
import datetime

# utils.py
def now_str() -> str:
    """현재 시각을 YYYY-MM-DD HH:MM:SS 문자열로 반환"""
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def pct_change(old_price: float, new_price: float) -> float:
    """old_price 대비 new_price의 퍼센트 변화율(%) 반환. old_price가 0이면 0.0 반환"""
    if old_price == 0:
        return 0.0
    return (new_price - old_price) / old_price * 100

def clamp(value, min_value, max_value):
    """value를 min_value~max_value 범위로 제한"""
    return max(min_value, min(value, max_value))

def safe_int(value, default=0):
    """정수 변환 실패 시 default 반환"""
    try:
        return int(value)
    except (ValueError, TypeError):
        return default

def safe_float(value, default=0.0):
    """실수 변환 실패 시 default 반환"""
    try:
        return float(value)
    except (ValueError, TypeError):
        return default
