"""Market Signal Radar — 多空訊號儀表板(Streamlit)。"""

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
from plotly.subplots import make_subplots

import auto_trader
import backtest
import config
import data_fetcher
import formatting
import indicators
import levels
import signals

CHART_BARS = 100  # K 線圖顯示的最近根數,避免太密集

# 配色與 .streamlit/config.toml 的佈景一致,確保圖表與頁面不會互相打架
COLOR_UP = "#16a34a"
COLOR_DOWN = "#dc2626"
COLOR_EMA_FAST = "#2563eb"
COLOR_EMA_SLOW = "#f59e0b"
COLOR_BAND = "#94a3b8"
COLOR_GRID = "#e2e8f0"

# Squeeze Momentum 的四色柱:深色為動能增強、淺色為動能減弱
COLOR_SQZ_UP_STRONG = "#16a34a"
COLOR_SQZ_UP_WEAK = "#86efac"
COLOR_SQZ_DOWN_STRONG = "#dc2626"
COLOR_SQZ_DOWN_WEAK = "#fca5a5"
# 零軸上的擠壓狀態點
COLOR_SQZ_ON = "#0f172a"
COLOR_SQZ_OFF = "#94a3b8"
COLOR_SQZ_NONE = "#2563eb"

# 每個訊號標籤對應的圖示與底色(底色用於總覽表格)
SIGNAL_STYLE = {
    "強烈做多": ("🟢🟢", "#dcfce7"),
    "偏多": ("🟢", "#f0fdf4"),
    "中性": ("⚪", "#f8fafc"),
    "偏空": ("🔴", "#fef2f2"),
    "強烈做空": ("🔴🔴", "#fee2e2"),
}


def make_candlestick_chart(
    df: pd.DataFrame, symbol: str, zones: list | None = None
) -> go.Figure:
    """畫出蠟燭圖(疊加 EMA、布林通道、CE 停損與壓力支撐區),
    下方副圖為 Squeeze Momentum 動能柱與擠壓狀態。"""
    chart_df = df.tail(CHART_BARS)

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.04,
        row_heights=[0.72, 0.28],
    )

    # 壓力支撐區畫成整幅橫帶,先畫才會落在 K 棒下層不擋住價格。
    # 只畫上下最近各一個:離現價過遠的區間短期內碰不到,畫出來只是干擾。
    if zones:
        price = float(df["close"].iloc[-2])
        support, resistance = levels.nearest_pair(zones, price)
        for zone in [z for z in (support, resistance) if z is not None]:
            is_support = zone.center <= price
            fig.add_hrect(
                y0=zone.low,
                y1=zone.high,
                fillcolor=COLOR_UP if is_support else COLOR_DOWN,
                opacity=0.10,
                line_width=0,
                layer="below",
                annotation_text=f"{'支撐' if is_support else '壓力'}×{zone.touches}",
                annotation_position="top left",
                annotation_font=dict(
                    size=10, color=COLOR_UP if is_support else COLOR_DOWN
                ),
                row=1, col=1,
            )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=chart_df["bb_upper"],
            name="布林上軌",
            line=dict(width=1, dash="dot", color=COLOR_BAND),
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=chart_df["bb_lower"],
            name="布林下軌",
            line=dict(width=1, dash="dot", color=COLOR_BAND),
            # 與上軌之間填色,讓通道範圍一眼可辨
            fill="tonexty",
            fillcolor="rgba(148, 163, 184, 0.10)",
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Candlestick(
            x=chart_df["timestamp"],
            open=chart_df["open"],
            high=chart_df["high"],
            low=chart_df["low"],
            close=chart_df["close"],
            name=symbol,
            increasing_line_color=COLOR_UP,
            increasing_fillcolor=COLOR_UP,
            decreasing_line_color=COLOR_DOWN,
            decreasing_fillcolor=COLOR_DOWN,
            line=dict(width=1),
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=chart_df["ema_fast"],
            name=f"EMA{config.EMA_FAST}",
            line=dict(width=1.6, color=COLOR_EMA_FAST),
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=chart_df["ema_slow"],
            name=f"EMA{config.EMA_SLOW}",
            line=dict(width=1.6, color=COLOR_EMA_SLOW),
        ),
        row=1, col=1,
    )

    # Chandelier Exit 停損線。多空狀態切換時線會跳到另一側,
    # 因此依狀態拆成兩條繪製,避免跨越時被連成一條斜線。
    ce_long = chart_df["ce_stop"].where(chart_df["ce_direction"] == 1)
    ce_short = chart_df["ce_stop"].where(chart_df["ce_direction"] == -1)
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=ce_long,
            name="CE 停損(多)",
            line=dict(width=2, color=COLOR_UP),
            connectgaps=False,
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=ce_short,
            name="CE 停損(空)",
            line=dict(width=2, color=COLOR_DOWN),
            connectgaps=False,
        ),
        row=1, col=1,
    )

    # 多空翻轉點標示,對應 TradingView 上的 Buy / Sell 標籤
    flips = chart_df[chart_df["ce_direction"].diff() != 0].iloc[1:]
    for _, row in flips.iterrows():
        is_buy = row["ce_direction"] == 1
        fig.add_annotation(
            x=row["timestamp"],
            y=row["low"] if is_buy else row["high"],
            text="Buy" if is_buy else "Sell",
            showarrow=True,
            arrowhead=2,
            arrowsize=0.8,
            ay=24 if is_buy else -24,
            ax=0,
            bgcolor=COLOR_UP if is_buy else COLOR_DOWN,
            font=dict(color="white", size=10),
            bordercolor=COLOR_UP if is_buy else COLOR_DOWN,
            row=1, col=1,
        )

    # ── 副圖:Squeeze Momentum ──
    mom = chart_df["sqz_momentum"]
    prev_mom = mom.shift(1)
    # 四色柱:零軸上下決定方向,與前一根比較決定強弱。
    # 深色為動能增強、淺色為動能減弱 —— 淺色是動能轉折的預警,
    # 價格尚未反轉但推力已在消退。
    bar_colors = np.where(
        mom > 0,
        np.where(mom > prev_mom, COLOR_SQZ_UP_STRONG, COLOR_SQZ_UP_WEAK),
        np.where(mom < prev_mom, COLOR_SQZ_DOWN_STRONG, COLOR_SQZ_DOWN_WEAK),
    )
    fig.add_trace(
        go.Bar(
            x=chart_df["timestamp"],
            y=mom,
            name="Squeeze 動能",
            marker_color=bar_colors,
            showlegend=False,
        ),
        row=2, col=1,
    )

    # 零軸上的擠壓狀態點
    state_color = {
        "擠壓中": COLOR_SQZ_ON,
        "已釋放": COLOR_SQZ_OFF,
        "過渡": COLOR_SQZ_NONE,
    }
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=np.zeros(len(chart_df)),
            mode="markers",
            name="擠壓狀態",
            marker=dict(
                size=4,
                color=[state_color[s] for s in chart_df["sqz_state"]],
                symbol="x",
            ),
            showlegend=False,
            hovertemplate="%{customdata}<extra></extra>",
            customdata=chart_df["sqz_state"],
        ),
        row=2, col=1,
    )

    fig.update_layout(
        height=560,
        margin=dict(l=8, r=8, t=30, b=8),
        bargap=0.15,
        xaxis_rangeslider_visible=False,
        plot_bgcolor="white",
        paper_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#334155", size=12),
        hovermode="x unified",
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.0,
            xanchor="right",
            x=1,
            bgcolor="rgba(0,0,0,0)",
        ),
    )
    fig.update_xaxes(showgrid=True, gridcolor=COLOR_GRID, linecolor=COLOR_GRID)
    fig.update_yaxes(showgrid=True, gridcolor=COLOR_GRID, linecolor=COLOR_GRID)
    fig.update_yaxes(title_text="Squeeze", title_font=dict(size=10), row=2, col=1)
    return fig


price_decimals = formatting.price_decimals


# Streamlit 每次互動(例如展開折疊區塊)都會重跑整個腳本。
# 沒有快取的話,每次點擊都會對 OKX 發出十餘次請求,既慢又容易被限流。
@st.cache_data(ttl=300, show_spinner=False)
def load_indicators(symbol: str, timeframe: str) -> pd.DataFrame:
    return indicators.add_indicators(
        data_fetcher.fetch_ohlcv(symbol, timeframe=timeframe), timeframe
    )


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def load_backtest(symbol: str, timeframe: str) -> pd.DataFrame:
    # 抓上千根歷史 K 線並逐根重算,約 15–30 秒,快取久一點
    return backtest.score_history(symbol, timeframe)


def verdict(hit: float | None, base: float | None, n: int) -> str:
    """把「方向對的比例 vs 隨便挑」翻成一句白話。"""
    if hit is None or base is None or n == 0:
        return "還沒有結果"
    diff = hit - base
    if diff >= 5:
        text = f"比隨便挑好 {diff:.0f} 個百分點"
    elif diff <= -5:
        text = f"比隨便挑差 {-diff:.0f} 個百分點"
    else:
        text = "和隨便挑差不多"
    if n < 30:
        text += f"(只有 {n} 次,可能只是運氣)"
    return text


@st.cache_data(ttl=3600, show_spinner=False)
def load_zones(symbol: str, price: float) -> list:
    # 日線區間變動遠慢於 1 小時訊號,快取時間拉長
    return levels.fetch_zones(symbol, price)


@st.cache_data(ttl=300, show_spinner=False)
def load_trade_log() -> dict | None:
    """讀取排程推到 trade-log 分支的模擬交易紀錄。

    分支在第一次有紀錄寫出前不存在,GitHub 回 404,此時回 None 表示「還沒有紀錄」,
    和抓取失敗(拋出例外)分開處理。
    """
    response = requests.get(config.TRADE_LOG_URL, timeout=15)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def make_equity_chart(trades: pd.DataFrame) -> go.Figure:
    """累計已實現損益隨平倉時間的變化。單一數列,標題即說明,不需要圖例。"""
    # 起點補 0(放在第一筆的進場時間),讓第一筆的盈虧也看得出方向
    x = [trades["entry_time"].min()] + list(trades["exit_time"])
    y = [0.0] + list(trades["cumulative"])
    fig = go.Figure(
        go.Scatter(
            x=x,
            y=y,
            mode="lines+markers",
            line=dict(color=COLOR_EMA_FAST, width=2, shape="hv"),
            marker=dict(size=8, color=COLOR_EMA_FAST, line=dict(color="white", width=2)),
            hovertemplate="%{x|%m-%d %H:%M}<br>累計 %{y:+.2f} USDT<extra></extra>",
        )
    )
    fig.add_hline(y=0, line=dict(color=COLOR_BAND, width=1, dash="dot"))
    fig.update_layout(
        height=280,
        margin=dict(l=8, r=8, t=30, b=8),
        title=dict(text="累計已實現損益(USDT)", font=dict(size=13)),
        plot_bgcolor="white",
        paper_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#334155", size=12),
        hovermode="closest",
        showlegend=False,
    )
    fig.update_xaxes(gridcolor=COLOR_GRID)
    fig.update_yaxes(gridcolor=COLOR_GRID, zeroline=False)
    return fig


def show_positions(positions: dict, evaluations: dict) -> None:
    if positions:
        rows = []
        for symbol, pos in positions.items():
            live = evaluations.get(symbol, {}).get("live_price")
            rows.append(
                {
                    "標的": symbol,
                    "方向": "做" + auto_trader.SIDE_NAME[pos["side"]],
                    "進場時間": pd.Timestamp(pos["entry_time"]).strftime("%m-%d %H:%M"),
                    "進場價": formatting.format_price(pos["entry_price"]),
                    "停損": formatting.format_price(pos["stop"]),
                    "現價": "—" if live is None else formatting.format_price(live),
                    "未實現損益": "—" if live is None
                    else f"{auto_trader.position_pnl(pos, live):+.2f} USDT",
                }
            )
        st.dataframe(pd.DataFrame(rows).set_index("標的"), use_container_width=True)
    else:
        st.caption("沒有持倉。")


def prepare_trades(closed: list[dict]) -> pd.DataFrame:
    """平倉紀錄轉成依平倉時間排序的表,附累計損益。"""
    tdf = pd.DataFrame(closed)
    # 停損的時間取自 K 棒、沒有微秒,其他平倉有;兩種寫法混在一起要指定 ISO8601 才讀得了
    tdf["exit_time"] = pd.to_datetime(tdf["exit_time"], format="ISO8601").dt.tz_convert(config.DISPLAY_TIMEZONE)
    tdf["entry_time"] = pd.to_datetime(tdf["entry_time"], format="ISO8601").dt.tz_convert(config.DISPLAY_TIMEZONE)
    tdf = tdf.sort_values("exit_time").reset_index(drop=True)
    tdf["cumulative"] = tdf["pnl"].cumsum()
    return tdf


def show_trades(tdf: pd.DataFrame) -> None:
    table = pd.DataFrame(
        {
            "平倉時間": tdf["exit_time"].dt.strftime("%Y-%m-%d %H:%M"),
            "標的": tdf["symbol"],
            "方向": "做" + tdf["side"].map(auto_trader.SIDE_NAME),
            "進場時間": tdf["entry_time"].dt.strftime("%m-%d %H:%M"),
            "進場價": tdf["entry_price"].map(formatting.format_price),
            "出場價": tdf["exit_price"].map(formatting.format_price),
            "出場原因": tdf["reason"],
            "損益(USDT)": tdf["pnl"].map(lambda v: f"{v:+.2f}"),
        }
    )
    st.dataframe(table.iloc[::-1].set_index("平倉時間"), use_container_width=True)


st.set_page_config(page_title="Market Signal Radar", layout="wide")

st.title("Market Signal Radar")

head_left, head_right = st.columns([3, 1])
with head_right:
    timeframe = st.selectbox(
        "K 線時框",
        config.DASHBOARD_TIMEFRAMES,
        index=config.DASHBOARD_TIMEFRAMES.index(config.TIMEFRAME),
        help=(
            f"僅影響此頁面。LINE 通知固定使用 {config.TIMEFRAME},不受此處切換影響。"
        ),
    )
with head_left:
    st.caption(
        f"資料來源:OKX 公開 API｜檢視時框:{timeframe}"
        f"(通知固定 {config.TIMEFRAME})｜僅供參考,非投資建議"
    )
    if timeframe != config.TIMEFRAME:
        st.info(
            f"目前檢視 {timeframe} 時框,與通知所用的 {config.TIMEFRAME} 不同,"
            f"因此下方訊號與你收到的 LINE 內容可能不一致。",
            icon="ℹ️",
        )

if st.button("🔄 重新整理"):
    # 清掉快取才會真的重抓,否則按了也是拿到同一份資料
    st.cache_data.clear()

with st.spinner("抓取資料並計算指標中..."):
    evaluations = {}
    indicator_dfs = {}
    zone_map = {}
    errors = {}
    for symbol in config.SYMBOLS:
        try:
            df = load_indicators(symbol, timeframe)
        except Exception as exc:
            errors[symbol] = str(exc)
            continue
        zones = load_zones(symbol, float(df["close"].iloc[-2]))
        evaluations[symbol] = signals.evaluate(df, symbol, zones)
        indicator_dfs[symbol] = df
        zone_map[symbol] = zones

if errors:
    for symbol, msg in errors.items():
        st.error(f"{symbol} 抓取失敗:{msg}")

if evaluations:
    # 指標卡顯示即時價;漲跌幅為相對訊號所依據的已收盤 K 棒
    st.subheader("即時報價")
    items = list(evaluations.items())
    for row_start in range(0, len(items), 3):
        cols = st.columns(3)
        for col, (symbol, ev) in zip(cols, items[row_start:row_start + 3]):
            change = (ev["live_price"] / ev["price"] - 1) * 100
            dp = price_decimals(ev["live_price"])
            emoji, _ = SIGNAL_STYLE[ev["label"]]
            col.metric(
                label=f"{emoji} {symbol}",
                value=f"{ev['live_price']:,.{dp}f}",
                delta=f"{change:+.2f}%",
            )

    # 所有標的取自同一時框,K 棒時間一致,取任一筆標示即可
    candle_time = next(iter(evaluations.values()))["candle_time"]
    st.subheader("訊號總覽")
    st.caption(
        f"訊號依據 {candle_time:%m-%d %H:%M} 起算的已收盤 K 棒(台灣時間)。"
        f"未收盤的 K 棒價格仍在變動,不納入判斷,因此訊號在該根 K 棒期間維持不變。"
        f"　🔔 標記者會發送 LINE 通知,其餘僅在此顯示。"
    )
    rows = []
    for symbol, ev in evaluations.items():
        ema_trend = (
            "多頭排列"
            if ev["ema_fast"] > ev["ema_slow"]
            else "空頭排列"
            if ev["ema_fast"] < ev["ema_slow"]
            else "持平"
        )
        macd_trend = "MACD > 訊號線" if ev["macd"] > ev["macd_signal"] else "MACD < 訊號線"
        emoji, _ = SIGNAL_STYLE[ev["label"]]
        rows.append(
            {
                "標的": symbol,
                "現價": round(ev["price"], price_decimals(ev["price"])),
                "RSI": round(ev["rsi"], 1),
                "MACD狀態": macd_trend,
                "均線排列": ema_trend,
                "量能": (
                    f"{ev['volume_ratio']:.2f}x"
                    if ev["volume_ratio"] is not None
                    else "—"
                ),
                "擠壓": indicator_dfs[symbol]["sqz_state"].iloc[-2],
                "CE": "多" if ev["ce_direction"] == 1 else "空",
                "CE停損": (
                    formatting.format_price(ev["ce_stop"])
                    if ev["ce_stop"] is not None
                    else "—"
                ),
                "鄰近區間": (
                    f"{ev['near_zone']['kind']}×{ev['near_zone']['touches']}"
                    if ev["near_zone"]
                    else "—"
                ),
                "通知": "🔔" if symbol in config.ALERT_SYMBOLS else "",
                "訊號": f"{emoji} {ev['label']}",
                "分數": ev["score"],
            }
        )

    overview_df = pd.DataFrame(rows).set_index("標的")

    def shade_signal(value: str) -> str:
        for label, (_, bg) in SIGNAL_STYLE.items():
            if value.endswith(label):
                return f"background-color: {bg}"
        return ""

    def shade_score(value: int) -> str:
        if value > 0:
            return f"color: {COLOR_UP}; font-weight: 600"
        if value < 0:
            return f"color: {COLOR_DOWN}; font-weight: 600"
        return "color: #64748b"

    styled = (
        overview_df.style
        .map(shade_signal, subset=["訊號"])
        .map(shade_score, subset=["分數"])
    )
    st.dataframe(styled, use_container_width=True)

    st.subheader("詳細判斷理由")
    for symbol, ev in evaluations.items():
        emoji, _ = SIGNAL_STYLE[ev["label"]]
        with st.expander(f"{emoji} {symbol} — {ev['label']}(分數 {ev['score']})"):
            st.plotly_chart(
                make_candlestick_chart(
                    indicator_dfs[symbol], symbol, zone_map.get(symbol)
                ),
                use_container_width=True,
            )

            dp = price_decimals(ev["price"])
            cols = st.columns(4)
            cols[0].metric(
                "收盤價",
                f"{ev['price']:,.{dp}f}",
                help="訊號所依據的已收盤 K 棒收盤價,非即時價格。",
            )
            cols[1].metric("RSI", f"{ev['rsi']:.1f}")
            cols[2].metric(
                f"EMA{config.EMA_FAST} / EMA{config.EMA_SLOW}",
                f"{ev['ema_fast']:,.{dp}f}",
                delta=f"{ev['ema_fast'] - ev['ema_slow']:+,.{dp}f}",
            )
            cols[3].metric(
                "量能",
                f"{ev['volume_ratio']:.2f}x" if ev["volume_ratio"] is not None else "—",
                help="相對過去 20 根 K 棒均量。僅加密貨幣標的套用量能確認。",
            )

            if ev["ce_stop"] is not None:
                gap = (ev["price"] - ev["ce_stop"]) / ev["price"] * 100
                st.metric(
                    f"Chandelier Exit 停損({'多方' if ev['ce_direction'] == 1 else '空方'})",
                    formatting.format_price(ev["ce_stop"]),
                    delta=f"距現價 {abs(gap):.2f}%",
                    delta_color="off",
                    help=(
                        f"ATR({config.ce_period(timeframe)})×{config.CE_MULTIPLIER} 的移動停損。"
                        "持多時只往上抬、持空時只往下降,收盤價跌破即翻轉方向。"
                    ),
                )

            st.markdown("**觸發條件**")
            for reason in ev["reasons"]:
                st.markdown(f"- {reason}")

            # RSI、MACD、布林只在穿越那一根給分,下一根分數就歸零。
            # 這兩份清單補上「剛發生過」與「快要發生」,只供參考、不計分。
            status = signals.condition_status(indicator_dfs[symbol])
            arrow = {1: ":green[▲]", -1: ":red[▼]"}

            st.markdown(f"**最近觸發、仍成立**(近 {config.CONDITION_LOOKBACK} 根)")
            if status["recent"]:
                for item in status["recent"]:
                    st.markdown(
                        f"- {arrow[item['direction']]} {item['name']}:"
                        f"{item['bars_ago']} 根前({item['time']:%m-%d %H:%M})觸發,"
                        f"{formatting.format_price(item['trigger_price'])} → "
                        f"{formatting.format_price(ev['price'])}"
                        f"({item['change_pct']:+.2f}%),之後每一根都仍成立"
                    )
            else:
                st.caption("沒有。觸發後仍成立的事件才會列出,中途失效的不列。")

            st.markdown("**接近、但還沒觸發**")
            if status["near"]:
                for item in status["near"]:
                    st.markdown(f"- {arrow[item['direction']]} {item['text']}")
            else:
                st.caption("沒有。")
            st.caption("以上只描述已發生的事件與現在離條件的距離,不計分,也不代表接下來會發生。")

st.subheader("模擬交易")
st.caption(
    f"依 LINE 通知同一套訊號自動開平倉的模擬結果:{'、'.join(config.TRADE_SYMBOLS)} 永續合約,"
    f"逐倉 {config.TRADE_LEVERAGE} 倍、每筆保證金 {config.TRADE_MARGIN_USDT:g} USDT、"
    f"停損 {config.TRADE_STOP_LOSS_PCT:g}%。**不是真實下單**;未計資金費率與滑價,實盤只會比這裡差。"
    "紀錄由排程每小時更新,這裡最多延遲約 5 分鐘。"
)
try:
    trade_log = load_trade_log()
    trade_log_error = None
except Exception as exc:
    trade_log, trade_log_error = None, str(exc)

if trade_log_error:
    st.error(f"讀取模擬交易紀錄失敗:{trade_log_error}")
elif trade_log is None:
    st.info(
        "還沒有模擬交易紀錄。排程第一次執行只記錄訊號,要等分數剛達到 "
        f"±{config.TRADE_ENTRY_SCORE} 才會開第一筆。",
        icon="⏳",
    )
else:
    closed = trade_log.get("trades", [])
    positions = trade_log.get("positions", {})
    stats = auto_trader.summarize(closed)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("已實現損益", f"{stats['total']:+.2f} USDT")
    m2.metric("已平倉", f"{stats['count']} 筆")
    m3.metric(
        "勝率",
        "—" if stats["win_rate"] is None else f"{stats['win_rate']:.0%}",
        help="損益大於 0(已扣手續費)的筆數比例",
    )
    m4.metric("平均每筆", "—" if stats["avg"] is None else f"{stats['avg']:+.2f} USDT")

    st.markdown("**目前持倉**")
    show_positions(positions, evaluations)

    if closed:
        tdf = prepare_trades(closed)
        st.plotly_chart(make_equity_chart(tdf), use_container_width=True)

        with st.expander(f"每一筆交易({len(tdf)} 筆,新到舊)"):
            show_trades(tdf)

    if trade_log.get("pending"):
        st.caption(f"🌙 有 {len(trade_log['pending'])} 行夜間事件尚未通知,會附在早上第一則 LINE。")

    breakout = trade_log.get("breakout")
    if breakout:
        st.markdown("**規則比較:要不要加入「突破 7 天高低點」**")
        started = pd.Timestamp(breakout["started"]).tz_convert(config.DISPLAY_TIMEZONE)
        books = {
            f"目前規則({config.TRADE_ENTRY_SCORE} 分開倉)": (
                auto_trader.trades_since(closed, breakout["started"]),
                sum(pd.Timestamp(p["entry_time"]) >= started for p in positions.values()),
            ),
            f"加突破規則({config.BREAKOUT_ENTRY_SCORE} 分開倉)": (
                breakout["trades"], len(breakout["positions"]),
            ),
        }
        compare = []
        for name, (book_trades, holding) in books.items():
            book = auto_trader.summarize(book_trades)
            compare.append(
                {
                    "規則": name,
                    "已實現損益": f"{book['total']:+.2f} USDT",
                    "已平倉": f"{book['count']} 筆",
                    "勝率": "—" if book["win_rate"] is None else f"{book['win_rate']:.0%}",
                    "平均每筆": "—" if book["avg"] is None else f"{book['avg']:+.2f} USDT",
                    "持倉中": f"{holding} 筆",
                }
            )
        st.dataframe(pd.DataFrame(compare).set_index("規則"), use_container_width=True)
        st.caption(
            f"兩邊都只算 {started:%Y-%m-%d %H:%M} 之後進場的交易。突破規則:1 小時收盤突破前 "
            f"{config.BREAKOUT_BARS // 24} 天高點加 1 分、跌破低點扣 1 分,其餘相同;只在這裡記錄,不發 LINE。"
            "依回測平均每月約 5~6 筆,筆數少時的差距多半是運氣。"
        )
        with st.expander("突破規則的持倉與交易"):
            show_positions(breakout["positions"], evaluations)
            if breakout["trades"]:
                show_trades(prepare_trades(breakout["trades"]))
            else:
                st.caption("還沒有已平倉的交易。")

st.subheader("訊號對答案(回測)")
st.caption(
    "用過去的 K 線逐根重算分數(和上方訊號、LINE 通知同一套規則),看分數出現之後價格實際怎麼走,"
    "並和「全部 K 棒」對照。好的壞的都列出來,不挑選。"
)
bt_symbol = st.selectbox(
    "選一個標的開始計算",
    config.SYMBOLS,
    index=None,
    placeholder="選擇標的(抓歷史資料並重算,約 15–30 秒)",
    key="bt_symbol",
)
if bt_symbol:
    try:
        with st.spinner(f"抓取 {bt_symbol} {timeframe} 歷史 K 線並逐根重算分數中..."):
            hist = load_backtest(bt_symbol, timeframe)
    except Exception as exc:
        st.error(f"{bt_symbol} 回測失敗:{exc}")
        hist = None

    if hist is not None and hist.empty:
        st.info(f"{bt_symbol} 在 {timeframe} 的歷史 K 線太少,不足 {config.BACKTEST_WARMUP} 根暖機期,無法回測。")
    if hist is not None and not hist.empty:
        horizons = config.BACKTEST_HORIZONS[timeframe]
        st.caption(
            f"{bt_symbol}｜{timeframe}｜{hist['time'].iloc[0]:%Y-%m-%d} ~ "
            f"{hist['time'].iloc[-1]:%Y-%m-%d %H:%M}(台灣時間),共 {len(hist):,} 根已收盤 K 棒"
        )

        alerts = backtest.simulate_alerts(hist, timeframe)
        summary = backtest.alert_summary(alerts, hist, timeframe)
        alert_kind = " LINE 通知" if timeframe == config.TIMEFRAME else "強烈訊號"

        st.markdown(f"**模擬{alert_kind}:方向對了幾次**")
        _, last_title = horizons[-1]
        for name, row in summary.iterrows():
            hit = row[f"{last_title} 方向對"]
            base = row[f"{last_title} 隨便挑"]
            hit = None if pd.isna(hit) else float(hit)
            base = None if pd.isna(base) else float(base)
            st.markdown(
                f"- {name} {int(row['次數'])} 次,{last_title}方向對 "
                f"{'—' if hit is None else f'{hit:.0f}%'}"
                f"(隨便挑一根往同方向:{'—' if base is None else f'{base:.0f}%'}):"
                + verdict(hit, base, int(row[f"{last_title} 已有結果"]))
            )
        pct_cols = [c for c in summary.columns if c.endswith(("方向對", "隨便挑"))]
        ret_cols = [c for c in summary.columns if c.endswith("順向中位數")]
        st.dataframe(
            summary.style.format("{:.0f}%", subset=pct_cols, na_rep="—")
            .format("{:+.2f}%", subset=ret_cols, na_rep="—"),
            use_container_width=True,
        )
        st.caption(
            (
                f"依 LINE 通知的規則模擬:分數絕對值 ≥ {config.ALERT_MIN_SCORE}、標籤和上次不同、"
                f"只在台灣 08:00–23:59 檢查"
                + (f"、冷卻 {config.ALERT_COOLDOWN_HOURS} 小時" if config.ALERT_COOLDOWN_HOURS > 0 else "")
                + "。"
                if timeframe == config.TIMEFRAME
                else f"{timeframe} 沒有實際通知,這裡把分數絕對值 ≥ {config.ALERT_MIN_SCORE} 且標籤改變的那根當作一次訊號。"
            )
            + "「方向對」是做多之後漲、做空之後跌;「隨便挑」是同期間全部 K 棒之後往同方向走的比例;"
            "「順向中位數」是往訊號方向的漲跌,正的代表賺。"
        )

        st.markdown("**各標籤出現之後的漲跌**")
        stats = backtest.label_stats(hist, timeframe)
        st.dataframe(
            stats.style.format("{:+.2f}%", subset=[c for c in stats.columns if c.endswith("中位數")], na_rep="—")
            .format("{:.1f}%", subset=[c for c in stats.columns if c.endswith("上漲比例")], na_rep="—"),
            use_container_width=True,
        )
        st.caption(
            "每一根 K 棒都算一次,連續多根同一標籤時樣本彼此重疊,次數會比獨立事件多。"
            "看法是和最後一列「全部 K 棒」比:做多標籤的上漲比例要明顯較高、做空標籤要明顯較低,"
            "才代表標籤對方向有幫助;差不多就代表和隨便挑一樣。"
        )

        with st.expander(f"每一次模擬{alert_kind}({len(alerts)} 次,新到舊)"):
            if alerts.empty:
                st.caption("這段期間沒有。")
            else:
                table = pd.DataFrame(
                    {
                        "時間": alerts["time"].dt.strftime("%Y-%m-%d %H:%M"),
                        "訊號": alerts["label"],
                        "分數": alerts["score"],
                        "收盤價": alerts["close"].map(formatting.format_price),
                    }
                )
                for bars, title in horizons:
                    signed = alerts[f"ret_{bars}"] * alerts["direction"] * 100
                    table[f"{title}(順向)"] = signed.map(
                        lambda v: "等結果" if pd.isna(v) else f"{v:+.2f}%"
                    )
                st.dataframe(table.iloc[::-1].set_index("時間"), use_container_width=True)

        st.caption(
            "限制:期間只涵蓋最近一段行情,結果會隨行情改變;壓力支撐只用當時已收完的日線,"
            "Chandelier Exit 的狀態和起算點有關,與實盤(只抓 200 根)在少數 K 棒會不同;"
            "沒有扣手續費與滑價。過去的結果不代表之後也會這樣。"
        )
