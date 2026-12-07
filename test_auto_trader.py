"""auto_trader 的交易邏輯測試(不連網)。執行:py -m pytest test_auto_trader.py"""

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


def test_first_run_only_records_label():
    state = at.empty_state()
    events = step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
    assert events == []
    assert state["positions"] == {}
    assert state["last_label"][SYM] == "強烈做多"


def test_open_long_on_new_signal_with_stop():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    events = step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
    assert [e["kind"] for e in events] == ["open"]
    pos = state["positions"][SYM]
    assert pos["side"] == at.LONG
    assert pos["qty"] == pytest.approx(config.TRADE_MARGIN_USDT * config.TRADE_LEVERAGE / 100)
    assert pos["stop"] == pytest.approx(100 * (1 - config.TRADE_STOP_LOSS_PCT / 100))


def test_same_label_does_not_reenter():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
    state["positions"].clear()          # 假設已停損出場
    events = step(state, bars([(100, 101, 99, 100)]), ev(4, 100), T0)  # 仍是強烈做多
    assert events == [] and state["positions"] == {}


def test_stop_loss_ignores_entry_bar_and_fills_at_stop():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
    stop = state["positions"][SYM]["stop"]
    # 進場那根(T0)的低點 90 不算;下一根低點觸及停損
    df = bars([(100, 101, 90, 100), (100, 100.5, stop - 1, 97)])
    events = step(state, df, ev(3, 97), T0 + pd.Timedelta(hours=1))
    close = [e for e in events if e["kind"] == "close"][0]
    assert close["reason"] == "停損"
    assert close["exit_price"] == pytest.approx(stop)
    assert close["pnl"] < 0
    assert SYM not in state["positions"]


def test_stop_gap_fills_at_open():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(-1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(-3, 100), T0)     # 開空,停損 104
    df = bars([(100, 101, 99, 100), (110, 112, 109, 111)])          # 跳空到 110
    events = step(state, df, ev(-3, 111), T0 + pd.Timedelta(hours=1))
    close = [e for e in events if e["kind"] == "close"][0]
    assert close["exit_price"] == 110


def test_reverse_on_opposite_signal():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
    # 反向強烈訊號,價格仍在停損之上,CE 保持多方以單獨測試反手
    df = bars([(100, 101, 99, 100), (100, 101, 98, 99)])
    events = step(state, df, ev(-3, 99, ce=1), T0 + pd.Timedelta(hours=1))
    assert [e["kind"] for e in events] == ["close", "open"]
    assert events[0]["reason"] == "反向訊號"
    assert state["positions"][SYM]["side"] == at.SHORT


def test_chandelier_flip_closes_without_reentry():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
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
    events = step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
    assert [e["kind"] for e in events] == ["skip"]
    assert state["positions"] == {}


def test_halt_after_max_loss():
    state = at.empty_state()
    state["trades"] = [{"entry_time": "2026-12-01T10:00:00+08:00", "pnl": -config.TRADE_MAX_LOSS_USDT}]
    assert at.is_halted(state)
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    events = step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
    assert events[0]["kind"] == "skip" and "上限" in events[0]["reason"]


def test_halt_event_when_crossing_limit():
    state = at.empty_state()
    state["trades"] = [{"entry_time": "2026-12-01T10:00:00+08:00", "pnl": -config.TRADE_MAX_LOSS_USDT + 0.5}]
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
    df = bars([(100, 101, 99, 100), (100, 100, 90, 92)])
    events = step(state, df, ev(3, 92), T0 + pd.Timedelta(hours=1))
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


def test_format_events_smoke():
    state = at.empty_state()
    step(state, bars([(100, 101, 99, 100)]), ev(1, 100), T0)
    events = step(state, bars([(100, 101, 99, 100)]), ev(3, 100), T0)
    text = at.format_events(events, state, {SYM: 101.0}, "paper")
    assert "【模擬】" in text and "開多 BTC/USDT" in text and "持倉:BTC 多" in text
