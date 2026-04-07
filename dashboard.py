# dashboard.py
from flask import Flask, jsonify, render_template_string
import threading

DASHBOARD_HTML = """
<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <title>업비트 ETH 자동매매 대시보드</title>
    <style>
        *, *::before, *::after { box-sizing: border-box; }
        body { font-family: 'Segoe UI', Arial, sans-serif; background: #eef2f7; margin: 0; padding: 16px; }
        h2 { margin: 0 0 10px; font-size: 1.1em; color: #444; }
        .page-title { font-size: 1.4em; font-weight: bold; color: #1a237e; margin-bottom: 16px; }

        /* 상단 상태 바 */
        .status-bar {
            display: flex; gap: 24px; flex-wrap: wrap;
            background: #fff; border-radius: 8px;
            padding: 12px 20px; margin-bottom: 16px;
            box-shadow: 0 1px 4px #0001; font-size: 0.95em; color: #555;
        }
        .status-bar span b { color: #222; }
        .running  { color: #2e7d32; font-weight: bold; }
        .stopped  { color: #c62828; font-weight: bold; }

        /* 카드 그리드 */
        .card-grid { display: grid; gap: 12px; margin-bottom: 16px; }
        .grid-4 { grid-template-columns: repeat(4, 1fr); }
        .grid-5 { grid-template-columns: repeat(5, 1fr); }
        .card {
            background: #fff; border-radius: 8px;
            padding: 14px 16px; box-shadow: 0 1px 4px #0001;
        }
        .card-label { font-size: 0.85em; color: #777; margin-bottom: 4px; }
        .card-value { font-size: 1.25em; font-weight: bold; color: #1a237e; }
        .card-sub   { font-size: 0.8em; color: #888; margin-top: 2px; }
        .ok   { color: #2e7d32; }
        .fail { color: #c62828; }
        .wait { color: #888; }
        .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.78em; font-weight: 700; }
        .badge-pass { background: #e7f6ec; color: #2e7d32; }
        .badge-fail { background: #f2f3f5; color: #7a7a7a; }
        .badge-wait { background: #eceff4; color: #607d8b; }
        .pnl-pos { color: #2e7d32; }
        .pnl-neg { color: #c62828; }
        .pnl-neu { color: #555; }
        .check-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; margin-bottom: 16px; }
        .check-item { background: #fff; border-radius: 8px; padding: 10px 12px; box-shadow: 0 1px 4px #0001; }
        .check-title { font-size: 0.9em; color: #333; margin-bottom: 4px; }
        .check-sub { font-size: 0.82em; color: #666; }

        /* 테이블 공통 */
        .table-wrap { overflow-x: auto; background: #fff; border-radius: 8px; box-shadow: 0 1px 4px #0001; margin-bottom: 16px; }
        table { border-collapse: collapse; width: 100%; min-width: 700px; }
        th { background: #f3f6fa; padding: 9px 10px; font-size: 0.88em; color: #555; font-weight: 600; border-bottom: 2px solid #dde3ee; text-align: center; }
        td { padding: 8px 10px; border-bottom: 1px solid #eee; font-size: 0.9em; text-align: center; color: #333; }
        tr:last-child td { border-bottom: none; }
        tr:hover td { background: #f7f9fc; }

        @media (max-width: 900px) {
            .grid-4, .grid-5 { grid-template-columns: repeat(2, 1fr); }
        }
        @media (max-width: 500px) {
            .grid-4, .grid-5 { grid-template-columns: 1fr; }
        }
    </style>
</head>
<body>
<div class="page-title">업비트 ETH 자동매매 · 운영 모니터</div>

<!-- 1. 상단 상태 바 -->
<div class="status-bar" id="status-bar">
    <span><b>봇 상태:</b> <span id="s-bot">-</span></span>
    <span><b>현재 시각:</b> <span id="s-now">-</span></span>
    <span><b>마지막 업데이트:</b> <span id="s-last">-</span></span>
</div>

<!-- 2. 시장 개요 카드 4개 -->
<h2>시장 개요</h2>
<div class="card-grid grid-4" id="overview-cards"></div>

<h2>ETH 진입 체크리스트</h2>
<div class="check-grid" id="entry-checklist"></div>

<h2>ETH 청산 체크리스트</h2>
<div class="check-grid" id="exit-checklist"></div>

<h2>마지막 매도 상태</h2>
<div class="card-grid grid-4" id="last-exit-cards"></div>

<!-- 3. 오늘 요약 카드 5개 -->
<h2>오늘 요약</h2>
<div class="card-grid grid-5" id="summary-cards"></div>

<!-- 4. 마켓 상태 테이블 -->
<h2>마켓 상태</h2>
<div class="table-wrap">
    <table>
        <thead>
            <tr>
                <th>마켓</th><th>현재가</th><th>등락률</th><th>상태</th>
                <th>진입가</th><th>손익률</th><th>부분익절</th>
                <th>남은수량</th><th>손절가</th><th>목표가</th><th>리스크상태</th>
            </tr>
        </thead>
        <tbody id="market-table"></tbody>
    </table>
</div>

<!-- 5. 최근 거래 테이블 -->
<h2>최근 거래</h2>
<div class="table-wrap">
    <table>
        <thead>
            <tr>
                <th>시간</th><th>마켓</th><th>side</th>
                <th>가격</th><th>손익%</th><th>손익(원)</th><th>청산사유</th>
            </tr>
        </thead>
        <tbody id="trade-table"></tbody>
    </table>
</div>

<script>
function fmt(n, dec=0) {
    if (n == null || isNaN(n)) return '-';
    return Number(n).toLocaleString('ko-KR', {minimumFractionDigits: dec, maximumFractionDigits: dec});
}
function pnlClass(v) {
    if (v == null) return 'pnl-neu';
    return v > 0 ? 'pnl-pos' : v < 0 ? 'pnl-neg' : 'pnl-neu';
}
function changeStr(pct) {
    if (pct == null) return '-';
    let sign = pct >= 0 ? '+' : '';
    return `<span class="${pct >= 0 ? 'pnl-pos' : 'pnl-neg'}">${sign}${Number(pct).toFixed(2)}%</span>`;
}

function calcPnlPct(price, entryPrice) {
    const p = Number(price);
    const e = Number(entryPrice);
    if (!p || !e) return null;
    return ((p - e) / e) * 100;
}

function findMarketState(markets, market) {
    if (!Array.isArray(markets)) return null;
    return markets.find(m => m && m.market === market) || null;
}

function renderStatus(data) {
    let botLabel = data.bot_status || '-';
    let cls = botLabel === '운영 중' ? 'running' : 'stopped';
    document.getElementById('s-bot').innerHTML = `<span class="${cls}">${botLabel}</span>`;
    document.getElementById('s-now').textContent = data.current_time || '-';
    document.getElementById('s-last').textContent = data.last_update_time || '-';
}

function renderOverview(data) {
    const ov = (data && data.overview) ? data.overview : {};
    const markets = (data && Array.isArray(data.markets)) ? data.markets : [];
    const btcState = findMarketState(markets, 'KRW-BTC') || {};
    const ethState = findMarketState(markets, 'KRW-ETH') || {};
    const btcPrice = btcState.price != null ? btcState.price : ov.btc_price;
    const ethPrice = ethState.price != null ? ethState.price : ov.eth_price;
    const btcChange = btcState.day_change_pct != null ? btcState.day_change_pct : ov.btc_day_change_pct;
    const ethChange = ethState.day_change_pct != null ? ethState.day_change_pct : ov.eth_day_change_pct;
    if (!ov) return;
    let btcFilter = ov.btc_filter_ok == null ? ['wait','대기 중'] :
                    ov.btc_filter_ok ? ['ok','통과'] : ['fail','차단'];
    let ethSig = ov.eth_entry_signal == null ? ['wait','대기 중'] :
                 ov.eth_entry_signal === 'BUY' ? ['ok','BUY'] : ['fail','SKIP'];
    let cards = [
        {label:'BTC 현재가', value: btcPrice != null ? fmt(btcPrice)+'원' : '-',
            sub: changeStr(btcChange)},
        {label:'ETH 현재가', value: ethPrice != null ? fmt(ethPrice)+'원' : '-',
            sub: changeStr(ethChange)},
        {label:'BTC 필터', value:`<span class="${btcFilter[0]}">${btcFilter[1]}</span>`,
            sub: ov.btc_filter_reason || ''},
        {label:'ETH 진입 상태',
            value:`<span class="${ethSig[0]}">${ethSig[1]}</span>`,
            sub: `${ov.eth_entry_reason || ''}${ov.eth_entry_mode ? ' · '+ov.eth_entry_mode : ''} · ${ov.eth_entry_matched_conditions || 0}/${ov.eth_entry_total_conditions || 0}`},
        {label:'ETH 청산 상태',
            value:`<span class="${ov.eth_exit_reason ? 'fail' : 'wait'}">${ov.eth_exit_reason || '대기 중'}</span>`,
            sub: `${ov.eth_exit_matched_conditions || 0}/${ov.eth_exit_total_conditions || 0}`},
    ];
    document.getElementById('overview-cards').innerHTML = cards.map(c =>
        `<div class="card">
            <div class="card-label">${c.label}</div>
            <div class="card-value">${c.value}</div>
            <div class="card-sub">${c.sub}</div>
        </div>`).join('');
}

function renderExitChecklist(ov) {
    const container = document.getElementById('exit-checklist');
    const checklist = (ov && ov.eth_exit_checklist && typeof ov.eth_exit_checklist === 'object') ? ov.eth_exit_checklist : {};
    const defaultChecklist = {
        hard_stop: { label: 'ETH하드손절', pass: false, value: null, threshold: null },
        btc_exit: { label: 'BTC시장이탈', pass: false, value: null, threshold: null },
        time_stop: { label: '시간손절', pass: false, value: null, threshold: null },
        partial_take_profit: { label: '분할익절', pass: false, value: null, threshold: null },
        breakeven_stop: { label: '본전보호', pass: false, value: null, threshold: null },
        trailing_stop: { label: '트레일링', pass: false, value: null, threshold: null },
        stop_loss: { label: '일반손절', pass: false, value: null, threshold: null },
    };
    const order = ['hard_stop', 'btc_exit', 'time_stop', 'partial_take_profit', 'breakeven_stop', 'trailing_stop', 'stop_loss'];
    container.innerHTML = order.map((k) => {
        const base = defaultChecklist[k] || { label: k, pass: false, value: null, threshold: null };
        const raw = checklist[k];
        const item = (raw && typeof raw === 'object') ? { ...base, ...raw } : base;
        const isPass = item.pass === true;
        const exitReason = (ov && ov.eth_exit_reason) ? ov.eth_exit_reason : '';
        const isWait = !isPass && (item.value == null) && (item.threshold == null) && !exitReason;
        const badgeClass = isPass ? 'badge-pass' : (isWait ? 'badge-wait' : 'badge-fail');
        const badgeText = isPass ? 'PASS' : (isWait ? 'WAIT' : 'FAIL');
        const badge = `<span class="badge ${badgeClass}">${badgeText}</span>`;
        const val = item.value == null ? '-' : item.value;
        const thr = item.threshold == null ? '-' : item.threshold;
        return `<div class="check-item">
            <div class="check-title">[${item.label || k}] ${badge}</div>
            <div class="check-sub">값=${val} / 기준=${thr}</div>
        </div>`;
    }).join('');
}

function renderEntryChecklist(ov) {
    const container = document.getElementById('entry-checklist');
    const checklist = (ov && ov.eth_entry_checklist) ? ov.eth_entry_checklist : {};
    const order = ['upper_wick', 'change', 'rise', 'speed', 'spike', 'volume'];
    if (!Object.keys(checklist).length) {
        container.innerHTML = '<div class="check-item" style="grid-column:1/-1;color:#888">체크리스트 데이터 없음</div>';
        return;
    }
    container.innerHTML = order.map((k) => {
        const item = checklist[k] || {};
        const passed = !!item.pass;
        const badge = `<span class="badge ${passed ? 'badge-pass' : 'badge-fail'}">${passed ? 'PASS' : 'FAIL'}</span>`;
        const val = item.value == null ? '-' : item.value;
        const thr = item.threshold == null ? '-' : item.threshold;
        return `<div class="check-item">
            <div class="check-title">[${item.label || k}] ${badge}</div>
            <div class="check-sub">값=${val} / 기준=${thr}</div>
        </div>`;
    }).join('');
}

function renderLastExit(ov) {
    const container = document.getElementById('last-exit-cards');
    if (!ov) {
        container.innerHTML = '';
        return;
    }
    const reason = ov.eth_exit_reason || ov.last_exit_reason || '-';
    const detail = ov.eth_exit_detail || ov.last_exit_detail || {};
    const detailText = Object.keys(detail).length
        ? Object.entries(detail).map(([k, v]) => `${k}=${v}`).join(' / ')
        : '상세 없음';
    container.innerHTML = `
        <div class="card">
            <div class="card-label">마지막 매도 이유</div>
            <div class="card-value">${reason}</div>
            <div class="card-sub">${detailText}</div>
        </div>
    `;
}

function renderSummary(s) {
    const d = s || {};
    const pnl = d.today_pnl_krw ?? d.daily_pnl ?? 0;
    const unrealizedPnl = d.unrealized_pnl_krw ?? 0;
    const fee = d.today_fee_krw ?? d.fee_krw ?? 0;
    const tradeCount = d.today_trade_count ?? d.trade_count ?? 0;
    const winRate = d.today_win_rate ?? d.win_rate ?? 0;
    const openPositionValue = d.open_position_value_krw ?? d.holding_value_krw ?? 0;
    const totalEquity = d.total_equity_krw ?? d.estimated_asset_krw ?? 0;
    const cards = [
        {label:'오늘 손익', value:`<span class="${pnlClass(pnl)}">${fmt(pnl)}원</span>`},
        {label:'오늘 손익률', value:`<span class="${pnlClass(d.today_pnl_pct)}">${fmt(d.today_pnl_pct ?? 0, 2)}%</span>`},
        {label:'오늘 수수료', value: fmt(fee)+'원'},
        {label:'오늘 거래 수', value: tradeCount+'회'},
        {label:'오늘 승률', value: fmt(winRate, 1)+'%'},
        {label:'사용 가능 현금', value: `${fmt(d.available_cash_krw ?? 0)}원`},
        {label:'보유 평가금액', value: `${fmt(openPositionValue)}원`},
        {label:'미실현 손익', value:`<span class="${pnlClass(unrealizedPnl)}">${fmt(unrealizedPnl)}원</span>`},
        {label:'총 평가금액', value: `<span style="font-weight:bold;color:#1a237e">${fmt(totalEquity)}원</span>`},
    ];
    document.getElementById('summary-cards').innerHTML = cards.map(c =>
        `<div class="card">
            <div class="card-label">${c.label}</div>
            <div class="card-value">${c.value}</div>
        </div>`).join('');
}

function renderMarkets(markets) {
    if (!markets || !markets.length) {
        document.getElementById('market-table').innerHTML = '<tr><td colspan="11" style="color:#aaa">마켓 데이터 없음</td></tr>';
        return;
    }
    document.getElementById('market-table').innerHTML = markets.map(m => {
        let statusCls = m.status === '보유중' ? 'pnl-pos' : m.status === '신호감지' ? 'pnl-neg' : 'pnl-neu';
        const livePnlPct =
            m.status === '보유중' && m.entry_price
                ? calcPnlPct(m.price, m.entry_price)
                : m.pnl_pct;
        const pnlText =
            livePnlPct === null || livePnlPct === undefined
                ? '-'
                : `${livePnlPct >= 0 ? '+' : ''}${livePnlPct.toFixed(2)}%`;
        const pnlCls =
            livePnlPct === null || livePnlPct === undefined
                ? 'pnl-neu'
                : (livePnlPct >= 0 ? 'pnl-pos' : 'pnl-neg');
        return `<tr>
            <td>${m.market || '-'}</td>
            <td>${m.price != null ? fmt(m.price)+'원' : '-'}</td>
            <td>${changeStr(m.day_change_pct)}</td>
            <td><span class="${statusCls}">${m.status || '대기중'}</span></td>
            <td>${m.entry_price != null ? fmt(m.entry_price)+'원' : '-'}</td>
            <td><span class="${pnlCls}">${pnlText}</span></td>
            <td>${m.partial_taken ? '✔' : '-'}</td>
            <td>${m.remaining_qty != null ? Number(m.remaining_qty).toFixed(5) : '-'}</td>
            <td>${m.stop_loss_price != null ? fmt(m.stop_loss_price)+'원' : '-'}</td>
            <td>${m.take_profit_price != null ? fmt(m.take_profit_price)+'원' : '-'}</td>
            <td>${m.risk_status || '-'}</td>
        </tr>`;
    }).join('');
}

function renderTrades(trades) {
    if (!trades || !trades.length) {
        document.getElementById('trade-table').innerHTML = '<tr><td colspan="7" style="color:#aaa">거래 없음</td></tr>';
        return;
    }
    document.getElementById('trade-table').innerHTML = trades.map(t => {
        const inferredSide = t.side || ((t.closed === true || t.actual_exit_price || t.exit_price || t.exit_reason) ? 'SELL' : ((t.entry_time || t.entry_price || t.actual_entry_price) ? 'BUY' : '-'));
        const entryPrice = t.actual_entry_price ?? t.entry_price ?? 0;
        const exitPrice = t.actual_exit_price ?? t.exit_price ?? 0;
        const feeKrw = t.fee_krw ?? ((t.buy_fee_krw ?? 0) + (t.sell_fee_krw ?? 0)) ?? 0;
        let price = exitPrice || entryPrice || t.applied_exit_price || t.applied_entry_price || 0;
        let time_str = t.exit_time || t.entry_time || t.time || '-';
        const pnlPct = t.pnl_pct ?? 0;
        const pnlKrw = t.pnl_krw ?? 0;
        return `<tr>
            <td>${time_str}</td>
            <td>${t.market || '-'}</td>
            <td>${inferredSide}</td>
            <td>${price != null ? fmt(price)+'원' : '-'}</td>
            <td><span class="${pnlClass(pnlPct)}">${fmt(pnlPct,2)}%</span></td>
            <td><span class="${pnlClass(pnlKrw)}">${fmt(pnlKrw)}원</span></td>
            <td>${t.exit_reason || '-'}</td>
        </tr>`;
    }).join('');
}

function fetchData() {
    fetch('/api/data')
        .then(r => r.json())
        .then(data => {
            renderStatus(data || {});
            renderOverview(data || {});
            renderEntryChecklist(data.overview || {});
            renderExitChecklist(data.overview || {});
            renderLastExit(data.overview || {});
            renderSummary(data.summary || {});
            renderMarkets(data.markets || []);
            renderTrades(data.recent_trades || []);
        })
        .catch(err => console.error('fetch error', err));
}

setInterval(fetchData, 2000);
window.onload = fetchData;
</script>
</body>
</html>
"""

def create_dashboard_app(state, buy_amount_krw: float):
    app = Flask(__name__)

    @app.route('/')
    def index():
        return render_template_string(DASHBOARD_HTML)

    @app.route('/api/data')
    def api_data():
        data = state.get_dashboard_data(buy_amount_krw)
        return jsonify(data)

    return app

def run_dashboard_server(state, buy_amount_krw: float, host="0.0.0.0", port=5000):
    app = create_dashboard_app(state, buy_amount_krw)
    threading.Thread(target=lambda: app.run(host=host, port=port, debug=False, use_reloader=False), daemon=True).start()
