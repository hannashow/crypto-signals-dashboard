"""Market Signal Radar — 多空訊號儀表板(Streamlit)。"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
from plotly.subplots import make_subplots

SOURCES = sorted(Path(__file__).parent.glob("*.py"))


@st.cache_resource(max_entries=1, show_spinner=False)
def forget_old_modules(version: list[int]) -> None:
    """程式更新後第一次執行時,清掉記憶體裡舊版的模組,下面的 import 才會載入新版。

    Streamlit Cloud 拉下新程式後只重跑 app.py,不會重新載入已經 import 的模組,
    新舊混用就會出錯。version 是每個檔案的修改時間,沒變就不會再執行。
    """
    for path in SOURCES:
        sys.modules.pop(path.stem, None)


forget_old_modules([path.stat().st_mtime_ns for path in SOURCES])

import alert_log  # noqa: E402
import auto_trader  # noqa: E402
import backtest  # noqa: E402
import config  # noqa: E402
import data_fetcher  # noqa: E402
import formatting  # noqa: E402
import indicators  # noqa: E402
import levels  # noqa: E402
import signals  # noqa: E402
import ui  # noqa: E402

# 手機瀏覽器(Android、iPhone)的 User-Agent 都帶有 Mobi
IS_MOBILE = "Mobi" in (st.context.headers.get("User-Agent") or "")

CHART_BARS = 56 if IS_MOBILE else 100  # K 線圖顯示的最近根數,避免太密集

# 圖表與表格的配色,和 style.css 的 :root、.streamlit/config.toml 是同一組,要一起改。
# 頁面上只有多空兩色帶有彩度,均線用的藍與橙只出現在圖裡
COLOR_UP = "#36CFA8"
COLOR_DOWN = "#E5484D"
COLOR_UP_TEXT = "#4FDDB9"    # 文字用亮一階,在深色底上才夠清楚
COLOR_DOWN_TEXT = "#FF7E82"
COLOR_EMA_FAST = "#6FB1FF"
COLOR_EMA_SLOW = "#F0B35A"
COLOR_BAND = "#8C98AD"
COLOR_GRID = "#222A37"
COLOR_PANEL = "#141922"
COLOR_INK = "#E9EDF5"
COLOR_MUTED = "#94A0B5"

DAY_MS = 24 * 60 * 60 * 1000  # Plotly 的時間刻度以毫秒計
CHART_FONT = "IBM Plex Sans Condensed, PingFang TC, Noto Sans TC, Microsoft JhengHei, sans-serif"

# 手機沒有滑鼠停留,工具列會一直蓋在圖上,因此不顯示
PLOT_CONFIG = {
    "displaylogo": False,
    "displayModeBar": False if IS_MOBILE else "hover",
    "modeBarButtonsToRemove": ["select2d", "lasso2d", "autoScale2d"],
}


def rgba(color: str, alpha: float) -> str:
    """#RRGGBB 加上透明度。"""
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r},{g},{b},{alpha})"


def style_figure(fig: go.Figure, height: int) -> None:
    """兩張圖共用的底色、字型與軸線。"""
    fig.update_layout(
        height=height,
        plot_bgcolor=COLOR_PANEL,
        paper_bgcolor=COLOR_PANEL,
        font=dict(family=CHART_FONT, color=COLOR_MUTED, size=12),
        hoverlabel=dict(
            bgcolor=COLOR_PANEL,
            bordercolor=COLOR_GRID,
            font=dict(family=CHART_FONT, color=COLOR_INK, size=12),
        ),
        modebar=dict(bgcolor="rgba(0,0,0,0)", color=COLOR_MUTED, activecolor=COLOR_INK),
        # 手機上在圖表拖曳會變成框選縮放,擋住頁面捲動,因此關掉
        dragmode=False if IS_MOBILE else "zoom",
    )
    fig.update_xaxes(
        showgrid=False,
        linecolor=COLOR_GRID,
        nticks=5 if IS_MOBILE else 9,
        automargin=True,
        hoverformat="%m-%d %H:%M",
        spikethickness=1,
        spikecolor=COLOR_MUTED,
        # 刻度間隔不到一天才標時刻,否則整排都是 00:00
        tickformatstops=[
            dict(dtickrange=[None, DAY_MS - 1], value="%m/%d<br>%H:%M"),
            dict(dtickrange=[DAY_MS, None], value="%m/%d"),
        ],
    )
    fig.update_yaxes(gridcolor=COLOR_GRID, linecolor="rgba(0,0,0,0)", zeroline=False, side="right")


def make_candlestick_chart(
    df: pd.DataFrame, symbol: str, zones: list | None = None
) -> go.Figure:
    """畫出蠟燭圖(疊加 EMA、布林通道、CE 停損與壓力支撐區),
    下方副圖為 Squeeze Momentum 動能柱與擠壓狀態。"""
    chart_df = df.tail(CHART_BARS)
    live_price = float(df["close"].iloc[-1])
    price_hover = f"%{{y:,.{price_decimals(live_price)}f}}"

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.05,
        row_heights=[0.77, 0.23],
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
                opacity=0.13,
                line_width=0,
                layer="below",
                annotation_text=f"{'支撐' if is_support else '壓力'}×{zone.touches}",
                annotation_position="top left",
                annotation_font=dict(
                    size=11, color=COLOR_UP_TEXT if is_support else COLOR_DOWN_TEXT
                ),
                row=1, col=1,
            )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=chart_df["bb_upper"],
            name="布林通道",
            legendgroup="bb",
            hovertemplate=f"布林上軌 : {price_hover}<extra></extra>",
            line=dict(width=1, color=rgba(COLOR_BAND, 0.55)),
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=chart_df["bb_lower"],
            name="布林通道",
            legendgroup="bb",
            showlegend=False,
            hovertemplate=f"布林下軌 : {price_hover}<extra></extra>",
            line=dict(width=1, color=rgba(COLOR_BAND, 0.55)),
            # 與上軌之間填色,讓通道範圍一眼可辨
            fill="tonexty",
            fillcolor=rgba(COLOR_BAND, 0.08),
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
            name=ui.ticker(symbol),
            showlegend=False,
            hoverinfo="text",
            hovertext=[
                "開 {}　高 {}<br>低 {}　收 {}".format(*map(formatting.format_price, bar))
                for bar in chart_df[["open", "high", "low", "close"]].itertuples(index=False)
            ],
            increasing_line_color=COLOR_UP,
            increasing_fillcolor=COLOR_UP,
            decreasing_line_color=COLOR_DOWN,
            decreasing_fillcolor=COLOR_DOWN,
            line=dict(width=1.2),
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=chart_df["ema_fast"],
            name=f"EMA{config.EMA_FAST}",
            line=dict(width=1.8, color=COLOR_EMA_FAST),
            hovertemplate=price_hover,
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=chart_df["ema_slow"],
            name=f"EMA{config.EMA_SLOW}",
            line=dict(width=1.8, color=COLOR_EMA_SLOW),
            hovertemplate=price_hover,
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
            line=dict(width=2, dash="dot", color=COLOR_UP),
            connectgaps=False,
            hovertemplate=price_hover,
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=chart_df["timestamp"],
            y=ce_short,
            name="CE 停損(空)",
            line=dict(width=2, dash="dot", color=COLOR_DOWN),
            connectgaps=False,
            hovertemplate=price_hover,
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
            arrowhead=0,
            arrowwidth=1,
            arrowcolor=COLOR_UP if is_buy else COLOR_DOWN,
            ay=26 if is_buy else -26,
            ax=0,
            bgcolor=COLOR_UP if is_buy else COLOR_DOWN,
            borderpad=3,
            font=dict(color=COLOR_PANEL, size=11),
            row=1, col=1,
        )

    # 現價:橫貫主圖的虛線,價格標在右側座標軸上
    fig.add_hline(
        y=live_price, line=dict(color=COLOR_INK, width=1, dash="dot"), opacity=0.55, row=1, col=1
    )
    fig.add_annotation(
        x=1, xref="paper", xanchor="left",
        y=live_price, yref="y",
        text=formatting.format_price(live_price),
        showarrow=False,
        bgcolor=COLOR_INK,
        borderpad=3,
        font=dict(color=COLOR_PANEL, size=11),
    )

    # ── 副圖:Squeeze Momentum ──
    mom = chart_df["sqz_momentum"]
    prev_mom = mom.shift(1)
    # 四色柱:零軸上下決定方向,與前一根比較決定強弱。
    # 亮色為動能增強、暗色為動能減弱 —— 暗色是動能轉折的預警,
    # 價格尚未反轉但推力已在消退。
    bar_colors = np.where(
        mom > 0,
        np.where(mom > prev_mom, COLOR_UP, rgba(COLOR_UP, 0.42)),
        np.where(mom < prev_mom, COLOR_DOWN, rgba(COLOR_DOWN, 0.42)),
    )
    fig.add_trace(
        go.Bar(
            x=chart_df["timestamp"],
            y=mom,
            name="Squeeze 動能",
            marker=dict(color=bar_colors, line_width=0),
            showlegend=False,
            hovertemplate=price_hover,
        ),
        row=2, col=1,
    )

    # 零軸上的擠壓狀態點
    state_color = {
        "擠壓中": COLOR_INK,
        "已釋放": rgba(COLOR_MUTED, 0.55),
        "過渡": COLOR_EMA_FAST,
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
            ),
            showlegend=False,
            hovertemplate="%{customdata}<extra></extra>",
            customdata=chart_df["sqz_state"],
        ),
        row=2, col=1,
    )

    style_figure(fig, 420 if IS_MOBILE else 540)
    fig.update_layout(
        margin=dict(l=4, r=66, t=34, b=28),  # 右側留給現價標籤
        bargap=0.25,
        xaxis_rangeslider_visible=False,
        hovermode="x unified",
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.01,
            xanchor="left",
            x=0,
            bgcolor="rgba(0,0,0,0)",
            font=dict(size=11.5),
        ),
    )
    fig.update_yaxes(showgrid=False, showticklabels=False, row=2, col=1)
    fig.add_annotation(
        x=0, xref="paper", xanchor="left",
        y=1, yref="y2 domain", yanchor="bottom",
        text="Squeeze 動能",
        showarrow=False,
        font=dict(size=11),
    )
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
def load_alerts() -> pd.DataFrame:
    """讀取排程推到 trade-log 分支的通知紀錄,每次通知一列。

    剛上線、排程還沒跑過時分支上沒有這個檔,GitHub 回 404,先用 repo 裡的起始資料。
    """
    response = requests.get(config.ALERT_LOG_URL, timeout=15)
    if response.status_code == 404:
        return alert_log.to_frame(alert_log.load(alert_log.SEED_FILE))
    response.raise_for_status()
    return alert_log.to_frame(response.json())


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
    color = COLOR_UP if y[-1] >= 0 else COLOR_DOWN
    fig = go.Figure(
        go.Scatter(
            x=x,
            y=y,
            mode="lines",
            line=dict(color=color, width=2, shape="hv"),
            fill="tozeroy",
            fillcolor=rgba(color, 0.12),
            hovertemplate="%{x|%m-%d %H:%M}<br>累計 %{y:+.2f} USDT<extra></extra>",
        )
    )
    # 只標最後一點:現在累計多少
    fig.add_trace(
        go.Scatter(
            x=x[-1:],
            y=y[-1:],
            mode="markers+text",
            text=[ui.signed(y[-1], 2)],
            textposition="middle right",
            textfont=dict(color=COLOR_INK, size=13),
            marker=dict(size=9, color=color, line=dict(color=COLOR_PANEL, width=2)),
            cliponaxis=False,
            hoverinfo="skip",
        )
    )
    fig.add_hline(y=0, line=dict(color=COLOR_MUTED, width=1), opacity=0.5)
    style_figure(fig, 260)
    fig.update_layout(margin=dict(l=4, r=40, t=8, b=28), hovermode="x", showlegend=False)
    # 右邊留空間給最後一點的數字,上下也留一點,才不會壓到座標軸
    room = (max(y) - min(y)) * 0.08 or 1
    fig.update_yaxes(range=[min(y) - room, max(y) + room])
    fig.update_xaxes(range=[x[0], x[-1] + (x[-1] - x[0]) * (0.18 if IS_MOBILE else 0.05)])
    return fig


# 表格裡代表方向的文字 → 顏色
SIDE_COLOR = {
    **dict.fromkeys(["多", "多頭", "做多", "強烈做多", "訊號線上"], COLOR_UP_TEXT),
    **dict.fromkeys(["空", "空頭", "做空", "強烈做空", "訊號線下"], COLOR_DOWN_TEXT),
}


def color_side(value: str) -> str:
    return f"color: {SIDE_COLOR[value]}" if value in SIDE_COLOR else ""


def color_sign(value: float) -> str:
    """損益與分數:正的綠、負的紅,顯示成 0 的不上色。"""
    if pd.isna(value) or round(value, 2) == 0:
        return ""
    return f"color: {COLOR_UP_TEXT if value > 0 else COLOR_DOWN_TEXT}"


def signed_money(value: float) -> str:
    return ui.signed(value, 2)


def show_positions(positions: dict, evaluations: dict) -> None:
    if positions:
        rows = []
        for symbol, pos in positions.items():
            live = evaluations.get(symbol, {}).get("live_price")
            rows.append(
                {
                    "標的": ui.ticker(symbol),
                    "方向": "做" + auto_trader.SIDE_NAME[pos["side"]],
                    "進場時間": pd.Timestamp(pos["entry_time"]).strftime("%m-%d %H:%M"),
                    "進場價": formatting.format_price(pos["entry_price"]),
                    "停損": formatting.format_price(pos["stop"]),
                    "現價": "—" if live is None else formatting.format_price(live),
                    "未實現損益(USDT)": None if live is None else auto_trader.position_pnl(pos, live),
                }
            )
        table = pd.DataFrame(rows).set_index("標的").astype({"未實現損益(USDT)": float})
        st.dataframe(
            table.style.map(color_side, subset=["方向"])
            .map(color_sign, subset=["未實現損益(USDT)"])
            .format({"未實現損益(USDT)": signed_money}, na_rep="—"),
            width="stretch",
            placeholder="—",
        )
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
            "標的": tdf["symbol"].map(ui.ticker),
            "方向": "做" + tdf["side"].map(auto_trader.SIDE_NAME),
            "進場時間": tdf["entry_time"].dt.strftime("%m-%d %H:%M"),
            "進場價": tdf["entry_price"].map(formatting.format_price),
            "出場價": tdf["exit_price"].map(formatting.format_price),
            "出場原因": tdf["reason"],
            "損益(USDT)": tdf["pnl"],
        }
    )
    st.dataframe(
        table.iloc[::-1].reset_index(drop=True).style
        .map(color_side, subset=["方向"])
        .map(color_sign, subset=["損益(USDT)"])
        .format({"損益(USDT)": signed_money}),
        width="stretch",
        hide_index=True,
    )


def show_alerts(alerts: pd.DataFrame) -> None:
    """每一次 LINE 通知和之後的漲跌,新到舊。"""
    change = alerts["change_24"]
    table = pd.DataFrame(
        {
            "通知時間": alerts["time"].dt.strftime("%m-%d %H:%M"),
            "標的": alerts["symbol"].map(ui.ticker),
            "訊號": alerts["score"].map(signals._label_for_score),
            "24 小時後": change,
            "結果": np.where(change.isna(), "—", np.where(change * alerts["direction"] > 0, "對", "錯")),
            "4 小時後": alerts["change_4"],
            "當時價格": alerts["price"].map(formatting.format_price),
        }
    )
    changes = ["24 小時後", "4 小時後"]
    st.dataframe(
        table.iloc[::-1].style.map(color_side, subset=["訊號"])
        .map(color_sign, subset=changes)
        .format(lambda value: f"{ui.signed(value, 2)}%", subset=changes, na_rep="等結果"),
        width="stretch",
        height=460,
        hide_index=True,
        placeholder="等結果",
    )


def section(title: str) -> None:
    st.html(f'<h3 class="section">{title}</h3>')


def on_pick(key: str) -> None:
    picked = st.session_state[key].get("picked")
    if picked:
        st.session_state["symbol"] = picked


def show_picker(key: str, html: str, height: str = "content") -> None:
    """分佈圖與清單共用:點了標的就切換右邊(手機是下面)顯示的那一檔。"""
    ui.picker(
        key=key,
        data={"html": html, "selected": st.session_state["symbol"]},
        on_picked_change=lambda: on_pick(key),
        height=height,
    )


def show_detail(
    symbol: str, ev: dict, df: pd.DataFrame, zones: list, timeframe: str, record: dict | None
) -> None:
    """單一標的:K 線圖、指標數值與判斷理由。record 是過去 LINE 通知的統計。"""
    st.html(ui.detail_head(symbol, ev, record))
    st.plotly_chart(
        make_candlestick_chart(df, symbol, zones),
        width="stretch",
        theme=None,
        config=PLOT_CONFIG,
        key="price_chart",
    )

    dp = price_decimals(ev["price"])
    ema_gap = ev["ema_fast"] - ev["ema_slow"]
    items = [
        ui.kpi("收盤價", f"{ev['price']:,.{dp}f}", "訊號依據的已收盤 K 棒"),
        ui.kpi("RSI", f"{ev['rsi']:.1f}", extra=ui.rsi_gauge(ev["rsi"])),
        ui.kpi(
            f"EMA{config.EMA_FAST} − EMA{config.EMA_SLOW}",
            ui.signed(ema_gap, dp),
            f"{ev['ema_fast']:,.{dp}f} / {ev['ema_slow']:,.{dp}f}",
            color=ui.tone(ema_gap),
        ),
        ui.kpi(
            "量能",
            "—" if ev["volume_ratio"] is None else f"{ev['volume_ratio']:.2f}x",
            f"相對近 {config.VOLUME_MA_PERIOD} 根均量"
            if symbol in config.VOLUME_CONFIRM_SYMBOLS
            else "只有加密貨幣看量能",
        ),
    ]
    if ev["ce_stop"] is not None:
        gap = abs(ev["price"] - ev["ce_stop"]) / ev["price"] * 100
        items.append(
            ui.kpi(
                f"CE 停損({'多方' if ev['ce_direction'] == 1 else '空方'})",
                formatting.format_price(ev["ce_stop"]),
                f"距收盤價 {gap:.2f}%",
            )
        )
    st.html(ui.kpis(items))

    # RSI、MACD、布林只在穿越那一根給分,下一根分數就歸零。
    # 後兩欄補上「剛發生過」與「快要發生」,只供參考、不計分。
    st.html(
        ui.condition_notes(ev, signals.condition_status(df))
        + '<p class="fine">最近觸發與接近條件只描述已發生的事件與現在離條件的距離,不計分,也不代表接下來會發生。'
        f"CE 停損是 ATR({config.ce_period(timeframe)})×{config.CE_MULTIPLIER:g} 的移動停損,"
        "持多時只往上抬、持空時只往下降,收盤價越過就翻轉方向。</p>"
    )


def shade_signal(label: str) -> str:
    """指標總表的訊號欄:強烈的底色較深,中性不上色。"""
    kind = ui.SIGNAL_CLASS[label]
    if kind == "flat":
        return ""
    color = COLOR_UP if kind.startswith("long") else COLOR_DOWN
    return f"background-color: {rgba(color, 0.32 if kind.endswith('2') else 0.13)}"


def show_table(evaluations: dict, indicator_dfs: dict) -> None:
    """所有標的的指標數值並排,點欄位標題可以排序。"""
    rows = []
    for symbol, ev in evaluations.items():
        rows.append(
            {
                "標的": ui.ticker(symbol),
                "訊號": ev["label"],
                "分數": ev["score"],
                "收盤價": ev["price"],
                "RSI": ev["rsi"],
                "MACD": "訊號線上" if ev["macd"] > ev["macd_signal"] else "訊號線下",
                "均線": (
                    "多頭"
                    if ev["ema_fast"] > ev["ema_slow"]
                    else "空頭"
                    if ev["ema_fast"] < ev["ema_slow"]
                    else "持平"
                ),
                "量能": ev["volume_ratio"],
                "擠壓": indicator_dfs[symbol]["sqz_state"].iloc[-2],
                "CE": "多" if ev["ce_direction"] == 1 else "空",
                "CE 停損": ev["ce_stop"],
                "鄰近區間": (
                    f"{ev['near_zone']['kind']}×{ev['near_zone']['touches']}"
                    if ev["near_zone"]
                    else "—"
                ),
                "LINE": (
                    "即時" if symbol in config.ALERT_SYMBOLS else "早報" if symbol in config.DIGEST_SYMBOLS else ""
                ),
            }
        )
    table = pd.DataFrame(rows).set_index("標的").astype({"量能": float, "CE 停損": float})
    st.dataframe(
        table.style.map(shade_signal, subset=["訊號"])
        .map(color_sign, subset=["分數"])
        .map(color_side, subset=["MACD", "均線", "CE"])
        .format(
            {
                "分數": ui.signed,
                "收盤價": formatting.format_price,
                "RSI": "{:.1f}",
                "量能": "{:.2f}x",
                "CE 停損": formatting.format_price,
            },
            na_rep="—",
        ),
        width="stretch",
        height="content",
        column_config={"標的": st.column_config.Column(width=78)},
        placeholder="—",
    )


st.set_page_config(page_title="Market Signal Radar", page_icon=":material/radar:", layout="wide")
st.html(Path(__file__).with_name("style.css"))

with st.container(key="topbar", horizontal=True, vertical_alignment="center"):
    st.html(
        '<div class="brand"><span class="logo"></span><div><h1>Market Signal Radar</h1>'
        "<p>資料來源:OKX 公開 API　僅供參考,非投資建議</p></div></div>"
    )
    timeframe = st.segmented_control(
        "K 線時框",
        config.DASHBOARD_TIMEFRAMES,
        default=config.TIMEFRAME,
        required=True,
        label_visibility="collapsed",
        key="timeframe",
    )
    if st.button("重新整理", icon=":material/refresh:"):
        # 清掉快取才會真的重抓,否則按了也是拿到同一份資料
        st.cache_data.clear()

if timeframe != config.TIMEFRAME:
    st.html(
        f'<p class="notice">目前檢視 {timeframe} 時框,LINE 通知固定使用 {config.TIMEFRAME},'
        "因此下方訊號與你收到的內容可能不一致。</p>"
    )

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
    st.error("\n".join(f"- {symbol} 抓取失敗:{msg}" for symbol, msg in errors.items()))

try:
    alerts = load_alerts()
    alerts_error = None
    records = {
        symbol: alert_log.summarize(alerts[alerts["symbol"] == symbol], 24)
        for symbol in config.SYMBOLS
        if symbol in set(alerts["symbol"])
    }
except Exception as exc:
    alerts, alerts_error, records = None, str(exc), {}

tab_signal, tab_alerts, tab_paper, tab_backtest = st.tabs(
    ["訊號", "通知成績單", "模擬交易", "回測"], key="tabs"
)

with tab_signal:
    if not evaluations:
        st.caption("目前抓不到任何標的的資料,稍後按「重新整理」再試一次。")
    else:
        if st.session_state.get("symbol") not in evaluations:
            st.session_state["symbol"] = next(iter(evaluations))

        with st.container(key="hero"):
            left, right = st.columns([0.34, 0.66], gap="large", vertical_alignment="center")
            with left:
                # 所有標的取自同一時框,K 棒時間一致,取任一筆標示即可
                candle_time = next(iter(evaluations.values()))["candle_time"]
                st.html(
                    ui.overview(
                        evaluations,
                        f"依 {candle_time:%m-%d %H:%M} 起算的已收盤 {timeframe} K 棒(台灣時間),"
                        "下一根收盤前訊號不會變。",
                    )
                )
            with right:
                show_picker("histogram", ui.histogram(evaluations))

        # 通知固定看 config.TIMEFRAME,其他時框的訊號和它不同,不標命中率
        shown_records = records if timeframe == config.TIMEFRAME else {}
        with st.container(key="board"):
            left, right = st.columns([0.36, 0.64], gap="medium")
            with left, st.container(key="watchbox", height="stretch"):
                show_picker(
                    "watchlist", ui.watchlist(evaluations, indicator_dfs, shown_records), height="stretch"
                )
            with right, st.container(key="detail"):
                symbol = st.session_state["symbol"]
                show_detail(
                    symbol, evaluations[symbol], indicator_dfs[symbol], zone_map[symbol], timeframe,
                    shown_records.get(symbol),
                )

        section("指標總表")
        show_table(evaluations, indicator_dfs)

with tab_alerts:
    st.html(
        '<p class="lead"><b>LINE 通知後來對了幾次。</b><span>每發出一次「強烈做多」或「強烈做空」,'
        "就記下 4 小時和 24 小時後的價格。做多之後漲、做空之後跌算對;"
        "「隨便挑」是同一個標的任選一個時間、往同方向走的比例。"
        "通知沒有明顯高過隨便挑,就不能當成進場訊號。</span></p>"
    )
    if alerts_error:
        st.error(f"讀取通知紀錄失敗:{alerts_error}")
    else:
        day, soon = alert_log.summarize(alerts, 24), alert_log.summarize(alerts, 4)
        st.html(
            ui.kpis(
                [
                    ui.kpi("24 小時後方向對", f"{day['hit']:.0f}%", verdict(day["hit"], day["base"], day["done"])),
                    ui.kpi("隨便挑", f"{day['base']:.0f}%", "任選一個時間,往同方向"),
                    ui.kpi(
                        "照通知做,平均每次", f"{ui.signed(day['average'], 2)}%", "抱 24 小時,未扣手續費",
                        color=ui.tone(round(day["average"], 2)),
                    ),
                    ui.kpi(
                        "已核對", str(day["done"]), f"另有 {day['waiting']} 次在等結果" if day["waiting"] else "",
                        unit="次",
                    ),
                ],
                big=True,
            )
        )

        section("各標的:24 小時後方向對的比例")
        st.html(ui.record_rows(records))

        section("每一次通知")
        everything = "全部"
        picked = st.segmented_control(
            "標的",
            [everything, *records],
            default=everything,
            required=True,
            format_func=ui.ticker,
            label_visibility="collapsed",
            key="alert_symbol",
        )
        show_alerts(alerts if picked == everything else alerts[alerts["symbol"] == picked])
        st.caption(
            f"從 {alerts['time'].iloc[0]:%Y-%m-%d} 開始記。漲跌是和通知當時的收盤價相比;"
            f"4 小時後方向對 {soon['hit']:.0f}%,隨便挑 {soon['base']:.0f}%。"
            f"股票({ui.tickers(config.DIGEST_SYMBOLS)})原本也是訊號一變就通知,"
            "改成每天早上一則之後,只記早報裡的強烈訊號。"
            "紀錄由排程每小時更新,這裡最多延遲約 5 分鐘。"
        )

with tab_paper:
    st.html(
        '<p class="lead"><b>不是真實下單。</b><span>依 LINE 通知同一套訊號自動開平倉的模擬結果:'
        f'{"、".join(ui.ticker(s) for s in config.TRADE_SYMBOLS)} 永續合約,'
        f"逐倉 {config.TRADE_LEVERAGE} 倍、每筆保證金 {config.TRADE_MARGIN_USDT:g} USDT、"
        f"停損 {config.TRADE_STOP_LOSS_PCT:g}%。未計資金費率與滑價,實盤只會比這裡差。"
        "紀錄由排程每小時更新,這裡最多延遲約 5 分鐘。</span></p>"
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

        st.html(
            ui.kpis(
                [
                    ui.kpi(
                        "已實現損益", ui.signed(stats["total"], 2), "已扣手續費",
                        color=ui.tone(round(stats["total"], 2)), unit="USDT",
                    ),
                    ui.kpi("已平倉", str(stats["count"]), unit="筆"),
                    ui.kpi(
                        "勝率",
                        "—" if stats["win_rate"] is None else f"{stats['win_rate']:.0%}",
                        "損益大於 0(已扣手續費)的筆數比例",
                    ),
                    ui.kpi(
                        "平均每筆",
                        "—" if stats["avg"] is None else ui.signed(stats["avg"], 2),
                        color=ui.tone(round(stats["avg"] or 0, 2)),
                        unit="" if stats["avg"] is None else "USDT",
                    ),
                ],
                big=True,
            )
        )

        if closed:
            tdf = prepare_trades(closed)
            with st.container(key="equity"):
                section("累計已實現損益(USDT)")
                st.plotly_chart(
                    make_equity_chart(tdf), width="stretch", theme=None, config=PLOT_CONFIG, key="equity_chart"
                )

        section("目前持倉")
        show_positions(positions, evaluations)

        if closed:
            with st.expander(f"每一筆交易({len(tdf)} 筆,新到舊)"):
                show_trades(tdf)

        if trade_log.get("pending"):
            st.caption(f"🌙 有 {len(trade_log['pending'])} 行夜間事件尚未通知,會附在早上第一則 LINE。")

        breakout = trade_log.get("breakout")
        if breakout:
            days = config.BREAKOUT_BARS // 24
            section(f"規則比較:要不要加入「突破 {days} 天高低點」")
            started = pd.Timestamp(breakout["started"]).tz_convert(config.DISPLAY_TIMEZONE)
            st.html(
                ui.cards(
                    [
                        ui.book_card(
                            "目前規則",
                            f"{config.TRADE_ENTRY_SCORE} 分開倉",
                            auto_trader.summarize(auto_trader.trades_since(closed, breakout["started"])),
                            sum(pd.Timestamp(p["entry_time"]) >= started for p in positions.values()),
                        ),
                        ui.book_card(
                            "加突破規則",
                            f"{config.BREAKOUT_ENTRY_SCORE} 分開倉",
                            auto_trader.summarize(breakout["trades"]),
                            len(breakout["positions"]),
                        ),
                    ]
                )
            )
            st.caption(
                f"兩邊都只算 {started:%Y-%m-%d %H:%M} 之後進場的交易。突破規則:1 小時收盤突破前 "
                f"{days} 天高點加 1 分、跌破低點扣 1 分,其餘相同;只在這裡記錄,不發 LINE。"
                "依回測平均每月約 5~6 筆,筆數少時的差距多半是運氣。"
            )
            with st.expander("突破規則的持倉與交易"):
                show_positions(breakout["positions"], evaluations)
                if breakout["trades"]:
                    show_trades(prepare_trades(breakout["trades"]))
                else:
                    st.caption("還沒有已平倉的交易。")

with tab_backtest:
    st.html(
        '<p class="lead"><b>訊號對答案。</b><span>用過去的 K 線逐根重算分數(和訊號頁、LINE 通知同一套規則),'
        "看分數出現之後價格實際怎麼走,並和「全部 K 棒」對照。好的壞的都列出來,不挑選。</span></p>"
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

            simulated = backtest.simulate_alerts(hist, bt_symbol, timeframe)
            summary = backtest.alert_summary(simulated, hist, timeframe)
            live_alerts = backtest.has_live_alerts(bt_symbol, timeframe)
            alert_kind = " LINE 通知" if live_alerts else "強烈訊號"

            section(f"模擬{alert_kind}:方向對了幾次")
            _, last_title = horizons[-1]
            odds = []
            for name, row in summary.iterrows():
                hit = row[f"{last_title} 方向對"]
                base = row[f"{last_title} 隨便挑"]
                hit = None if pd.isna(hit) else float(hit)
                base = None if pd.isna(base) else float(base)
                odds.append(
                    ui.odds_card(
                        name, int(row["次數"]), last_title, hit, base,
                        verdict(hit, base, int(row[f"{last_title} 已有結果"])),
                    )
                )
            st.html(ui.cards(odds))
            pct_cols = [c for c in summary.columns if c.endswith(("方向對", "隨便挑"))]
            ret_cols = [c for c in summary.columns if c.endswith("順向中位數")]
            st.dataframe(
                summary.style.format("{:.0f}%", subset=pct_cols, na_rep="—")
                .format("{:+.2f}%", subset=ret_cols, na_rep="—"),
                width="stretch",
                placeholder="—",
            )
            st.caption(
                (
                    f"依 LINE 通知的規則模擬:分數絕對值 ≥ {config.ALERT_MIN_SCORE}、標籤和上次不同、"
                    f"只在台灣 08:00–23:59 檢查"
                    + (f"、冷卻 {config.ALERT_COOLDOWN_HOURS} 小時" if config.ALERT_COOLDOWN_HOURS > 0 else "")
                    + "。"
                    if live_alerts
                    else f"{ui.ticker(bt_symbol)} 的 {timeframe} 訊號不會即時通知,"
                    f"這裡把分數絕對值 ≥ {config.ALERT_MIN_SCORE} 且標籤改變的那根當作一次訊號。"
                )
                + "「方向對」是做多之後漲、做空之後跌;「隨便挑」是同期間全部 K 棒之後往同方向走的比例;"
                "「順向中位數」是往訊號方向的漲跌,正的代表賺。"
            )

            section("各標籤出現之後的漲跌")
            stats = backtest.label_stats(hist, timeframe)
            st.dataframe(
                stats.style.format("{:+.2f}%", subset=[c for c in stats.columns if c.endswith("中位數")], na_rep="—")
                .format("{:.1f}%", subset=[c for c in stats.columns if c.endswith("上漲比例")], na_rep="—"),
                width="stretch",
                placeholder="—",
            )
            st.caption(
                "每一根 K 棒都算一次,連續多根同一標籤時樣本彼此重疊,次數會比獨立事件多。"
                "看法是和最後一列「全部 K 棒」比:做多標籤的上漲比例要明顯較高、做空標籤要明顯較低,"
                "才代表標籤對方向有幫助;差不多就代表和隨便挑一樣。"
            )

            with st.expander(f"每一次模擬{alert_kind}({len(simulated)} 次,新到舊)"):
                if simulated.empty:
                    st.caption("這段期間沒有。")
                else:
                    table = pd.DataFrame(
                        {
                            "時間": simulated["time"].dt.strftime("%Y-%m-%d %H:%M"),
                            "訊號": simulated["label"],
                            "分數": simulated["score"],
                            "收盤價": simulated["close"].map(formatting.format_price),
                        }
                    )
                    for bars, title in horizons:
                        signed = simulated[f"ret_{bars}"] * simulated["direction"] * 100
                        table[f"{title}(順向)"] = signed.map(
                            lambda v: "等結果" if pd.isna(v) else f"{v:+.2f}%"
                        )
                    st.dataframe(table.iloc[::-1].set_index("時間"), width="stretch")

            st.caption(
                "限制:期間只涵蓋最近一段行情,結果會隨行情改變;壓力支撐只用當時已收完的日線,"
                "Chandelier Exit 的狀態和起算點有關,與實盤(只抓 200 根)在少數 K 棒會不同;"
                "沒有扣手續費與滑價。過去的結果不代表之後也會這樣。"
            )
