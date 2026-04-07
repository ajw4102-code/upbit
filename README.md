# 업비트 ETH 자동매매 테스트 봇

## 프로젝트 개요
- 업비트 ETH 단일 코인 자동매매 테스트용 봇
- 다양한 진입/청산 조건에서의 거래 데이터를 수집하고, 매도 전략을 검증하는 것이 목적
- 실전 수익 극대화가 아니라 데이터 확보와 전략 분석에 초점

## 이번 버전의 목적
- ETH만을 대상으로 거래(진입/보유/청산)
- 거래 수를 최대한 확보하여 다양한 매도 상황 데이터 축적
- 매도 전략(익절, 손절, 트레일링, 시간청산 등) 검증용 데이터 수집

## .env 사용 방법
- 환경변수 파일로 .env 또는 ENV_FILE 환경변수로 지정한 파일을 사용
- 예시:
  ```
  UPBIT_ACCESS_KEY=your_upbit_access_key
  UPBIT_SECRET_KEY=your_upbit_secret_key
  TELEGRAM_BOT_TOKEN=your_telegram_bot_token
  TELEGRAM_CHAT_ID=your_telegram_chat_id
  AGGRESSIVE_MODE=1
  DRY_RUN=1
  ```
- 실전 매매 시 DRY_RUN=0, 테스트 시 DRY_RUN=1 권장

## 테스트/실전 모드 설명
- DRY_RUN=1: PaperBroker(가상 체결)로 동작, 실매매 없음
- DRY_RUN=0: UpbitBroker(실제 주문)로 동작, 실전 매매
- 실전 실행 전 반드시 DRY_RUN=1로 충분히 검증 필요
- 테스트 모드 기본 총 자본은 1,000,000원(INITIAL_CAPITAL_KRW) 기준
- 대시보드 총 평가금액 = 사용 가능 현금 + 보유 평가금액

## 실행 방법
1. 의존성 설치
   ```
   pip install -r requirements.txt
   ```
2. .env 파일 작성 및 환경변수 설정
3. 실행
   ```
   python main.py
   ```
4. 대시보드 접속: [http://localhost:5000](http://localhost:5000)

## dashboard 접속 방법
- 웹브라우저에서 [http://localhost:5000](http://localhost:5000) 접속
- 실시간 거래 현황, 통계, 진입/청산 내역, 수익률 등 확인 가능
- 신호 감지 시 즉시매수/무시 버튼 제공

## 파일 구조 설명
- config.py: 환경설정 및 전략 파라미터
- utils.py: 공통 유틸 함수
- data_feed.py: 업비트 데이터 수집
- strategy.py: 진입/청산 전략 로직
- paper_broker.py: 페이퍼트레이딩(가상 체결)
- upbit_broker.py: 실전 매매 브로커
- notifier.py: 텔레그램 등 알림
- state.py: 상태/통계/쿨다운 관리
- trade_logger.py: 거래 기록 및 업데이트
- post_trade_tracker.py: 청산 후 가격 추적
- dashboard.py: Flask 기반 대시보드 서버
- main.py: 전체 실행 진입점
- requirements.txt: 의존성 목록
- README.md: 설명서

## 전략 설명
- BTC는 시장 필터(급락/과열 등 진입/청산 제한)
- ETH는 실제 진입/보유/청산 대상
- strict entry: 보수적 진입(조건 5개 모두 만족)
- relaxed entry: 완화 진입(조건 3개 이상 만족, 거래 수 확보용)
- 각 진입/청산 시점에 entry_mode(STRICT/RELAXED), entry_signal_snapshot, exit_reason 등 상세 기록
- 매도 사유(익절, 손절, 트레일링, 시간청산, BTC 급락 등)별로 통계 집계
- BTC 청산 신호가 활성화(`EXIT`)된 상태에서는 ETH 신규 진입을 차단
- BUY가 체결된 동일 루프에서는 청산 판정을 1회 스킵하고, 다음 루프부터 정상 청산 판정
- 청산 후 ETH 청산 상태(reason/detail)는 초기화되지만, 청산 체크리스트 7개 항목은 기본 템플릿으로 계속 표시

---

## Auto-Fix 모드 (Phase 2)

`trades.json`의 비정상 레코드를 **백업 후 안전한 범위에서만 자동 정정**하는 도구입니다.
주문 로직, 전략, 브로커, 대시보드 코드는 일절 변경하지 않습니다.

### 실행 예시

```bash
# 1. dry-run 먼저 실행 (파일 수정 없음, 리포트만 생성) ← 반드시 먼저 확인
python main.py --autofix-trades --dry-run

# 2. 실제 적용 (백업 생성 후 수정)
python main.py --autofix-trades
```

> **항상 `--dry-run` 먼저 실행해서 어떤 레코드가 수정될지 확인하세요.**

### 자동 정정 대상 (안전하게 확정 가능한 경우만)

| 유형 | 조건 | 보정 내용 |
|------|------|-----------|
| `closed_mismatch` | `closed=False`인데 `remaining_qty≤0` + 종료 가격/시간 존재 | `closed → True` |
| `fee_krw_missing` | `fee_krw=0`인데 `buy_fee_krw + sell_fee_krw > 0` | `fee_krw = buy + sell` |
| `remaining_qty_tiny_float` | `abs(remaining_qty) < 1e-9` (float 오차) | `remaining_qty → 0.0` |
| `remaining_qty_none_closed` | `closed=True`인데 `remaining_qty=None` | `remaining_qty → 0.0` |
| `partial_exits_none` | `partial_exits = None` | `→ []` |
| `partial_exits_dict` | `partial_exits = {...}` (dict) | `→ [{...}]` |
| `side_missing_closed` | `closed=True` + 종료시간/가격/pnl 모두 존재 + side 없음 | `side → "SELL"` |

### 보고만 하고 수정하지 않는 대상

- `entry_price == 0`인데 실제 진입가를 추정해야 하는 경우
- `trade_id`가 없는 구버전 레코드
- `pnl_krw / pnl_pct`를 역산해서 채워야 하는 경우
- `partial_exits` 내부 원소가 dict가 아닌 경우 (구조 파괴 위험)
- `side` 누락인데 BUY/SELL 판단 근거가 부족한 경우

### 생성 파일

- **백업**: `trades.backup.YYYYMMDD_HHMMSS.json` (실제 적용 시만 생성)
- **리포트**: `trades_autofix_report_YYYYMMDD_HHMMSS.json` (dry-run 포함 항상 생성)

> 애매한 레코드는 수정되지 않습니다. 리포트의 `unsafe_or_skipped` 필드에서 확인하세요.
- 청산 후 5분/15분/1시간 후 가격 추적(post-exit tracking)으로 전략 사후 분석 지원

## 주의사항
- 실전 실행 전 반드시 DRY_RUN=1로 충분히 검증하세요.
- 이번 버전은 실전 수익 극대화가 아니라 데이터 수집/전략 검증이 목적입니다.
- 실전 매매는 본인 책임 하에 신중히 진행하세요.
