"""合約自動交易。目前只有模擬模式(paper),不會送出任何訂單。

由 check_signals.py 每小時呼叫一次,沿用同一份訊號評估結果。

交易規則(每個標的同時最多一個倉位):

  開倉  訊號「剛變成」強烈做多/做空時,開多/開空。
        只在標籤改變的那一次進場:停損出場後若訊號仍是同一個標籤,不會馬上再進,
        要等訊號先離開再回來。第一次執行只記錄標籤、不進場,避免追進早已成立的舊訊號。
  停損  價格反向 TRADE_STOP_LOSS_PCT % 出場。
  平倉  Chandelier Exit 翻到持倉的反方向時出場(趨勢結束)。
  反手  出現反方向的強烈訊號時,先平倉再依風控決定是否開反向倉。

模擬的成交方式:
  - 開倉、訊號平倉以執行當下的即時價成交(排程在 K 棒收盤後約 37 分執行)
  - 停損以 K 棒高低點判斷,模擬交易所端的停損單:即使夜間沒有排程,
    隔天早上也會回頭檢查夜間的 K 棒,用停損價成交;若開盤就跳空越過停損,
    以開盤價成交。只檢查進場那根之後的 K 棒,進場那根在進場前的高低點不算
  - 手續費按 TRADE_FEE_RATE 雙邊計算;資金費率與滑價沒有計入
"""

import json
import os
from pathlib import Path

import pandas as pd

import config
import formatting

STATE_FILE = Path(".trade_state.json")

LONG = "long"
SHORT = "short"
SIDE_NAME = {LONG: "多", SHORT: "空"}


# ---------- 狀態 ----------

def empty_state() -> dict:
    """positions  各標的目前的倉位
    last_label 上次看到的訊號標籤,用來判斷訊號是否「剛」改變
    trades     已平倉的交易紀錄
    """
    return {"positions": {}, "last_label": {}, "trades": []}


def load_state(path: Path = STATE_FILE) -> dict:
    if not path.exists():
        return empty_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return empty_state()
    state = empty_state()
    state.update(data)
    return state


def save_state(state: dict, path: Path = STATE_FILE) -> None:
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def trade_mode() -> str:
    mode = (os.environ.get("TRADE_MODE") or "paper").strip().lower()
    if mode not in ("paper", "live", "off"):
        raise ValueError(f"TRADE_MODE 只能是 paper、live 或 off,收到 {mode!r}")
    return mode


# ---------- 計算 ----------

def realized_pnl(state: dict) -> float:
    return sum(t["pnl"] for t in state["trades"])


def is_halted(state: dict) -> bool:
    """累計已實現虧損達上限即停止開新倉。"""
    return realized_pnl(state) <= -config.TRADE_MAX_LOSS_USDT


def entries_on(state: dict, day) -> int:
    """某一天(台灣時間)開過幾次倉,含已平倉與持倉中的。"""
    times = [t["entry_time"] for t in state["trades"]]
    times += [p["entry_time"] for p in state["positions"].values()]
    return sum(1 for t in times if pd.Timestamp(t).tz_convert(config.DISPLAY_TIMEZONE).date() == day)


def entry_block_reason(state: dict, now: pd.Timestamp) -> str | None:
    """不能開新倉的原因,可以開則回 None。風控只擋開倉,永遠不擋平倉。"""
    if is_halted(state):
        return f"累計虧損已達 {config.TRADE_MAX_LOSS_USDT:g} USDT 上限,暫停開新倉"
    if entries_on(state, now.date()) >= config.TRADE_MAX_ENTRIES_PER_DAY:
        return f"今天已開倉 {config.TRADE_MAX_ENTRIES_PER_DAY} 次,達每日上限"
    return None


def open_position(side: str, price: float, bar_time: pd.Timestamp, now: pd.Timestamp) -> dict:
    notional = config.TRADE_MARGIN_USDT * config.TRADE_LEVERAGE
    pct = config.TRADE_STOP_LOSS_PCT / 100
    return {
        "side": side,
        "qty": notional / price,
        "entry_price": price,
        "entry_time": now.isoformat(),
        # 進場時正在形成的那根 K 棒;停損只檢查這根「之後」的 K 棒
        "entry_bar": bar_time.isoformat(),
        "stop": price * (1 - pct) if side == LONG else price * (1 + pct),
        "margin": config.TRADE_MARGIN_USDT,
        "leverage": config.TRADE_LEVERAGE,
        "entry_fee": notional * config.TRADE_FEE_RATE,
    }


def position_pnl(pos: dict, price: float) -> float:
    """以 price 平倉時的淨損益(已扣進出場手續費)。"""
    direction = 1 if pos["side"] == LONG else -1
    gross = pos["qty"] * (price - pos["entry_price"]) * direction
    exit_fee = pos["qty"] * price * config.TRADE_FEE_RATE
    return gross - pos["entry_fee"] - exit_fee


def close_position(symbol: str, pos: dict, price: float, time, reason: str) -> dict:
    return {
        "symbol": symbol,
        "side": pos["side"],
        "qty": pos["qty"],
        "entry_price": pos["entry_price"],
        "entry_time": pos["entry_time"],
        "exit_price": price,
        "exit_time": pd.Timestamp(time).isoformat(),
        "pnl": position_pnl(pos, price),
        "reason": reason,
    }


def find_stop_hit(pos: dict, df: pd.DataFrame) -> tuple[float, pd.Timestamp] | None:
    """依序檢查進場後的 K 棒,回傳第一次觸及停損的(成交價, K 棒時間)。"""
    entry_bar = pd.Timestamp(pos["entry_bar"])
    stop = pos["stop"]
    for row in df[df["timestamp"] > entry_bar].itertuples():
        if pos["side"] == LONG:
            if row.open <= stop:
                return row.open, row.timestamp      # 跳空越過停損,只能以開盤價成交
            if row.low <= stop:
                return stop, row.timestamp
        else:
            if row.open >= stop:
                return row.open, row.timestamp
            if row.high >= stop:
                return stop, row.timestamp
    return None


# ---------- 主流程 ----------

def process(
    evaluations: dict[str, tuple[pd.DataFrame, dict]],
    state: dict,
    now: pd.Timestamp,
) -> list[dict]:
    """依本次的訊號更新倉位,回傳發生的事件。state 會被就地修改。

    evaluations 為 {標的: (含指標的 K 線, signals.evaluate 的結果)};
    抓取失敗的標的不在其中,其倉位與標籤原封不動,下次再處理。
    """
    events: list[dict] = []
    halted_before = is_halted(state)

    for symbol in config.TRADE_SYMBOLS:
        if symbol not in evaluations:
            continue
        df, ev = evaluations[symbol]
        price = float(ev["live_price"])
        pos = state["positions"].get(symbol)

        def close(reason: str, exit_price: float, time) -> None:
            nonlocal pos
            trade = close_position(symbol, pos, exit_price, time, reason)
            state["trades"].append(trade)
            events.append({"kind": "close", **trade})
            pos = None

        # 1. 停損(先處理:可能發生在上次執行之後的任何一根 K 棒)
        if pos:
            hit = find_stop_hit(pos, df)
            if hit:
                close("停損", *hit)

        # 2. Chandelier Exit 翻到反方向 → 趨勢結束,出場
        if pos:
            held = 1 if pos["side"] == LONG else -1
            if ev["ce_direction"] == -held:
                close("Chandelier Exit 翻向", price, now)

        # 3. 新的強烈訊號 → 開倉或反手
        label = ev["label"]
        prev = state["last_label"].get(symbol)
        state["last_label"][symbol] = label
        score = ev["score"]
        want = LONG if score >= config.TRADE_ENTRY_SCORE else SHORT if score <= -config.TRADE_ENTRY_SCORE else None

        if want and prev is not None and label != prev:
            if pos and pos["side"] != want:
                close("反向訊號", price, now)
            if pos is None:
                reason = entry_block_reason(state, now)
                if reason:
                    events.append({"kind": "skip", "symbol": symbol, "side": want, "reason": reason})
                else:
                    pos = open_position(want, price, df["timestamp"].iloc[-1], now)
                    events.append({"kind": "open", "symbol": symbol, **pos})

        if pos:
            state["positions"][symbol] = pos
        else:
            state["positions"].pop(symbol, None)

    if not halted_before and is_halted(state):
        events.append({"kind": "halt", "pnl": realized_pnl(state)})
    return events


def format_events(
    events: list[dict], state: dict, prices: dict[str, float], mode: str
) -> str:
    """把事件整理成 LINE 訊息的一段。"""
    fp = formatting.format_price
    tag = "模擬" if mode == "paper" else "實盤"
    lines = [f"💼 自動交易【{tag}】"]
    for e in events:
        side = SIDE_NAME.get(e.get("side"), "")
        if e["kind"] == "open":
            icon = "🟢" if e["side"] == LONG else "🔴"
            lines.append(f"{icon} 開{side} {e['symbol']} @ {fp(e['entry_price'])}")
            lines.append(
                f"　保證金 {e['margin']:g} USDT × {e['leverage']} 倍｜停損 {fp(e['stop'])}"
            )
        elif e["kind"] == "close":
            icon = "✅" if e["pnl"] >= 0 else "❌"
            lines.append(f"{icon} 平{side} {e['symbol']} @ {fp(e['exit_price'])}({e['reason']})")
            lines.append(f"　進場 {fp(e['entry_price'])}｜損益 {e['pnl']:+.2f} USDT")
        elif e["kind"] == "skip":
            lines.append(f"⏸ 略過開{side} {e['symbol']}:{e['reason']}")
        elif e["kind"] == "halt":
            lines.append(
                f"⛔ 累計虧損 {e['pnl']:.2f} USDT 已達上限,停止開新倉。"
                f"要恢復請調高 config.py 的 TRADE_MAX_LOSS_USDT"
            )

    holding = []
    for symbol, pos in state["positions"].items():
        upnl = position_pnl(pos, prices[symbol]) if symbol in prices else None
        text = f"{symbol.split('/')[0]} {SIDE_NAME[pos['side']]}"
        if upnl is not None:
            text += f" {upnl:+.2f}"
        holding.append(text)
    lines.append(
        f"已實現 {realized_pnl(state):+.2f} USDT"
        f"(共 {len(state['trades'])} 筆)｜持倉:{'、'.join(holding) or '無'}"
    )
    return "\n".join(lines)


def run(evaluations: dict[str, tuple[pd.DataFrame, dict]], dry_run: bool = False) -> str | None:
    """執行一輪自動交易,有事件時回傳要附加到 LINE 訊息的文字,否則回 None。

    倉位狀態在交易處理完就寫入,不等 LINE 送出:倉位是否存在不能取決於
    通知有沒有送達(實盤時訂單已經成交,狀態必須跟著更新)。
    """
    mode = trade_mode()
    if mode == "off":
        return None
    if mode == "live":
        raise RuntimeError(
            "實盤下單尚未實作,目前只支援 TRADE_MODE=paper(模擬)。"
            "需先確認 Bitget 帳戶類型並接上下單 API"
        )

    state = load_state()
    now = pd.Timestamp.now(tz=config.DISPLAY_TIMEZONE)
    events = process(evaluations, state, now)
    if dry_run:
        print("(DRY_RUN 模式,自動交易狀態不寫入)")
    else:
        save_state(state)

    if not events:
        return None
    prices = {s: float(ev["live_price"]) for s, (_, ev) in evaluations.items()}
    return format_events(events, state, prices, mode)
