"""auto_trader 的交易邏輯測試(不連網)。執行:py -m pytest test_auto_trader.py"""

import json

import pandas as pd
import pytest

import auto_trader as at
import config
import signals

TZ = config.DISPLAY_TIMEZONE
T0 = pd.Timestamp("2026-12-07 10:00", tz=TZ)
SYM = "BTC/USDT"


def bars(rows, start=T0):
    """rows: [(open, high, low, close), ...],每根間隔 1 小時。"""
    return pd.DataFrame(
        {
            "timestamp": [start + pd.Timedelta(hours=i) for i in range(len(rows))],
            "open": [r[0] for r in rows],
            "high": [r[1] for r in rows],
            "low": [r[2] for r in rows],
            "close": [r[3] for r in rows],
        }
    )


def ev(score, price, ce=None):
    return {
        "score": score,
        "label": signals._label_for_score(score),
        "live_price": price,
        "ce_direction": ce if ce is not None else (1 if score >= 0 else -1),
    }


def step(state, df, e, now):
    return at.process({SYM: (df, e)}, state, now)


def test_first_run_only_records_signal():
    state = at.empty_state()
    events = step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    assert events == []
    assert state["positions"] == {}
    assert state["last_signal"][SYM] == at.LONG


def test_open_long_on_new_signal_with_stop():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    events = step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    assert [e["kind"] for e in events] == ["open"]
    pos = state["positions"][SYM]
    assert pos["side"] == at.LONG
    assert pos["qty"] == pytest.approx(config.TRADE_MARGIN_USDT * config.TRADE_LEVERAGE / 100)
    assert pos["stop"] == pytest.approx(100 * (1 - config.TRADE_STOP_LOSS_PCT / 100))


def test_same_signal_does_not_reenter():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    state["positions"].clear()          # 假設已停損出場
    events = step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)  # 仍在門檻以上
    assert events == [] and state["positions"] == {}


@pytest.mark.parametrize("sign, side", [(1, at.LONG), (-1, at.SHORT)])
def test_score_3_does_not_open_but_rising_to_4_does(sign, side):
    state = at.empty_state()
    df = bars([(100, 101, 99, 100)])
    step(state, df, ev(sign, 100), T0)
    assert step(state, df, ev(3 * sign, 100), T0) == []      # 標籤已是「強烈」,但未達開倉門檻
    events = step(state, df, ev(4 * sign, 100), T0)          # 標籤沒變,仍要開倉
    assert [e["kind"] for e in events] == ["open"]
    assert state["positions"][SYM]["side"] == side


def test_reenters_after_score_leaves_threshold():
    state = at.empty_state()
    df = bars([(100, 101, 99, 100)])
    for score in (1, 4):
        step(state, df, ev(score, 100), T0)
    state["positions"].clear()          # 假設已停損出場
    assert step(state, df, ev(3, 100), T0) == []
    assert [e["kind"] for e in step(state, df, ev(4, 100), T0)] == ["open"]


def test_alert_threshold_is_independent():
    assert config.ALERT_MIN_SCORE == 3 and config.TRADE_ENTRY_SCORE == 4


def test_stop_loss_ignores_entry_bar_and_fills_at_stop():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    stop = state["positions"][SYM]["stop"]
    # 進場那根(T0)的低點 90 不算;下一根低點觸及停損
    df = bars([(100, 101, 90, 100), (100, 100.5, stop - 1, 97)])
    events = step(state, df, ev(4, 97), T0 + pd.Timedelta(hours=1))
    close = [e for e in events if e["kind"] == "close"][0]
    assert close["reason"] == "停損"
    assert close["exit_price"] == pytest.approx(stop)
    assert close["pnl"] < 0
    assert SYM not in state["positions"]


def test_stop_gap_fills_at_open():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(-1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(-4, 100), T0)     # 開空,停損 104
    df = bars([(100, 101, 99, 100), (110, 112, 109, 111)])          # 跳空到 110
    events = step(state, df, ev(-4, 111), T0 + pd.Timedelta(hours=1))
    close = [e for e in events if e["kind"] == "close"][0]
    assert close["exit_price"] == 110


def test_reverse_on_opposite_signal():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    # 反向開倉訊號,價格仍在停損之上,CE 保持多方以單獨測試反手
    df = bars([(100, 101, 99, 100), (100, 101, 98, 99)])
    events = step(state, df, ev(-4, 99, ce=1), T0 + pd.Timedelta(hours=1))
    assert [e["kind"] for e in events] == ["close", "open"]
    assert events[0]["reason"] == "反向訊號"
    assert state["positions"][SYM]["side"] == at.SHORT


def test_chandelier_flip_closes_without_reentry():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    df = bars([(100, 101, 99, 100), (100, 101, 98, 99)])
    events = step(state, df, ev(-1, 99, ce=-1), T0 + pd.Timedelta(hours=1))
    assert [e["kind"] for e in events] == ["close"]
    assert events[0]["reason"] == "Chandelier Exit 翻向"
    assert state["positions"] == {}


def test_daily_entry_limit_blocks_open_not_close():
    state = at.empty_state()
    state["trades"] = [
        {"entry_time": T0.isoformat(), "pnl": 0.0} for _ in range(config.TRADE_MAX_ENTRIES_PER_DAY)
    ]
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    events = step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    assert [e["kind"] for e in events] == ["skip"]
    assert state["positions"] == {}


def test_halt_after_max_loss():
    state = at.empty_state()
    state["trades"] = [{"entry_time": "2026-12-01T10:00:00+08:00", "pnl": -config.TRADE_MAX_LOSS_USDT}]
    assert at.is_halted(state)
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    events = step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    assert events[0]["kind"] == "skip" and "上限" in events[0]["reason"]


def test_halt_event_when_crossing_limit():
    state = at.empty_state()
    state["trades"] = [{"entry_time": "2026-12-01T10:00:00+08:00", "pnl": -config.TRADE_MAX_LOSS_USDT + 0.5}]
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    df = bars([(100, 101, 99, 100), (100, 100, 90, 92)])
    events = step(state, df, ev(4, 92), T0 + pd.Timedelta(hours=1))
    assert events[-1]["kind"] == "halt"


def test_pnl_includes_fees():
    pos = at.open_position(at.LONG, 100.0, T0, T0)
    notional = config.TRADE_MARGIN_USDT * config.TRADE_LEVERAGE
    assert at.position_pnl(pos, 100.0) == pytest.approx(-2 * notional * config.TRADE_FEE_RATE)


def test_live_mode_refuses(monkeypatch):
    monkeypatch.setenv("TRADE_MODE", "live")
    with pytest.raises(RuntimeError, match="實盤下單尚未實作"):
        at.run({})


def test_invalid_mode(monkeypatch):
    monkeypatch.setenv("TRADE_MODE", "yolo")
    with pytest.raises(ValueError):
        at.run({})


def test_format_message_smoke():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    events = step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)
    text = at.format_message([], at.event_lines(events), state, {SYM: 101.0}, "paper")
    assert "【模擬】" in text and "開多 BTC/USDT" in text and "持倉:BTC 多" in text
    assert "夜間" not in text


# ---------- 夜間靜音(run + 狀態檔) ----------

@pytest.fixture
def state_file(tmp_path, monkeypatch):
    path = tmp_path / "trade_state.json"
    monkeypatch.setattr(at, "STATE_FILE", path)
    monkeypatch.setattr(config, "TRADE_SYMBOLS", [SYM])
    monkeypatch.delenv("TRADE_MODE", raising=False)
    return path


NIGHT = pd.Timestamp("2026-12-08 02:37", tz=TZ)
MORNING = pd.Timestamp("2026-12-08 08:37", tz=TZ)


def test_quiet_trades_but_returns_nothing_then_morning_reports(state_file):
    df = bars([(100, 101, 99, 100)], start=NIGHT.floor("h"))
    assert at.run({SYM: (df, ev(1, 100))}, quiet=True, now=NIGHT) is None   # 只記錄訊號
    assert at.run({SYM: (df, ev(4, 100))}, quiet=True, now=NIGHT) is None   # 夜間開倉,不回文字
    state = at.load_state()
    assert state["positions"][SYM]["side"] == at.LONG
    assert state["pending"] and state["pending"][0].startswith("02:37 🟢 開多")

    # 早上沒有新事件,仍要把夜間暫存送出
    text = at.run({SYM: (df, ev(4, 100))}, quiet=False, now=MORNING)
    assert "🌙 夜間:" in text and "02:37 🟢 開多 BTC/USDT" in text
    assert "☀️ 本次" not in text

    # 送出成功前不清除;ack 後清除,下一次沒事就不再回文字
    assert at.load_state()["pending"]
    at.ack_pending()
    assert at.load_state()["pending"] == []
    assert at.run({SYM: (df, ev(4, 100))}, quiet=False, now=MORNING) is None


def test_morning_with_new_events_shows_both_sections(state_file):
    df = bars([(100, 101, 99, 100)], start=NIGHT.floor("h"))
    at.run({SYM: (df, ev(1, 100))}, quiet=True, now=NIGHT)
    at.run({SYM: (df, ev(4, 100))}, quiet=True, now=NIGHT)
    text = at.run({SYM: (df, ev(-1, 99, ce=-1))}, quiet=False, now=MORNING)
    assert "🌙 夜間:" in text and "☀️ 本次:" in text and "Chandelier Exit 翻向" in text


def test_dry_run_does_not_write(state_file):
    df = bars([(100, 101, 99, 100)])
    at.run({SYM: (df, ev(1, 100))}, dry_run=True, quiet=True, now=NIGHT)
    assert not state_file.exists()


def test_quiet_hours_config():
    assert config.is_quiet_hour(0) and config.is_quiet_hour(7)
    assert not config.is_quiet_hour(8) and not config.is_quiet_hour(23)


# ---------- 公開交易紀錄 ----------

def test_log_file_excludes_last_signal(state_file):
    df = bars([(100, 101, 99, 100)])
    at.run({SYM: (df, ev(1, 100))}, now=T0)
    log_path = state_file.with_name(at.LOG_FILE_NAME)
    first = log_path.read_text(encoding="utf-8")
    assert set(json.loads(first)) == {"positions", "trades", "pending"}
    # 分數改變但沒有交易 → 紀錄檔內容不變(排程就不會 commit)
    at.run({SYM: (df, ev(2, 100))}, now=T0)
    assert log_path.read_text(encoding="utf-8") == first
    at.run({SYM: (df, ev(4, 100))}, now=T0)
    assert json.loads(log_path.read_text(encoding="utf-8"))["positions"][SYM]["side"] == at.LONG


def test_restore_from_log_does_not_enter_immediately(state_file):
    # 快取遺失、改用公開紀錄還原時沒有 last_signal,第一次執行只記錄訊號
    state_file.write_text('{"positions": {}, "trades": [], "pending": []}', encoding="utf-8")
    df = bars([(100, 101, 99, 100)])
    assert at.run({SYM: (df, ev(4, 100))}, now=T0) is None
    assert at.load_state()["positions"] == {}


def test_old_state_keeps_position_and_does_not_enter_on_first_run(state_file):
    pos = at.open_position(at.LONG, 100.0, T0, T0)
    old = {"positions": {SYM: pos}, "last_label": {SYM: "偏多"}, "trades": [], "pending": []}
    state_file.write_text(json.dumps(old), encoding="utf-8")
    df = bars([(100, 101, 99, 100)])
    assert at.run({SYM: (df, ev(4, 100))}, now=T0) is None
    state = at.load_state()
    assert state["positions"] == {SYM: pos}
    assert state["last_signal"] == {SYM: at.LONG} and "last_label" not in state


def test_summarize():
    s = at.summarize([{"pnl": 2.0}, {"pnl": -1.0}, {"pnl": 0.5}])
    assert s["count"] == 3 and s["wins"] == 2
    assert s["win_rate"] == pytest.approx(2 / 3)
    assert s["total"] == pytest.approx(1.5) and s["worst"] == -1.0
    assert at.summarize([])["win_rate"] is None


# ---------- 並行模擬(突破規則) ----------

def test_breakout_direction_uses_closed_bar_and_excludes_itself():
    base = [(100, 105, 95, 100)] * 5
    forming = (100, 999, 1, 100)          # 形成中的 K 棒不參與
    assert signals.breakout_direction(bars(base + [(100, 120, 99, 106), forming]), 5) == 1
    assert signals.breakout_direction(bars(base + [(100, 101, 80, 94), forming]), 5) == -1
    # 影線超過但收盤沒突破,不算
    assert signals.breakout_direction(bars(base + [(100, 120, 80, 105), forming]), 5) == 0
    # 前高落在視窗之外就不看;K 棒不足回 0
    assert signals.breakout_direction(bars([(100, 200, 95, 100)] + base + [(100, 107, 99, 106), forming]), 5) == 1
    assert signals.breakout_direction(bars(base + [forming]), 5) == 0


def test_breakout_window_fits_fetched_bars():
    assert config.BREAKOUT_BARS + 2 <= config.OHLCV_LIMIT


def test_breakout_book_is_independent(state_file):
    df = bars([(100, 101, 99, 100)])
    run = lambda main, brk: at.run({SYM: (df, ev(main, 100))}, now=T0, breakout_evaluations={SYM: (df, ev(brk, 100))})
    assert run(1, 1) is None
    assert run(3, 4) is None                       # 突破帳 4 分未達門檻 5
    assert at.load_state()["breakout"]["positions"] == {}
    assert run(3, 5) is None                       # 只有突破帳開倉,不發通知
    state = at.load_state()
    assert state["positions"] == {} and state["pending"] == []
    assert state["breakout"]["positions"][SYM]["side"] == at.LONG
    log = json.loads(state_file.with_name(at.LOG_FILE_NAME).read_text(encoding="utf-8"))
    assert set(log["breakout"]) == {"started", "positions", "trades"}


def test_breakout_failure_keeps_main_book(state_file):
    df = bars([(100, 101, 99, 100)])
    at.run({SYM: (df, ev(1, 100))}, now=T0, breakout_evaluations={SYM: (df, ev(1, 100))})
    before = at.load_state()["breakout"]
    text = at.run({SYM: (df, ev(4, 100))}, now=T0, breakout_evaluations={SYM: (df, {})})
    assert "開多" in text
    state = at.load_state()
    assert state["positions"][SYM]["side"] == at.LONG and state["breakout"] == before


def test_breakout_restored_from_log_does_not_enter_immediately(state_file):
    book = {"started": T0.isoformat(), "positions": {}, "trades": []}
    state_file.write_text(json.dumps({"positions": {}, "trades": [], "pending": [], "breakout": book}), encoding="utf-8")
    df = bars([(100, 101, 99, 100)])
    at.run({SYM: (df, ev(1, 100))}, now=T0, breakout_evaluations={SYM: (df, ev(5, 100))})
    state = at.load_state()["breakout"]
    assert state["positions"] == {} and state["started"] == T0.isoformat()


def test_trades_since():
    old, new = ({"entry_time": (T0 + pd.Timedelta(hours=h)).isoformat()} for h in (-1, 0))
    assert at.trades_since([old, new], T0.isoformat()) == [new]
