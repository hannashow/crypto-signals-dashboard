"""通知成績單:記下每一次實際發出的 LINE 通知,之後補上 4 小時、24 小時後的價格。

紀錄是 trade-log 分支上的 alert_log.json:排程執行前先取回,有變動才推回去,
儀表板的「通知成績單」分頁直接讀那一份。只記「強烈做多/做空」的通知,
股票早報裡的其他標籤只是列出狀態,不算。

檔案內容:
  alerts  每次通知一筆。time 是訊號那根 K 棒的收盤時間,price 是它的收盤價,
          after 是 N 小時後的收盤價,時間還沒到的為 null
  base    「隨便挑」的對照,各標的 N 小時後 [上漲, 下跌, 全部] 的 K 棒根數,
          until 是算到哪一根(收盤時間)
"""

import json
from pathlib import Path

import pandas as pd

import config
import data_fetcher

LOG_FILE = Path("alert_log.json")
# 從 GitHub 執行紀錄整理出來的舊通知(2026-09-27 起),分支上還沒有紀錄檔時從這裡接下去
SEED_FILE = Path(__file__).with_name("alert_log_seed.json")

HOURS = (4, 24)   # 看通知後幾小時的價格
BAR = pd.Timedelta(config.TIMEFRAME)


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def closed_prices(df: pd.DataFrame) -> pd.Series:
    """已收盤 K 棒的收盤價,以收盤時間為索引(K 線本身標的是開始時間)。"""
    closed = df.iloc[:-1]
    return pd.Series(closed["close"].to_numpy(), index=pd.DatetimeIndex(closed["timestamp"] + BAR))


# ---------- 排程:記錄通知、補上結果 ----------


def update(frames: dict[str, pd.DataFrame], sent: list[tuple[str, dict]]) -> None:
    """記下這次送出的通知,並補上舊通知到期的結果。有變動才寫檔。

    frames  {標的: 這次抓到的 K 線}
    sent    這次已送出的強烈訊號,[(標的, signals.evaluate 的結果), ...]
    """
    if not LOG_FILE.exists():
        # 分支讀取失敗時不建新檔,否則會用空的紀錄蓋掉舊的
        print("沒有取回通知紀錄,這次不更新成績單")
        return
    log = load(LOG_FILE)
    log["alerts"] += [new_entry(symbol, ev) for symbol, ev in sent]
    closes = {symbol: closed_prices(df) for symbol, df in frames.items()}
    filled = sum(fill_results(log["alerts"], symbol, prices) for symbol, prices in closes.items())
    if not sent and not filled:
        return   # 對照組每小時都會多一根,不為了它另外寫檔,分支才不會每小時多一個 commit
    for symbol, prices in closes.items():
        extend_base(log["base"], symbol, prices)
    LOG_FILE.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"通知成績單:新增 {len(sent)} 筆通知,補上 {filled} 個結果")


def new_entry(symbol: str, ev: dict) -> dict:
    return {
        "time": (ev["candle_time"] + BAR).isoformat(),
        "symbol": symbol,
        "score": int(ev["score"]),
        "price": float(ev["price"]),
        "after": {str(hours): None for hours in HOURS},
    }


def fill_results(alerts: list[dict], symbol: str, prices: pd.Series) -> int:
    """替這個標的已到期的通知補上當時的價格,回傳補了幾個。"""
    due = []
    for entry in alerts:
        if entry["symbol"] != symbol:
            continue
        for hours, price in entry["after"].items():
            when = pd.Timestamp(entry["time"]) + pd.Timedelta(hours=int(hours))
            if price is None and when <= prices.index[-1]:
                due.append((entry, hours, when))
    if not due:
        return 0

    oldest = min(when for *_, when in due)
    if oldest < prices.index[0]:
        # 排程停過好幾天,這次抓到的 K 線不夠長,往回多抓一段
        bars = int((prices.index[0] - oldest) / BAR) + len(prices) + 2
        history = closed_prices(data_fetcher.fetch_history(symbol, config.TIMEFRAME, bars))
        prices = prices.combine_first(history)
    for entry, hours, when in due:
        entry["after"][hours] = float(prices.asof(when))
    return len(due)


def extend_base(base: dict, symbol: str, prices: pd.Series) -> None:
    """把還沒算過、而且每個時間點都已有結果的 K 棒加進「隨便挑」的對照。"""
    counts = base.setdefault(symbol, {"until": None, **{str(hours): [0, 0, 0] for hours in HOURS}})
    ready = prices.index[: -max(HOURS)]
    if counts["until"]:
        ready = ready[ready > pd.Timestamp(counts["until"])]
    if ready.empty:
        return
    for hours in HOURS:
        change = (prices.shift(-hours) - prices)[ready]
        new = (change > 0).sum(), (change < 0).sum(), len(change)
        counts[str(hours)] = [old + int(n) for old, n in zip(counts[str(hours)], new)]
    counts["until"] = ready[-1].isoformat()


# ---------- 儀表板:統計 ----------


def to_frame(log: dict) -> pd.DataFrame:
    """每次通知一列。change_N 是 N 小時後的漲跌 %(等結果的為 NaN),
    base_N 是同標的隨便挑一個時間、往同方向走的比例 %。"""
    rows = []
    for entry in log["alerts"]:
        direction = 1 if entry["score"] > 0 else -1
        row = {
            "time": pd.Timestamp(entry["time"]),
            "symbol": entry["symbol"],
            "score": entry["score"],
            "direction": direction,
            "price": entry["price"],
        }
        for hours in HOURS:
            later = entry["after"][str(hours)]
            up, down, total = log["base"][entry["symbol"]][str(hours)]
            row[f"change_{hours}"] = float("nan") if later is None else (later / entry["price"] - 1) * 100
            row[f"base_{hours}"] = (up if direction == 1 else down) / total * 100
        rows.append(row)
    return pd.DataFrame(rows)


def summarize(alerts: pd.DataFrame, hours: int) -> dict:
    """方向對了幾成、隨便挑會對幾成、照通知方向做的平均漲跌。"""
    done = alerts.dropna(subset=f"change_{hours}")
    along = done[f"change_{hours}"] * done["direction"]
    return {
        "done": len(done),
        "waiting": len(alerts) - len(done),
        "hit": float((along > 0).mean() * 100) if len(done) else None,
        "base": float(done[f"base_{hours}"].mean()) if len(done) else None,
        "average": float(along.mean()) if len(done) else None,
    }
