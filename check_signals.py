"""定時檢查訊號並在有變化時發送 LINE 通知(供 GitHub Actions 排程執行)。

因為 4 小時 K 線的訊號在同一根 K 棒內不會變,而排程是每小時執行,
所以用 .alert_state.json 記住上次已通知的訊號,只在訊號改變時才推播,
避免重複通知並節省 LINE 每月免費額度。
"""

import json
import os
from pathlib import Path

import pandas as pd

import auto_trader
import config
import data_fetcher
import formatting
import indicators
import levels
import notifier
import signals

STATE_FILE = Path(".alert_state.json")


def load_state() -> dict:
    """讀取狀態檔,回傳 {"active": {標的: 標籤}, "last_alert": {標的: {label, time}}}。

    active     目前達門檻的標籤,用來判斷訊號是否改變(未達門檻即移除)
    last_alert 最近一次實際送出的通知,未達門檻也保留,供冷卻時間判斷

    舊版狀態檔只有 {標的: 標籤} 一層,讀到時視為 active,last_alert 為空。
    """
    if not STATE_FILE.exists():
        return {"active": {}, "last_alert": {}}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"active": {}, "last_alert": {}}
    if "active" not in data:
        return {"active": data, "last_alert": {}}
    data.setdefault("last_alert", {})
    return data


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


def build_message(alerts: list[tuple[str, dict, list]]) -> str:
    lines = [f"📊 Market Signal Radar({config.TIMEFRAME})", ""]
    for symbol, ev, zones in alerts:
        arrow = "🟢" if ev["score"] > 0 else "🔴"
        lines.append(f"{arrow} {symbol} — {ev['label']}(分數 {ev['score']})")
        lines.append(f"　收盤 {formatting.format_price(ev['price'])}｜RSI {ev['rsi']:.1f}")
        lines.extend(format_zone_lines(zones, ev["price"]))
        for reason in ev["reasons"]:
            lines.append(f"　· {reason}")
        lines.append("")
    # 標明訊號基準,避免收到通知後看到即時價不同而困惑
    candle_time = alerts[0][1]["candle_time"]
    # 支撐壓力取自日線,與訊號時框不同,註明以免誤會
    lines.append(
        f"支撐壓力為日線區間,% 為距收盤價;— 表示 {config.SR_MAX_DISTANCE_PCT:g}% 內沒有明顯區間"
    )
    lines.append(f"依據 {candle_time:%m-%d %H:%M} 收盤 K 棒(台灣時間)")
    lines.append("僅供參考,非投資建議")
    return "\n".join(lines)


def main() -> None:
    state = load_state()
    active: dict[str, str] = state["active"]
    last_alert: dict[str, dict] = state["last_alert"]
    new_active: dict[str, str] = {}
    alerts: list[tuple[str, dict, list]] = []
    dry_run = os.environ.get("DRY_RUN") == "1"

    # 只檢查會通知或自動交易的標的,其餘標的僅在儀表板顯示,不必在此耗用 API 呼叫
    watch = list(dict.fromkeys(config.ALERT_SYMBOLS + config.TRADE_SYMBOLS))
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
    new_state = {"active": new_active, "last_alert": new_last_alert}

    # 自動交易出錯不能拖垮訊號通知,錯誤只附在本來就要送出的訊息裡,
    # 不單獨推播 —— 持續性錯誤每小時發一則會很快耗盡 LINE 額度
    now = pd.Timestamp.now(tz=config.DISPLAY_TIMEZONE)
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
        print("夜間靜音:不發送通知,訊號通知狀態不變(夜間交易已暫存,早上一併通知)")
        return

    if not alerts and not trade_text:
        if dry_run:
            print("(DRY_RUN 模式,不寫入狀態)")
        else:
            save_state(new_state)
        print("沒有新的訊號變化,不發送通知")
        return

    # 訊號通知與交易事件同時發生時合併成一則訊息,節省 LINE 額度
    parts = []
    if alerts:
        parts.append(build_message(alerts))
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


if __name__ == "__main__":
    main()
