"""儀表板的 HTML 片段。

只把 app.py 算好的數值排成畫面,不做訊號計算;顏色、字級、間距都在 style.css。
除了最下面的 picker,每個函式都只回傳字串,由 app.py 用 st.html 顯示。
"""

from html import escape
from itertools import groupby

import streamlit as st

import config
import formatting
import signals

# 標的的顯示名稱,沒列到的只顯示代號
SYMBOL_NAMES = {
    "BTC/USDT": "比特幣",
    "ETH/USDT": "以太幣",
    "MU/USDT:USDT": "美光科技",
    "QQQ/USDT:USDT": "納斯達克 100",
    "MRVL/USDT:USDT": "Marvell",
    "DRAM/USDT:USDT": "記憶體指數",
    "NVDA/USDT:USDT": "NVIDIA",
    "TSLA/USDT:USDT": "Tesla",
    "AAPL/USDT:USDT": "Apple",
    "GOOGL/USDT:USDT": "Alphabet",
    "COIN/USDT:USDT": "Coinbase",
    "SPCX/USDT:USDT": "OKX 合約",
}

# 訊號標籤 → style.css 的 class,2 是強烈、1 是一般
SIGNAL_CLASS = {
    "強烈做空": "short2",
    "偏空": "short1",
    "中性": "flat",
    "偏多": "long1",
    "強烈做多": "long2",
}

HIST_MAX = 4     # 多空分佈圖左右各畫到幾分,超過的併入最外側那一欄
SPARK_BARS = 48  # 迷你走勢圖的 K 棒根數


def ticker(symbol: str) -> str:
    """MU/USDT:USDT → MU。"""
    return symbol.partition("/")[0]


def tickers(symbols: list[str]) -> str:
    return "、".join(ticker(symbol) for symbol in symbols)


def signed(value: float, digits: int = 0) -> str:
    """帶正負號的數字。負號用和加號等寬的「−」,四捨五入後是 0 就不帶號。"""
    if round(value, digits) == 0:
        return f"{0:.{digits}f}"
    return f"{value:+,.{digits}f}".replace("-", "−")


def tone(value: float) -> str:
    """數值的正負 → 多空配色的 class。"""
    return "long" if value > 0 else "short" if value < 0 else "flat"


def tag(label: str) -> str:
    return f'<span class="tag {SIGNAL_CLASS[label]}">{escape(label)}</span>'


# ---------- 訊號頁:整體多空 ----------


def overall_verdict(scores: list[int]) -> str:
    """整體多空的一句話,只描述檔數,不預測。過半不夠,要到三分之二才算「多數」。"""
    for side, count in (
        ("偏多", sum(s > 0 for s in scores)),
        ("偏空", sum(s < 0 for s in scores)),
        ("中性", scores.count(0)),
    ):
        if count == len(scores):
            return f"全面{side}"
        if count >= len(scores) * 2 / 3:
            return f"多數{side}"
    return "多空分歧"


def overview(evaluations: dict, basis: str) -> str:
    """頁首左側:一句話結論、偏空/中性/偏多各幾檔、有哪些強烈訊號。"""
    scores = [ev["score"] for ev in evaluations.values()]
    counts = "".join(
        f'<span class="{name}"><b>{n}</b>{text}</span>'
        for name, text, n in (
            ("short", "偏空", sum(s < 0 for s in scores)),
            ("flat", "中性", scores.count(0)),
            ("long", "偏多", sum(s > 0 for s in scores)),
        )
    )
    strong = ""
    for label in ("強烈做空", "強烈做多"):
        names = "、".join(ticker(s) for s, ev in evaluations.items() if ev["label"] == label)
        if names:
            strong += f'<span class="strong">{tag(label)}{escape(names)}</span>'
    return (
        f'<div class="verdict"><h2>{overall_verdict(scores)}</h2><div class="counts">{counts}</div>'
        f'<p>{strong or "目前沒有強烈訊號"}</p><p class="fine">{escape(basis)}</p></div>'
    )


def histogram(evaluations: dict) -> str:
    """多空分佈:每個標的是一塊磚,依分數疊在橫軸上,點了會切換標的。"""
    columns = {score: [] for score in range(-HIST_MAX, HIST_MAX + 1)}
    for symbol, ev in evaluations.items():
        columns[max(-HIST_MAX, min(HIST_MAX, ev["score"]))].append((symbol, ev))

    html = ""
    for score, items in columns.items():
        bricks = "".join(
            f'<button type="button" class="brick {SIGNAL_CLASS[ev["label"]]}" data-symbol="{escape(symbol)}"'
            f' aria-label="{escape(ticker(symbol))} {ev["label"]} {signed(ev["score"])} 分">{escape(ticker(symbol))}</button>'
            for symbol, ev in items
        )
        edge = "≤" if score == -HIST_MAX else "≥" if score == HIST_MAX else ""
        html += (
            f'<div class="hist-col {tone(score)}"><div class="hist-stack">{bricks}</div>'
            f'<div class="hist-tick">{edge}{signed(score)}</div></div>'
        )
    # 軸下的標籤直接問計分模組,門檻改了這裡會跟著變
    labels = "".join(
        f'<span style="grid-column: span {len(list(group))}">{escape(label)}</span>'
        for label, group in groupby(columns, key=signals._label_for_score)
    )
    return f'<div class="hist">{html}</div><div class="hist-labels" aria-hidden="true">{labels}</div>'


# ---------- 訊號頁:標的清單 ----------


def sparkline(values: list[float]) -> str:
    low, high = min(values), max(values)
    span = (high - low) or 1
    points = " ".join(
        f"{i * 100 / (len(values) - 1):.1f},{30 - (v - low) / span * 28:.1f}" for i, v in enumerate(values)
    )
    return (
        '<svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none" aria-hidden="true">'
        f'<polyline points="{points}"/></svg>'
    )


def meter(score: int) -> str:
    """六格強度條:中線左邊是空方、右邊是多方,一格一分,最多各 3 格。"""
    cells = "".join(
        f'<i class="{"on" if (score <= step if step < 0 else score >= step) else ""}"></i>'
        for step in (-3, -2, -1, 1, 2, 3)
    )
    return f'<span class="meter {tone(score)}" aria-hidden="true">{cells}</span>'


def watch_item(symbol: str, ev: dict, closes: list[float], record: dict | None) -> str:
    """清單的一列。record 是這個標的過去通知的統計(alert_log.summarize),沒發過通知的為 None。"""
    change = live_change(ev)
    notified = symbol in config.ALERT_SYMBOLS + config.DIGEST_SYMBOLS
    bell = '<i class="bell" role="img" aria-label="會發 LINE 通知"></i>' if notified else ""
    hit = f'<small>通知命中 {record["hit"]:.0f}%</small>' if record and record["done"] else ""
    return (
        f'<button type="button" class="item" data-symbol="{escape(symbol)}">'
        f'<span class="id"><b>{escape(ticker(symbol))}{bell}</b><small>{escape(SYMBOL_NAMES.get(symbol, ""))}</small></span>'
        f"{sparkline(closes)}"
        f'<span class="px"><b>{formatting.format_price(ev["live_price"])}</b>'
        f'<small class="{tone(change)}">{signed(change, 2)}%</small></span>'
        f'<span class="sig"><span>{tag(ev["label"])}<b class="{tone(ev["score"])}">{signed(ev["score"])}</b></span>'
        f'{meter(ev["score"])}{hit}</span></button>'
    )


def watchlist(evaluations: dict, frames: dict, records: dict) -> str:
    items = "".join(
        watch_item(symbol, ev, frames[symbol]["close"].tail(SPARK_BARS).tolist(), records.get(symbol))
        for symbol, ev in evaluations.items()
    )
    about_hit = "「通知命中」是過去的 LINE 通知在 24 小時後方向對的比例,隨便挑大約會對一半。" if records else ""
    return (
        f'<div class="items">{items}</div>'
        '<p class="fine">漲跌幅是現價和最近一根已收盤 K 棒相比。'
        f'<i class="bell"></i> 會發 LINE 通知:{tickers(config.ALERT_SYMBOLS)} 訊號一變就發,'
        f"{tickers(config.DIGEST_SYMBOLS)} 每天早上整理成一則。{about_hit}</p>"
    )


# ---------- 訊號頁:單一標的 ----------


def live_change(ev: dict) -> float:
    """現價相對訊號所依據的已收盤 K 棒,漲跌幾 %(四捨五入到小數兩位)。"""
    return round((ev["live_price"] / ev["price"] - 1) * 100, 2)


def detail_head(symbol: str, ev: dict, record: dict | None) -> str:
    change = live_change(ev)
    past = ""
    if record and record["done"]:
        past = (
            f'<p class="fine">過去 {record["done"]} 次 LINE 通知,24 小時後方向對 {record["hit"]:.0f}%'
            f'(隨便挑 {record["base"]:.0f}%)</p>'
        )
    return (
        f'<div class="detail-head"><h2>{escape(ticker(symbol))}<small>{escape(SYMBOL_NAMES.get(symbol, ""))}</small></h2>'
        f'<div class="now"><b>{formatting.format_price(ev["live_price"])}</b>'
        f'<small class="{tone(change)}">{signed(change, 2)}%</small></div>'
        f'<div class="call">{tag(ev["label"])}{signed(ev["score"])} 分</div>{past}</div>'
    )


def rsi_gauge(rsi: float) -> str:
    """0–100 刻度條,兩端較亮的段落是超賣與超買區。"""
    return (
        f'<span class="gauge" style="--v:{rsi:.1f}; --lo:{config.RSI_OVERSOLD}; --hi:{config.RSI_OVERBOUGHT}"'
        ' aria-hidden="true"><i></i></span>'
    )


def notes(title: str, items: list[str], empty: str = "") -> str:
    """一欄條列。items 是已經組好的 HTML,含外來文字時由呼叫端先跳脫。"""
    body = f"<ul>{''.join(f'<li>{item}</li>' for item in items)}</ul>" if items else f"<p>{escape(empty)}</p>"
    return f'<div class="notes"><h4>{escape(title)}</h4>{body}</div>'


def condition_notes(ev: dict, status: dict) -> str:
    """三欄:這次的觸發條件、最近觸發仍成立、接近但還沒觸發。"""
    mark = {1: '<i class="dir long">▲</i>', -1: '<i class="dir short">▼</i>'}
    recent = [
        f"{mark[item['direction']]}{escape(item['name'])}"
        f"<small>{item['bars_ago']} 根前({item['time']:%m-%d %H:%M})觸發</small>"
        f"<small>{formatting.format_price(item['trigger_price'])} → {formatting.format_price(ev['price'])}"
        f"({signed(item['change_pct'], 2)}%)</small>"
        for item in status["recent"]
    ]
    near = [f"{mark[item['direction']]}{escape(item['text'])}" for item in status["near"]]
    return (
        '<div class="notes-row">'
        + notes(f"觸發條件:為什麼是{ev['label']}", [escape(reason) for reason in ev["reasons"]])
        + notes(
            f"最近觸發、仍成立(近 {config.CONDITION_LOOKBACK} 根)", recent,
            "沒有。觸發後仍成立的事件才會列出,中途失效的不列。",
        )
        + notes("接近、但還沒觸發", near, "沒有。")
        + "</div>"
    )


# ---------- 數字卡與比較卡 ----------


def kpi(label: str, value: str, note: str = "", color: str = "", unit: str = "", extra: str = "") -> str:
    """一格數字。extra 是已經組好的 HTML,放在數字與說明之間。"""
    return (
        f'<div class="kpi"><span>{escape(label)}</span>'
        f'<b class="{color}">{escape(value)}{f"<em>{escape(unit)}</em>" if unit else ""}</b>'
        f'{extra}{f"<small>{escape(note)}</small>" if note else ""}</div>'
    )


def kpis(items: list[str], big: bool = False) -> str:
    return f'<div class="kpis{" big" if big else ""}"><div>{"".join(items)}</div></div>'


def cards(items: list[str]) -> str:
    return f'<div class="cards">{"".join(items)}</div>'


def book_card(name: str, rule: str, stats: dict, holding: int) -> str:
    """規則比較的一張卡,stats 來自 auto_trader.summarize()。"""
    facts = (
        ("已平倉", f"{stats['count']} 筆"),
        ("勝率", "—" if stats["win_rate"] is None else f"{stats['win_rate']:.0%}"),
        ("平均每筆", "—" if stats["avg"] is None else signed(stats["avg"], 2)),
        ("持倉中", f"{holding} 筆"),
    )
    return (
        f'<div class="card"><h4>{escape(name)}<small>{escape(rule)}</small></h4>'
        f'<p class="figure"><b class="{tone(round(stats["total"], 2))}">{signed(stats["total"], 2)}</b> USDT 已實現損益</p>'
        f'<dl>{"".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in facts)}</dl></div>'
    )


def odds_bar(hit: float | None, base: float | None) -> str:
    """方向對的比例(長條)對照隨便挑的比例(直線)。"""
    if hit is None or base is None:
        return ""
    return f'<span class="odds" style="--hit:{hit:.1f}; --base:{base:.1f}" aria-hidden="true"><i></i></span>'


def odds_card(name: str, count: int, horizon: str, hit: float | None, base: float | None, verdict: str) -> str:
    return (
        f'<div class="card"><h4>{escape(name)}<small>{count} 次</small></h4>'
        f'<p class="figure"><b>{"—" if hit is None else f"{hit:.0f}%"}</b> {escape(horizon)}方向對</p>{odds_bar(hit, base)}'
        f'<p class="against">隨便挑一根往同方向:{"—" if base is None else f"{base:.0f}%"}</p>'
        f"<p>{escape(verdict)}</p></div>"
    )


def record_rows(records: dict) -> str:
    """通知成績單:每個標的一列,方向對的比例對照隨便挑。records 是 {標的: alert_log.summarize 的結果}。"""
    rows = "".join(
        f'<div class="record"><span class="id"><b>{escape(ticker(symbol))}</b>'
        f'<small>{escape(SYMBOL_NAMES.get(symbol, ""))}</small></span><b>{record["hit"]:.0f}%</b>'
        f'{odds_bar(record["hit"], record["base"])}<small>{record["done"]} 次,隨便挑 {record["base"]:.0f}%</small></div>'
        for symbol, record in records.items()
        if record["done"]
    )
    return f'<div class="records">{rows}<p class="fine against">隨便挑</p></div>'


# ---------- 可以點的標的 ----------

# 內容是上面 histogram() / watchlist() 產生的 HTML,帶 data-symbol 的按鈕被點時把標的回傳給 Python。
# 手機上圖表排在清單下面,點完如果圖表還在畫面外就捲過去,不然會看不出有反應。
_PICKER_JS = """
export default function ({ data, parentElement, setTriggerValue }) {
  const root = parentElement.querySelector(".picker");
  if (root.shownHtml !== data.html) {
    root.innerHTML = data.html;
    root.shownHtml = data.html;
  }
  for (const button of root.querySelectorAll("[data-symbol]")) {
    button.setAttribute("aria-pressed", String(button.dataset.symbol === data.selected));
    button.onclick = () => {
      setTriggerValue("picked", button.dataset.symbol);
      const panel = document.querySelector(".st-key-detail");
      if (panel && panel.getBoundingClientRect().top > innerHeight * 0.7) {
        const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
        panel.scrollIntoView({ behavior: calm ? "auto" : "smooth" });
      }
    };
  }
}
"""

picker = st.components.v2.component(
    "symbol_picker", html='<div class="picker"></div>', js=_PICKER_JS, isolate_styles=False
)
