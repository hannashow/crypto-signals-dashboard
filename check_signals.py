"""定時檢查訊號並發送 LINE 通知(供 GitHub Actions 排程執行)。

加密貨幣(config.ALERT_SYMBOLS)每小時檢查一次,用 .alert_state.json 記住上次
已通知的訊號,只在訊號改變時才推播,避免重複通知並節省 LINE 每月免費額度。
股票(config.DIGEST_SYMBOLS)不即時通知,每天早上整理成一則早報。
每次送出的強烈訊號都記進通知成績單(alert_log.py)。
"""

import json
import os
from pathlib import Path

import pandas as pd

import alert_log
import auto_trader
import config
import data_fetcher
import formatting
import indicators
import levels
import notifier
import signals
import us_market

STATE_FILE = Path(".alert_state.json")


def load_state() -> dict:
    """讀取狀態檔,缺少的部分補空值。

    active     {標的: 標籤} 目前達門檻的標籤,用來判斷訊號是否改變(未達門檻即移除)
    last_alert {標的: {label, time}} 最近一次實際送出的通知,未達門檻也保留,供冷卻時間判斷
    digest     {date, labels: {標的: 標籤}} 最近一次股票早報的日期,以及當時各標的的標籤

    舊版狀態檔只有 {標的: 標籤} 一層,讀到時視為 active。
    """
    state = {"active": {}, "last_alert": {}, "digest": {"date": None, "labels": {}}}
    if not STATE_FILE.exists():
        return state
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return state
    return state | (data if "active" in data else {"active": data})


def save_state(state: dict) -> None:
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def in_cooldown(last: dict | None, label: str, candle_time: pd.Timestamp) -> bool:
    """同一標籤在冷卻時間內已通知過則回傳 True。反方向的標籤不受限制。

    以 K 棒時間而非執行當下的時間比較:排程延遲 20–30 分鐘時,
    冷卻邊界仍落在固定的 K 棒上,與回溯模擬的結果一致。
    """
    if config.ALERT_COOLDOWN_HOURS <= 0:
        return False   # 0 表示關閉冷卻
    if not last or last.get("label") != label:
        return False
    elapsed = candle_time - pd.Timestamp(last["time"])
    return elapsed < pd.Timedelta(hours=config.ALERT_COOLDOWN_HOURS)


def signal_icon(score: int) -> str:
    return "🟢" if score > 0 else "🔴" if score < 0 else "⚪"


def format_zone_lines(zones: list, price: float) -> list[str]:
    """把下方最近的支撐、上方最近的壓力各寫成一行,附距收盤價的百分比。

    和儀表板 K 線圖畫的是同一組區間(levels.nearest_pair),
    收到通知後打開圖表看到的位置會一致。
    """
    support, resistance = levels.nearest_pair(zones, price)

    def describe(zone, kind: str) -> str:
        if zone is None:
            return f"　{kind} —"
        band = f"{formatting.format_price(zone.low)}~{formatting.format_price(zone.high)}"
        pct = (zone.center - price) / price * 100
        return f"　{kind} {band}({pct:+.1f}%,測試 {zone.touches} 次)"

    return [describe(resistance, "壓力"), describe(support, "支撐")]


def format_details(ev: dict, zones: list) -> list[str]:
    """強烈訊號才附的內容:支撐壓力與判斷理由。"""
    return format_zone_lines(zones, ev["price"]) + [f"　· {reason}" for reason in ev["reasons"]]


def alert_section(alerts: list[tuple[str, dict, list]]) -> str:
    """即時通知的段落,每個標的之間空一行。"""
    blocks = [f"📊 Market Signal Radar({config.TIMEFRAME})"]
    for symbol, ev, zones in alerts:
        blocks.append(
            "\n".join(
                [
                    f"{signal_icon(ev['score'])} {symbol} — {ev['label']}(分數 {ev['score']})",
                    f"　收盤 {formatting.format_price(ev['price'])}｜RSI {ev['rsi']:.1f}",
                    *format_details(ev, zones),
                ]
            )
        )
    return "\n\n".join(blocks)


def footer(candle_time: pd.Timestamp, has_zones: bool) -> str:
    lines = []
    if has_zones:
        # 支撐壓力取自日線,與訊號時框不同,註明以免誤會
        lines.append(
            f"支撐壓力為日線區間,% 為距收盤價;— 表示 {config.SR_MAX_DISTANCE_PCT:g}% 內沒有明顯區間"
        )
    # 標明訊號基準,避免收到通知後看到即時價不同而困惑
    closed_at = candle_time + pd.Timedelta(config.TIMEFRAME)
    lines.append(f"依據 {closed_at:%m-%d %H:%M} 收盤的 {config.TIMEFRAME} K 棒(台灣時間)")
    lines.append("僅供參考,非投資建議")
    return "\n".join(lines)


# ---------- 股票早報 ----------


def digest_due(last_date: str | None, now: pd.Timestamp) -> bool:
    """該不該發股票早報:在發送時段內、今天還沒發過、昨晚美股有開盤。"""
    in_time = config.DIGEST_TIME <= f"{now:%H:%M}" < config.DIGEST_DEADLINE
    return in_time and last_date != f"{now:%Y-%m-%d}" and us_market.traded_last_night(now)


def digest_wait(now: pd.Timestamp | None = None) -> str:
    """一小時內要發股票早報的話,回傳發送時間(HH:MM),否則回空字串。

    給 workflow 用:早報的時間對不上每小時的排程,由它等到那時再執行一次。
    """
    now = now or pd.Timestamp.now(tz=config.DISPLAY_TIMEZONE)
    send_at = pd.Timestamp(f"{now:%Y-%m-%d} {config.DIGEST_TIME}", tz=now.tz)
    soon = now < send_at <= now + pd.Timedelta(hours=1)
    return config.DIGEST_TIME if soon and us_market.traded_last_night(now) else ""


def overnight_change(df: pd.DataFrame, now: pd.Timestamp) -> float:
    """昨晚美股收盤時的價格,和前一個交易日收盤時相比漲跌幾 %。"""
    prices = alert_log.closed_prices(df)
    close = us_market.last_close(now)
    previous = us_market.last_close(close - pd.Timedelta(hours=1))
    return (prices.asof(close) / prices.asof(previous) - 1) * 100


def digest_section(
    stocks: dict[str, tuple[pd.DataFrame, dict, list]], last_labels: dict[str, str], now: pd.Timestamp
) -> str:
    """早報的段落:每檔列出訊號、昨晚漲跌與現價。

    stocks       {標的: (K 線, signals.evaluate 的結果, 支撐壓力)},抓取失敗的不在其中
    last_labels  上一則早報的標籤,和這次不同時附在後面
    """
    blocks = [f"🌅 股票早報({now:%m-%d})"]
    for symbol in config.DIGEST_SYMBOLS:
        name = symbol.partition("/")[0]
        if symbol not in stocks:
            blocks.append(f"⚠️ {name} — 抓取失敗,這次沒有資料")
            continue
        df, ev, zones = stocks[symbol]
        last = last_labels.get(symbol, ev["label"])
        changed = f",上次{last}" if last != ev["label"] else ""
        lines = [
            f"{signal_icon(ev['score'])} {name} — {ev['label']}(分數 {ev['score']}){changed}",
            f"　昨晚 {overnight_change(df, now):+.1f}%｜現價 {formatting.format_price(ev['live_price'])}｜RSI {ev['rsi']:.1f}",
        ]
        if abs(ev["score"]) >= config.ALERT_MIN_SCORE:
            lines += format_details(ev, zones)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


# ---------- 主流程 ----------


def update_alert_log(evaluations: dict[str, tuple[pd.DataFrame, dict]], sent: list[tuple[str, dict]]) -> None:
    """更新通知成績單。只是紀錄,出錯不能影響通知與自動交易。"""
    try:
        alert_log.update({symbol: df for symbol, (df, _) in evaluations.items()}, sent)
    except Exception as exc:
        print(f"通知成績單更新失敗(不影響通知):{exc}")


def main(now: pd.Timestamp | None = None) -> None:
    now = now or pd.Timestamp.now(tz=config.DISPLAY_TIMEZONE)
    state = load_state()
    active: dict[str, str] = state["active"]
    last_alert: dict[str, dict] = state["last_alert"]
    digest: dict = state["digest"]
    new_active: dict[str, str] = {}
    alerts: list[tuple[str, dict, list]] = []
    send_digest = digest_due(digest["date"], now)
    stocks: dict[str, tuple[pd.DataFrame, dict, list]] = {}   # 早報要列的標的,不發早報時為空
    dry_run = os.environ.get("DRY_RUN") == "1"

    # 只檢查會通知或自動交易的標的,其餘標的僅在儀表板顯示,不必在此耗用 API 呼叫
    watch = list(dict.fromkeys(config.ALERT_SYMBOLS + config.DIGEST_SYMBOLS + config.TRADE_SYMBOLS))
    evaluations: dict[str, tuple[pd.DataFrame, dict]] = {}
    breakout_evaluations: dict[str, tuple[pd.DataFrame, dict]] = {}
    results = data_fetcher.fetch_all(watch)
    for symbol, result in results.items():
        if isinstance(result, Exception):
            print(f"{symbol} 抓取失敗:{result}")
            # 抓取失敗時保留舊狀態,避免下次誤判為「訊號改變」
            if symbol in active:
                new_active[symbol] = active[symbol]
            continue

        df = indicators.add_indicators(result)
        zones = levels.fetch_zones(symbol, df["close"].iloc[-2])
        ev = signals.evaluate(df, symbol, zones)
        print(f"{symbol} {ev['label']}(分數 {ev['score']})")
        evaluations[symbol] = (df, ev)
        if symbol in config.TRADE_SYMBOLS:
            # 並行模擬用的分數,只交給 auto_trader;出錯不能影響通知與主帳
            try:
                breakout_ev = signals.evaluate(df, symbol, zones, breakout_bars=config.BREAKOUT_BARS)
                breakout_evaluations[symbol] = (df, breakout_ev)
            except Exception as exc:
                print(f"　{symbol} 突破規則計分失敗(不影響主帳):{exc}")

        if send_digest and symbol in config.DIGEST_SYMBOLS:
            stocks[symbol] = (df, ev, zones)
        if symbol not in config.ALERT_SYMBOLS:
            continue
        if abs(ev["score"]) >= config.ALERT_MIN_SCORE:
            # 冷卻中被擋下的訊號同樣記入 active:之後只要分數持續達門檻
            # 就不算「改變」,冷卻結束也不會補發。需先跌破門檻再回來才會再通知。
            new_active[symbol] = ev["label"]
            if active.get(symbol) != ev["label"]:
                if in_cooldown(last_alert.get(symbol), ev["label"], ev["candle_time"]):
                    print(f"　{symbol} 在 {config.ALERT_COOLDOWN_HOURS} 小時冷卻內已通知過「{ev['label']}」,略過")
                else:
                    alerts.append((symbol, ev, zones))
        # 未達門檻的標的不寫入 active,等於清除記錄,
        # 之後若再次觸發同樣訊號,冷卻結束後仍會通知

    new_last_alert = dict(last_alert)
    for symbol, ev, _ in alerts:
        new_last_alert[symbol] = {"label": ev["label"], "time": ev["candle_time"].isoformat()}
    if stocks:
        labels = {symbol: ev["label"] for symbol, (_, ev, _) in stocks.items()}
        digest = {"date": f"{now:%Y-%m-%d}", "labels": digest["labels"] | labels}
    new_state = {"active": new_active, "last_alert": new_last_alert, "digest": digest}

    # 自動交易出錯不能拖垮訊號通知,錯誤只附在本來就要送出的訊息裡,
    # 不單獨推播 —— 持續性錯誤每小時發一則會很快耗盡 LINE 額度
    quiet = config.is_quiet_hour(now.hour)
    trade_error = None
    try:
        trade_text = auto_trader.run(
            evaluations, dry_run=dry_run, quiet=quiet, now=now,
            breakout_evaluations=breakout_evaluations,
        )
    except Exception as exc:
        trade_text = None
        trade_error = f"⚠️ 自動交易執行失敗:{exc}"
        print(trade_error)
    if trade_text:
        print(trade_text)

    if quiet:
        # 訊號通知狀態刻意不寫入:早上第一次執行時與入夜前的狀態比較,
        # 夜間變化的訊號屆時若仍成立就會通知,和以前夜間不排程時的行為相同
        if not dry_run:
            update_alert_log(evaluations, [])
        print("夜間靜音:不發送通知,訊號通知狀態不變(夜間交易已暫存,早上一併通知)")
        return

    if not alerts and not stocks and not trade_text:
        if dry_run:
            print("(DRY_RUN 模式,不寫入狀態)")
        else:
            save_state(new_state)
            update_alert_log(evaluations, [])
        print("沒有新的訊號變化,不發送通知")
        return

    # 成績單只記強烈訊號:即時通知都是,早報只取達門檻的
    strong = [(symbol, ev) for symbol, ev, _ in alerts] + [
        (symbol, ev) for symbol, (_, ev, _) in stocks.items() if abs(ev["score"]) >= config.ALERT_MIN_SCORE
    ]

    # 訊號通知、股票早報與交易事件同時發生時合併成一則訊息,節省 LINE 額度
    parts = []
    if alerts:
        parts.append(alert_section(alerts))
    if stocks:
        parts.append(digest_section(stocks, state["digest"]["labels"], now))
    if parts:
        # 所有標的的 K 棒時間一致,取任一筆標示即可
        candle_time = next(iter(evaluations.values()))[1]["candle_time"]
        parts.append(footer(candle_time, has_zones=bool(strong)))
    if trade_text:
        parts.append(trade_text)
    if trade_error:
        parts.append(trade_error)
    message = "\n\n".join(parts)
    print("發送通知:")
    print(message)

    if dry_run:
        print("(DRY_RUN 模式,略過實際發送,不寫入狀態)")
        return

    # 必須先送出成功才寫入狀態。若順序顛倒,發送失敗時(LINE 額度用罄、
    # 憑證過期、網路中斷)訊號已被記為「已通知」,下次執行會因為狀態沒變
    # 而跳過,該則通知就永遠遺失了。
    notifier.send_line_message(message)
    save_state(new_state)
    if trade_text:
        auto_trader.ack_pending()   # 夜間暫存同理:送出成功才清除
    print("LINE 通知已發送")
    update_alert_log(evaluations, strong)


if __name__ == "__main__":
    main()
