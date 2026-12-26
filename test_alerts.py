"""LINE 通知、股票早報與通知成績單的測試(不連網)。執行:py -m pytest test_alerts.py"""

import json

import pandas as pd
import pytest

import alert_log
import backtest
import check_signals as cs
import config
import signals
import us_market

TZ = config.DISPLAY_TIMEZONE
BTC, ETH = config.ALERT_SYMBOLS
MU, QQQ, MRVL, DRAM = config.DIGEST_SYMBOLS


def at(text):
    return pd.Timestamp(text, tz=TZ)


def frame(now, price=100.0, bars=200, step=0.0):
    """now 當下抓到的 K 線:最後一根是正在形成的那根,收盤價每根加 step、最後一根已收盤的是 price。"""
    times = pd.date_range(end=now.floor("h"), periods=bars, freq="h")
    closes = [price + (i - bars + 2) * step for i in range(bars)]
    return pd.DataFrame({"timestamp": times, "open": closes, "high": closes, "low": closes, "close": closes})


# ---------- 美股交易日 ----------

NYSE_CLOSED = {   # https://www.nyse.com/trade/hours-calendars
    2026: "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25",
    2027: "01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 11-25 12-24",
    2028: "01-17 02-21 04-14 05-29 06-19 07-04 09-04 11-23 12-25",
}


@pytest.mark.parametrize("year", NYSE_CLOSED)
def test_holidays_match_nyse(year):
    days = us_market.NYSEHolidays().holidays(f"{year}-01-01", f"{year}-12-31")
    assert list(days[days.day_of_week < 5].strftime("%m-%d")) == NYSE_CLOSED[year].split()


@pytest.mark.parametrize(
    "now, expected",
    [
        ("2026-12-23 08:02", "2026-12-23 05:00"),   # 冬令時間 16:00 = 台灣隔天 05:00
        ("2026-07-01 08:02", "2026-07-01 04:00"),   # 夏令時間 = 04:00
        ("2026-12-23 04:59", "2026-12-22 05:00"),   # 還沒收盤,取前一天
        ("2026-12-28 08:02", "2026-12-25 05:00"),   # 週五聖誕節休市,最近一次是週四
    ],
)
def test_last_close(now, expected):
    assert us_market.last_close(at(now)) == at(expected)


@pytest.mark.parametrize(
    "now, expected",
    [
        ("2026-12-22 08:02", True),    # 週二:昨晚是週一
        ("2026-12-19 08:02", True),    # 週六:昨晚是週五
        ("2026-12-20 08:02", False),   # 週日
        ("2026-12-21 08:02", False),   # 週一
        ("2026-12-26 08:02", False),   # 聖誕節隔天
        ("2026-11-27 08:02", False),   # 感恩節隔天
        ("2026-11-28 08:02", True),    # 感恩節後的週五只開半天,仍算有開
        ("2026-09-08 08:02", False),   # 勞動節(週一)隔天
        ("2026-07-04 08:02", False),   # 7/4 遇到週六,提前到週五休市
        ("2026-07-01 11:59", True),    # 夏令時間收盤較早,到發送時段的最後一刻仍算
    ],
)
def test_traded_last_night(now, expected):
    assert us_market.traded_last_night(at(now)) is expected


# ---------- 排程:即時通知與早報 ----------


class Job:
    """在指定時間執行一次 check_signals.main(),行情與分數由測試指定,LINE 只記下內容。"""

    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.scores = dict.fromkeys([BTC, ETH, MU, QQQ, MRVL, DRAM], 0)
        self.failing = set()
        self.line_down = False
        self.sent = []
        monkeypatch.setenv("TRADE_MODE", "off")
        monkeypatch.setattr(cs.indicators, "add_indicators", lambda df: df)
        monkeypatch.setattr(cs.levels, "fetch_zones", lambda symbol, price: [])
        monkeypatch.setattr(cs.signals, "evaluate", self.evaluate)
        monkeypatch.setattr(cs.notifier, "send_line_message", self.send)

    def evaluate(self, df, symbol, zones, breakout_bars=None):
        score = self.scores[symbol]
        closed = df.iloc[-2]
        return {
            "score": score, "label": signals._label_for_score(score), "reasons": [f"{symbol} 的理由"],
            "price": closed["close"], "live_price": 123.0, "candle_time": closed["timestamp"], "rsi": 50.0,
        }

    def send(self, text):
        if self.line_down:
            raise RuntimeError("LINE API 回應 500")
        self.sent.append(text)

    def run(self, now, **scores):
        """回傳這次送出的訊息,沒有送則回 None。"""
        now = at(now)
        self.scores |= {symbol: scores.get(symbol.partition("/")[0], score) for symbol, score in self.scores.items()}
        frames = {s: RuntimeError("OKX 沒有回應") if s in self.failing else frame(now, step=0.1) for s in self.scores}
        self.monkeypatch.setattr(cs.data_fetcher, "fetch_all", lambda symbols: {s: frames[s] for s in symbols})
        before = len(self.sent)
        cs.main(now)
        return self.sent[-1] if len(self.sent) > before else None


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    alert_log.LOG_FILE.write_text('{"alerts": [], "base": {}}', encoding="utf-8")
    return Job(monkeypatch)


def recorded():
    return [(a["time"], a["symbol"], a["score"]) for a in alert_log.load(alert_log.LOG_FILE)["alerts"]]


def test_crypto_alerts_every_hour_but_stocks_do_not(job):
    text = job.run("2026-12-22 21:02", BTC=3, MU=-3)
    assert "BTC/USDT — 強烈做多" in text and "MU" not in text and "早報" not in text
    assert "依據 12-22 21:00 收盤的 1h K 棒" in text
    assert job.run("2026-12-22 22:02") is None                    # 訊號沒變
    assert recorded() == [("2026-12-22T21:00:00+08:00", BTC, 3)]


def test_digest_is_sent_once_each_morning(job):
    assert job.run("2026-12-23 08:02", MU=-2, QQQ=3) is None                       # 還沒到 08:55
    text = job.run("2026-12-23 08:55")
    assert text.startswith("🌅 股票早報(12-23)")
    assert "🔴 MU — 偏空(分數 -2)\n" in text and "🟢 QQQ — 強烈做多(分數 3)\n" in text and "⚪ DRAM — 中性" in text
    assert "現價 123.00" in text and "依據 12-23 08:00 收盤的 1h K 棒" in text       # 訊號看已收盤的那根
    assert "QQQ/USDT:USDT 的理由" in text and "MU/USDT:USDT 的理由" not in text   # 只有強烈訊號附理由
    assert job.run("2026-12-23 08:58", MU=-3) is None
    assert job.run("2026-12-23 09:02") is None
    assert recorded() == [("2026-12-23T08:00:00+08:00", QQQ, 3)]                   # 只記強烈訊號

    text = job.run("2026-12-24 08:55", MU=1)
    assert "MU — 偏多(分數 1),上次偏空" in text and "QQQ — 強烈做多(分數 3)\n" in text


def test_digest_joins_crypto_alert_in_one_message(job):
    text = job.run("2026-12-23 09:02", BTC=-4, MU=3)                               # 08:55 那次沒觸發,由 09:02 補發
    assert len(job.sent) == 1
    assert text.index("BTC/USDT — 強烈做空") < text.index("🌅 股票早報") < text.index("僅供參考")
    assert text.count("僅供參考") == 1
    assert [symbol for _, symbol, _ in recorded()] == [BTC, MU]


@pytest.mark.parametrize(
    "now", ["2026-12-26 08:55", "2026-12-27 08:55", "2026-12-28 08:55", "2026-12-23 08:54", "2026-12-23 12:00"]
)
def test_no_digest_without_us_session_or_outside_hours(job, now):
    assert job.run(now, MU=3) is None


@pytest.mark.parametrize(
    "now, expected",
    [
        ("2026-12-23 08:02", "08:55"),
        ("2026-12-23 08:54", "08:55"),
        ("2026-12-23 08:55", ""),      # 08:55 那次執行不可再等,否則會一直重複觸發
        ("2026-12-23 07:37", ""),
        ("2026-12-26 08:02", ""),      # 昨晚美股沒開盤
    ],
)
def test_workflow_waits_for_digest_only_in_the_hour_before(now, expected):
    assert cs.digest_wait(at(now)) == expected


def test_digest_retries_after_line_failure(job):
    job.line_down = True
    with pytest.raises(RuntimeError):
        job.run("2026-12-23 08:55", BTC=3, MU=3)
    assert recorded() == []
    job.line_down = False
    text = job.run("2026-12-23 09:02")
    assert "BTC/USDT — 強烈做多" in text and "MU — 強烈做多" in text
    assert [symbol for _, symbol, _ in recorded()] == [BTC, MU]


def test_digest_with_missing_stocks(job):
    job.failing = {MRVL}
    assert "MRVL — 抓取失敗" in job.run("2026-12-23 08:55")
    job.failing = set(config.DIGEST_SYMBOLS)
    assert job.run("2026-12-24 08:55") is None
    job.failing = set()
    assert "早報(12-24)" in job.run("2026-12-24 09:02")   # 全部抓不到不算發過,之後補發


def test_overnight_change_is_close_to_close():
    now = at("2026-12-22 08:02")                       # 週二早上:週一收盤和上週五收盤比
    df = frame(now)
    closes = {"2026-12-19 04:00": 100.0, "2026-12-22 04:00": 103.0}   # K 棒 04:00 開始、05:00 收盤
    for start, price in closes.items():
        df.loc[df["timestamp"] == at(start), "close"] = price
    assert cs.overnight_change(df, now) == pytest.approx(3.0)


def test_state_from_before_digest_still_loads(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    old = {"active": {BTC: "強烈做多", MU: "強烈做空"}, "last_alert": {}}
    cs.STATE_FILE.write_text(json.dumps(old), encoding="utf-8")
    assert cs.load_state() == old | {"digest": {"date": None, "labels": {}}}


# ---------- 通知成績單 ----------


def test_results_are_filled_when_due(job):
    job.run("2026-12-22 10:02", BTC=3)
    price = alert_log.load(alert_log.LOG_FILE)["alerts"][0]["price"]
    job.run("2026-12-22 13:02")
    assert alert_log.load(alert_log.LOG_FILE)["alerts"][0]["after"] == {"4": None, "24": None}
    # frame() 的最後一根已收盤 K 棒一律是 100,所以到期那一刻補上的就是當時的收盤價
    job.run("2026-12-22 14:02")
    assert alert_log.load(alert_log.LOG_FILE)["alerts"][0]["after"] == {"4": 100.0, "24": None}
    job.run("2026-12-23 11:02")                                  # 晚一小時才執行,仍取第 24 小時的價格
    after = alert_log.load(alert_log.LOG_FILE)["alerts"][0]["after"]
    assert price == 100.0 and after["24"] == pytest.approx(99.9)


def test_results_are_filled_during_quiet_hours(job):
    job.run("2026-12-22 22:02", BTC=3)
    assert job.run("2026-12-23 02:02", BTC=-3) is None
    entry, = alert_log.load(alert_log.LOG_FILE)["alerts"]
    assert entry["after"]["4"] == 100.0


def test_results_older_than_the_frame_use_history(monkeypatch):
    now = at("2026-12-22 10:02")
    entry = alert_log.new_entry(BTC, {"candle_time": at("2026-12-01 09:00"), "score": 3, "price": 50.0})
    prices = alert_log.closed_prices(frame(now, step=1))
    monkeypatch.setattr(
        alert_log.data_fetcher, "fetch_history", lambda symbol, timeframe, bars: frame(now, step=1, bars=bars)
    )
    assert alert_log.fill_results([entry], BTC, prices) == 2
    hours_ago = (at("2026-12-22 10:00") - at("2026-12-01 14:00")) / pd.Timedelta(hours=1)
    assert entry["after"] == {"4": 100 - hours_ago, "24": 100 - hours_ago + 20}


def test_base_counts_each_bar_once():
    base = {}
    for now in ("2026-12-22 10:02", "2026-12-22 15:02", "2026-12-22 15:37"):
        alert_log.extend_base(base, BTC, alert_log.closed_prices(frame(at(now), step=1)))
    ready = 200 - 1 - 24 + 5          # 未收盤的 1 根、還沒滿 24 小時的 24 根不算,之後多 5 根
    assert base[BTC] == {"until": "2026-12-21T15:00:00+08:00", "4": [ready, 0, ready], "24": [ready, 0, ready]}


def test_log_is_untouched_when_nothing_changes(job):
    before = alert_log.LOG_FILE.read_text(encoding="utf-8")
    job.run("2026-12-22 10:02")
    assert alert_log.LOG_FILE.read_text(encoding="utf-8") == before


def test_missing_or_broken_log_does_not_block_alerts(job):
    alert_log.LOG_FILE.unlink()                                  # 分支讀取失敗:不可另建新檔
    assert job.run("2026-12-22 10:02", BTC=3)
    assert not alert_log.LOG_FILE.exists()
    alert_log.LOG_FILE.write_text("<html>", encoding="utf-8")
    assert job.run("2026-12-22 11:02", BTC=-3)
    assert alert_log.LOG_FILE.read_text(encoding="utf-8") == "<html>"


def test_dry_run_writes_nothing(job, monkeypatch):
    monkeypatch.setenv("DRY_RUN", "1")
    assert job.run("2026-12-23 08:55", BTC=3, MU=3) is None
    assert recorded() == [] and not cs.STATE_FILE.exists()


def test_summarize():
    def alert(symbol, score, price, after4, after24):
        return {"time": "2026-12-01T10:00:00+08:00", "symbol": symbol, "score": score, "price": price,
                "after": {"4": after4, "24": after24}}

    log = {
        "alerts": [
            alert(BTC, 3, 100, 101, 102),      # 做多後漲:對
            alert(BTC, -3, 100, 99, 104),      # 做空後漲:錯
            alert(MU, -4, 100, 90, 100),       # 沒有漲跌:不算對
            alert(MU, 3, 100, None, None),     # 等結果
        ],
        "base": {
            BTC: {"until": None, "4": [50, 50, 100], "24": [40, 55, 100]},
            MU: {"until": None, "4": [50, 50, 100], "24": [30, 70, 100]},
        },
    }
    result = alert_log.summarize(alert_log.to_frame(log), 24)
    assert (result["done"], result["waiting"]) == (3, 1)
    assert result["hit"] == pytest.approx(100 / 3)
    assert result["base"] == pytest.approx((40 + 55 + 70) / 3)
    assert result["average"] == pytest.approx((2 - 4 + 0) / 3)


def test_seed_is_complete():
    log = alert_log.load(alert_log.SEED_FILE)
    alerts = alert_log.to_frame(log)
    assert len(alerts) >= 350 and alerts["time"].is_monotonic_increasing
    assert set(alerts["symbol"]) <= set(config.SYMBOLS)
    assert (alerts["score"].abs() >= config.ALERT_MIN_SCORE).all()


# ---------- 回測頁的模擬通知 ----------


def test_simulated_alerts_follow_the_live_rule_only_for_crypto():
    closes = pd.date_range("2026-12-22 00:00", periods=24, freq="h", tz=TZ)
    hist = pd.DataFrame({"time": closes - pd.Timedelta(hours=1), "close_time": closes, "close": 100.0, "score": 0})
    hist.loc[[3, 9], "score"] = 3                                # 03:00 在夜間,09:00 在白天
    hist["label"] = hist["score"].map(signals._label_for_score)
    assert list(backtest.simulate_alerts(hist, BTC, "1h").index) == [9]
    assert list(backtest.simulate_alerts(hist, MU, "1h").index) == [3, 9]     # 股票沒有即時通知,每根都看
    assert list(backtest.simulate_alerts(hist, BTC, "4h").index) == [3, 9]
