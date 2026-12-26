"""訊號對答案:用過去的 K 線逐根重算分數,統計分數出現之後價格怎麼走。

分數與實際使用的 signals.evaluate() 完全相同(逐根呼叫,而不是另寫一套
向量化版本),規則改了這裡自動跟著改,不會出現回測與實盤分歧。

回答兩個問題:
1. 各標籤(強烈做多 ... 強烈做空)出現之後,漲跌和「全部 K 棒」比有沒有差別
2. 依通知規則模擬會發出的通知,事後方向對了幾次,和隨便挑一根比如何
"""

import pandas as pd

import config
import data_fetcher
import indicators
import levels
import signals

LABEL_ORDER = ["強烈做多", "偏多", "中性", "偏空", "強烈做空"]
BAR_LENGTH = {"1h": pd.Timedelta(hours=1), "4h": pd.Timedelta(hours=4), "1d": pd.Timedelta(days=1)}


def score_history(symbol: str, timeframe: str) -> pd.DataFrame:
    """抓歷史 K 線並逐根計算分數,回傳每根已收盤 K 棒的時間、收盤價、分數與標籤。

    壓力支撐只用「該根收盤時已經收完」的日線計算,避免用到當時還不知道的價格。
    (實盤的 fetch_zones 會含當天未收盤的日線,兩者在當天內略有差異。)
    """
    raw = data_fetcher.fetch_history(symbol, timeframe, config.BACKTEST_BARS[timeframe])
    df = indicators.add_indicators(raw, timeframe)
    daily = (
        raw if timeframe == "1d"
        else data_fetcher.fetch_history(symbol, "1d", config.BACKTEST_DAILY_BARS)
    )
    daily_close = pd.DatetimeIndex(daily["timestamp"] + BAR_LENGTH["1d"])
    step = BAR_LENGTH[timeframe]
    min_daily = 2 * config.SR_PIVOT_WINDOW + 1

    rows = []
    # 最後一根可能尚未收盤,evaluate() 需要它當作「未收盤的那根」,所以算到倒數第二根
    for i in range(config.BACKTEST_WARMUP, len(df) - 1):
        close_time = df["timestamp"].iloc[i] + step
        n_closed = int(daily_close.searchsorted(close_time, side="right"))
        recent_daily = daily.iloc[max(0, n_closed - config.SR_LOOKBACK):n_closed]
        price = float(df["close"].iloc[i])
        zones = levels.find_zones(recent_daily, price) if len(recent_daily) >= min_daily else []
        ev = signals.evaluate(df.iloc[: i + 2], symbol, zones)
        rows.append(
            {
                "time": df["timestamp"].iloc[i],
                "close_time": close_time,
                "close": price,
                "score": ev["score"],
                "label": ev["label"],
            }
        )
    hist = pd.DataFrame(rows)
    for bars, _ in config.BACKTEST_HORIZONS[timeframe]:
        hist[f"ret_{bars}"] = hist["close"].shift(-bars) / hist["close"] - 1
    return hist


def _dist(returns: pd.Series) -> dict:
    r = returns.dropna()
    if r.empty:
        return {"n": 0}
    return {
        "n": len(r),
        "median": r.median(),
        "up": (r > 0).mean(),
        "q25": r.quantile(0.25),
        "q75": r.quantile(0.75),
    }


def label_stats(hist: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """各標籤出現的那根 K 棒,之後 N 根的漲跌分布;最後一列是全部 K 棒當對照。

    連續多根同一標籤時每一根都算一次,樣本彼此重疊,次數會比「獨立事件」多。
    """
    rows = []
    groups = [(label, hist[hist["label"] == label]) for label in LABEL_ORDER]
    groups.append(("全部 K 棒(對照)", hist))
    for name, part in groups:
        row = {"標籤": name, "次數": len(part)}
        for bars, title in config.BACKTEST_HORIZONS[timeframe]:
            d = _dist(part[f"ret_{bars}"])
            if d["n"] == 0:
                row[f"{title} 中位數"] = None
                row[f"{title} 上漲比例"] = None
                row[f"{title} 一半落在"] = "—"
            else:
                row[f"{title} 中位數"] = d["median"] * 100
                row[f"{title} 上漲比例"] = d["up"] * 100
                row[f"{title} 一半落在"] = f"{d['q25'] * 100:+.2f}% ~ {d['q75'] * 100:+.2f}%"
        rows.append(row)
    return pd.DataFrame(rows).set_index("標籤")


def has_live_alerts(symbol: str, timeframe: str) -> bool:
    """這個標的在這個時框,是不是訊號一有變化就會發 LINE。"""
    return timeframe == config.TIMEFRAME and symbol in config.ALERT_SYMBOLS


def simulate_alerts(hist: pd.DataFrame, symbol: str, timeframe: str) -> pd.DataFrame:
    """依 check_signals.py 的即時通知規則,找出這段期間會發出的通知。

    規則與 check_signals.py 相同:分數絕對值達 ALERT_MIN_SCORE、標籤和上次檢查
    不同、不在冷卻內,而且只在台灣 08:00–23:59 檢查。
    沒有即時通知的標的與時框不受時段限制,每根都檢查。
    """
    checked_hours = has_live_alerts(symbol, timeframe)
    cooldown = pd.Timedelta(hours=config.ALERT_COOLDOWN_HOURS)
    active = None
    last_sent = None  # (標籤, K 棒時間)
    picked = []
    for idx, row in hist.iterrows():
        if checked_hours and not (8 <= row["close_time"].hour <= 23):
            continue  # 夜間不執行,狀態維持不變
        if abs(row["score"]) < config.ALERT_MIN_SCORE:
            active = None
            continue
        if row["label"] != active:
            blocked = (
                config.ALERT_COOLDOWN_HOURS > 0
                and last_sent is not None
                and last_sent[0] == row["label"]
                and row["time"] - last_sent[1] < cooldown
            )
            if not blocked:
                picked.append(idx)
                last_sent = (row["label"], row["time"])
        active = row["label"]

    alerts = hist.loc[picked].copy()
    alerts["direction"] = alerts["score"].apply(lambda s: 1 if s > 0 else -1)
    return alerts


def alert_summary(alerts: pd.DataFrame, hist: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """模擬通知的方向對了幾次,旁邊是「隨便挑一根、往同方向」的對照。

    對照的算法:全部 K 棒裡,之後往做多(或做空)方向走的比例。通知若沒有
    比這個比例高,代表方向判斷沒有比隨便挑好。
    """
    rows = []
    for direction, name in [(1, "做多通知"), (-1, "做空通知")]:
        part = alerts[alerts["direction"] == direction]
        row = {"類別": name, "次數": len(part)}
        for bars, title in config.BACKTEST_HORIZONS[timeframe]:
            col = f"ret_{bars}"
            done = part[col].dropna()
            base = hist[col].dropna()
            row[f"{title} 已有結果"] = len(done)
            row[f"{title} 方向對"] = ((done * direction) > 0).mean() * 100 if len(done) else None
            row[f"{title} 隨便挑"] = ((base * direction) > 0).mean() * 100 if len(base) else None
            row[f"{title} 順向中位數"] = (done * direction).median() * 100 if len(done) else None
        rows.append(row)
    return pd.DataFrame(rows).set_index("類別")
