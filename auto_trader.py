"""合約自動交易。目前只有模擬模式(paper),不會送出任何訂單。

由 check_signals.py 每小時呼叫一次,沿用同一份訊號評估結果。

交易規則(每個標的同時最多一個倉位):

  開倉  分數「剛達到」開倉門檻(±TRADE_ENTRY_SCORE)時,開多/開空。
        只在達標的那一次進場:停損出場後若分數仍在門檻以上,不會馬上再進,
        要等分數先跌回門檻內再回來。第一次執行只記錄訊號、不進場,避免追進早已成立的舊訊號。
        判斷用分數而不是「強烈做多/做空」標籤:標籤固定從 3 分起算,
        門檻高於 3 時,3 分升到 4 分標籤不變,看標籤就會漏掉這次進場。
  停損  價格反向 TRADE_STOP_LOSS_PCT % 出場。
  平倉  Chandelier Exit 翻到持倉的反方向時出場(趨勢結束)。
  反手  分數達到反方向的開倉門檻時,先平倉再依風控決定是否開反向倉。

並行模擬(突破規則):狀態裡的 "breakout" 是另一本完全獨立的帳,交易規則相同,
只差在計分多一條突破前高/前低、開倉門檻用 BREAKOUT_ENTRY_SCORE。
只記錄供儀表板比較,不發 LINE;它出錯也不影響主帳。

模擬的成交方式:
  - 開倉、訊號平倉以執行當下的即時價成交(cron-job.org 在 K 棒收盤後約 2 分觸發)
  - 停損以 K 棒高低點判斷,模擬交易所端的停損單:即使夜間沒有排程,
    隔天早上也會回頭檢查夜間的 K 棒,用停損價成交;若開盤就跳空越過停損,
    以開盤價成交。只檢查進場那根之後的 K 棒,進場那根在進場前的高低點不算
  - 手續費按 TRADE_FEE_RATE 雙邊計算;資金費率與滑價沒有計入
"""

import copy
import json
import os
from pathlib import Path

import pandas as pd

import config
import formatting

STATE_FILE = Path(".trade_state.json")
LOG_FILE_NAME = "trade_log.json"

LONG = "long"
SHORT = "short"
SIDE_NAME = {LONG: "多", SHORT: "空"}


# ---------- 狀態 ----------

def empty_state() -> dict:
    """positions   各標的目前的倉位
    last_signal 上次的開倉訊號(long / short / None 未達門檻),用來判斷是否「剛」達標;
                標的不在其中代表還沒看過
    trades      已平倉的交易紀錄
    pending     夜間靜音時發生、還沒通知的事件(已寫成文字)

    並行模擬第一次執行後另有 breakout,見 empty_breakout()
    """
    return {"positions": {}, "last_signal": {}, "trades": [], "pending": []}


def empty_breakout(now: pd.Timestamp) -> dict:
    """並行模擬的帳。started 是起跑時間,比較時主帳只算這之後進場的交易。"""
    return {"started": now.isoformat(), "positions": {}, "last_signal": {}, "trades": []}


def load_state(path: Path | None = None) -> dict:
    path = path or STATE_FILE
    if not path.exists():
        return empty_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return empty_state()
    state = empty_state()
    state.update(data)
    # 舊版狀態檔記的是標籤,無法還原成分數,捨棄後第一次執行只記錄訊號、不進場
    state.pop("last_label", None)
    return state


def save_state(state: dict, path: Path | None = None) -> None:
    """寫入狀態檔,並在同一資料夾另寫一份公開用的交易紀錄 trade_log.json。

    交易紀錄由排程推到 trade-log 分支,供儀表板讀取,也是快取遺失時的備份。
    刻意不含 last_signal:訊號變動比開平倉頻繁,含進去會多出許多無謂的 commit;
    少了它,只有真的開平倉(或夜間暫存變動)時檔案才會改變。
    用它還原狀態時 last_signal 為空,第一次執行只記錄訊號、不進場,行為仍安全。
    """
    path = path or STATE_FILE
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    log = {key: state[key] for key in ("positions", "trades", "pending")}
    if "breakout" in state:
        log["breakout"] = {k: state["breakout"][k] for k in ("started", "positions", "trades")}
    path.with_name(LOG_FILE_NAME).write_text(
        json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def summarize(trades: list[dict]) -> dict:
    """已平倉交易的統計,供儀表板顯示。"""
    pnls = [t["pnl"] for t in trades]
    wins = sum(1 for p in pnls if p > 0)
    return {
        "count": len(pnls),
        "wins": wins,
        "win_rate": wins / len(pnls) if pnls else None,
        "total": sum(pnls),
        "avg": sum(pnls) / len(pnls) if pnls else None,
        "best": max(pnls) if pnls else None,
        "worst": min(pnls) if pnls else None,
    }


def trades_since(trades: list[dict], start: str) -> list[dict]:
    """start 之後(含)才進場的交易,讓兩本帳在同一段期間比較。"""
    begin = pd.Timestamp(start)
    return [t for t in trades if pd.Timestamp(t["entry_time"]) >= begin]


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
    entry_score: int | None = None,
) -> list[dict]:
    """依本次的訊號更新倉位,回傳發生的事件。state 會被就地修改。

    evaluations 為 {標的: (含指標的 K 線, signals.evaluate 的結果)};
    抓取失敗的標的不在其中,其倉位與上次訊號原封不動,下次再處理。
    entry_score 為開倉門檻,省略時用 TRADE_ENTRY_SCORE。
    """
    events: list[dict] = []
    halted_before = is_halted(state)
    threshold = config.TRADE_ENTRY_SCORE if entry_score is None else entry_score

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

        # 3. 分數剛達到開倉門檻 → 開倉或反手
        score = ev["score"]
        want = LONG if score >= threshold else SHORT if score <= -threshold else None
        seen = symbol in state["last_signal"]
        prev = state["last_signal"].get(symbol)
        state["last_signal"][symbol] = want

        if want and seen and want != prev:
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


def event_lines(events: list[dict], stamp: str | None = None) -> list[str]:
    """把事件逐一寫成文字行。stamp 會加在每個事件的第一行前面(夜間暫存用)。"""
    fp = formatting.format_price
    lines: list[str] = []
    for e in events:
        side = SIDE_NAME.get(e.get("side"), "")
        if e["kind"] == "open":
            icon = "🟢" if e["side"] == LONG else "🔴"
            group = [
                f"{icon} 開{side} {e['symbol']} @ {fp(e['entry_price'])}",
                f"　保證金 {e['margin']:g} USDT × {e['leverage']} 倍｜停損 {fp(e['stop'])}",
            ]
        elif e["kind"] == "close":
            icon = "✅" if e["pnl"] >= 0 else "❌"
            group = [
                f"{icon} 平{side} {e['symbol']} @ {fp(e['exit_price'])}({e['reason']})",
                f"　進場 {fp(e['entry_price'])}｜損益 {e['pnl']:+.2f} USDT",
            ]
        elif e["kind"] == "skip":
            group = [f"⏸ 略過開{side} {e['symbol']}:{e['reason']}"]
        elif e["kind"] == "halt":
            group = [
                f"⛔ 累計虧損 {e['pnl']:.2f} USDT 已達上限,停止開新倉。"
                f"要恢復請調高 config.py 的 TRADE_MAX_LOSS_USDT"
            ]
        else:
            continue
        if stamp:
            group[0] = f"{stamp} {group[0]}"
        lines.extend(group)
    return lines


def format_message(
    night_lines: list[str],
    lines: list[str],
    state: dict,
    prices: dict[str, float],
    mode: str,
) -> str:
    """組成 LINE 訊息的自動交易段落:夜間暫存的事件、本次事件、損益摘要。"""
    tag = "模擬" if mode == "paper" else "實盤"
    out = [f"💼 自動交易【{tag}】"]
    if night_lines:
        out.append("🌙 夜間:")
        out.extend(night_lines)
        if lines:
            out.append("☀️ 本次:")
    out.extend(lines)

    holding = []
    for symbol, pos in state["positions"].items():
        text = f"{symbol.split('/')[0]} {SIDE_NAME[pos['side']]}"
        if symbol in prices:
            text += f" {position_pnl(pos, prices[symbol]):+.2f}"
        holding.append(text)
    out.append(
        f"已實現 {realized_pnl(state):+.2f} USDT"
        f"(共 {len(state['trades'])} 筆)｜持倉:{'、'.join(holding) or '無'}"
    )
    return "\n".join(out)


def process_breakout(
    evaluations: dict[str, tuple[pd.DataFrame, dict]], state: dict, now: pd.Timestamp
) -> None:
    """更新並行模擬的帳。先在副本上處理,出錯時整本帳維持原狀,不影響主帳。"""
    try:
        book = copy.deepcopy(state.get("breakout")) or empty_breakout(now)
        book.setdefault("last_signal", {})   # 由公開紀錄還原時沒有這個欄位
        events = process(evaluations, book, now, config.BREAKOUT_ENTRY_SCORE)
    except Exception as exc:
        print(f"⚠️ 突破規則並行模擬失敗(不影響主帳):{exc}")
        return
    state["breakout"] = book
    for line in event_lines(events):
        print(f"[突破規則] {line}")


def run(
    evaluations: dict[str, tuple[pd.DataFrame, dict]],
    dry_run: bool = False,
    quiet: bool = False,
    now: pd.Timestamp | None = None,
    breakout_evaluations: dict[str, tuple[pd.DataFrame, dict]] | None = None,
) -> str | None:
    """執行一輪自動交易,回傳要附加到 LINE 訊息的文字,沒有要說的則回 None。

    quiet(夜間靜音)時照常交易,但不回傳文字:事件寫成文字暫存在
    state["pending"],等白天第一次執行時一併回傳。暫存要等 LINE 送出成功後
    由呼叫端呼叫 ack_pending() 才清除,送失敗下次會再附上。

    breakout_evaluations 為加上突破規則的評估結果,有給才更新並行模擬。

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
    now = now if now is not None else pd.Timestamp.now(tz=config.DISPLAY_TIMEZONE)
    events = process(evaluations, state, now)
    if breakout_evaluations:
        process_breakout(breakout_evaluations, state, now)
    if quiet and events:
        state["pending"].extend(event_lines(events, stamp=f"{now:%H:%M}"))
    if dry_run:
        print("(DRY_RUN 模式,自動交易狀態不寫入)")
    else:
        save_state(state)

    if quiet or (not events and not state["pending"]):
        return None
    prices = {s: float(ev["live_price"]) for s, (_, ev) in evaluations.items()}
    return format_message(state["pending"], event_lines(events), state, prices, mode)


def ack_pending() -> None:
    """LINE 送出成功後呼叫:清除已經送出的夜間暫存。"""
    state = load_state()
    if state["pending"]:
        state["pending"] = []
        save_state(state)
