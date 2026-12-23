"""把技術指標組合成多空訊號評分。"""

import pandas as pd

import config
import formatting
import levels


def _label_for_score(score: int) -> str:
    if score >= 3:
        return "強烈做多"
    if score >= 1:
        return "偏多"
    if score == 0:
        return "中性"
    if score >= -2:
        return "偏空"
    return "強烈做空"


# 事件型規則:只在穿越發生的那一根給分。名稱依序為 (+1 事件, −1 事件)。
EVENT_RULES = {
    "rsi": ("RSI 超賣回升", "RSI 超買回落"),
    "macd": ("MACD 黃金交叉", "MACD 死亡交叉"),
    "bb": ("收回布林下軌", "收回布林上軌"),
}


def rule_events(df: pd.DataFrame) -> pd.DataFrame:
    """逐根判斷三條事件型規則,回傳欄位 rsi / macd / bb,值為 +1、−1 或 0。

    evaluate() 計分與 condition_status() 的「最近觸發」共用這份定義,
    兩邊對「什麼算觸發」的判斷才不會分歧。
    """
    rsi, prev_rsi = df["rsi"], df["rsi"].shift(1)
    macd, sig = df["macd"], df["macd_signal"]
    close, prev_close = df["close"], df["close"].shift(1)

    def signed(up: pd.Series, down: pd.Series) -> pd.Series:
        return up.astype(int) - (down & ~up).astype(int)

    return pd.DataFrame(
        {
            "rsi": signed(
                (prev_rsi < config.RSI_OVERSOLD) & (rsi >= config.RSI_OVERSOLD),
                (prev_rsi > config.RSI_OVERBOUGHT) & (rsi <= config.RSI_OVERBOUGHT),
            ),
            "macd": signed(
                (macd.shift(1) < sig.shift(1)) & (macd > sig),
                (macd.shift(1) > sig.shift(1)) & (macd < sig),
            ),
            "bb": signed(
                (prev_close <= df["bb_lower"].shift(1)) & (close > df["bb_lower"]),
                (prev_close >= df["bb_upper"].shift(1)) & (close < df["bb_upper"]),
            ),
        },
        index=df.index,
    )


def _still_holds(rule: str, direction: int, row: pd.Series) -> bool:
    """事件觸發後,對應的狀態到最新一根是否仍成立。"""
    if rule == "rsi":
        return row["rsi"] >= config.RSI_OVERSOLD if direction == 1 else row["rsi"] <= config.RSI_OVERBOUGHT
    if rule == "macd":
        return row["macd"] > row["macd_signal"] if direction == 1 else row["macd"] < row["macd_signal"]
    return row["close"] > row["bb_lower"] if direction == 1 else row["close"] < row["bb_upper"]


def condition_status(df: pd.DataFrame, lookback: int | None = None) -> dict:
    """事件型規則只在穿越那一根給分,分數因此看不出「剛發生過」與「快要發生」。
    這裡補上兩份清單,只供顯示、不計分:

    recent  近 lookback 根內最近一次觸發、之後每一根都仍成立的事件
            (最新一根本身觸發的不列,那一根已列在判斷理由中;中途失效過
            的也不列,例如 RSI 超賣回升後又跌回 30 以下)
    near    尚未觸發、但正處於觸發前狀態的規則,例如 RSI 仍在 30 以下

    與 evaluate() 相同,一律以最後一根已收盤 K 棒為基準。
    """
    lookback = lookback or config.CONDITION_LOOKBACK
    closed = df.iloc[:-1]
    events = rule_events(closed)
    latest = closed.iloc[-1]

    recent = []
    for rule, names in EVENT_RULES.items():
        # 含最新一根一起找:最新一根若又觸發,較舊的那次已被取代
        hits = events[rule].iloc[-(lookback + 1):]
        hits = hits[hits != 0]
        if hits.empty:
            continue
        idx = hits.index[-1]
        direction = int(hits.iloc[-1])
        pos = closed.index.get_loc(idx)
        bars_ago = len(closed) - 1 - pos
        if bars_ago == 0:
            continue
        if not all(_still_holds(rule, direction, row) for _, row in closed.iloc[pos:].iterrows()):
            continue
        trigger = closed.loc[idx]
        recent.append(
            {
                "name": names[0] if direction == 1 else names[1],
                "direction": direction,
                "bars_ago": bars_ago,
                "time": trigger["timestamp"],
                "trigger_price": float(trigger["close"]),
                "change_pct": (latest["close"] / trigger["close"] - 1) * 100,
            }
        )
    recent.sort(key=lambda item: item["bars_ago"])

    near = []
    rsi = latest["rsi"]
    if rsi < config.RSI_OVERSOLD:
        near.append(
            {"direction": 1, "text": f"RSI {rsi:.1f},在 {config.RSI_OVERSOLD} 以下"
             f"(回到 {config.RSI_OVERSOLD} 以上就符合「RSI 超賣回升」)"}
        )
    elif rsi > config.RSI_OVERBOUGHT:
        near.append(
            {"direction": -1, "text": f"RSI {rsi:.1f},在 {config.RSI_OVERBOUGHT} 以上"
             f"(跌回 {config.RSI_OVERBOUGHT} 以下就符合「RSI 超買回落」)"}
        )

    if latest["close"] <= latest["bb_lower"]:
        near.append(
            {"direction": 1, "text": f"收盤在布林下軌 {formatting.format_price(latest['bb_lower'])} 以下"
             "(收回下軌以上就符合「收回布林下軌」)"}
        )
    elif latest["close"] >= latest["bb_upper"]:
        near.append(
            {"direction": -1, "text": f"收盤在布林上軌 {formatting.format_price(latest['bb_upper'])} 以上"
             "(收回上軌以下就符合「收回布林上軌」)"}
        )

    # MACD 與訊號線的差距連續縮小,代表兩線正在靠近;只描述距離,不預測會不會交叉
    gap = (closed["macd"] - closed["macd_signal"]).iloc[-4:]
    if len(gap) == 4 and gap.notna().all() and ((gap > 0).all() or (gap < 0).all()):
        if (gap.abs().diff().iloc[1:] < 0).all():
            below = gap.iloc[-1] < 0
            near.append(
                {"direction": 1 if below else -1,
                 "text": f"MACD 在訊號線{'下' if below else '上'}方,兩線差距連續 3 根縮小"
                 f"(由{'下往上' if below else '上往下'}穿越就符合「MACD {'黃金' if below else '死亡'}交叉」)"}
            )

    return {"recent": recent, "near": near}


def breakout_direction(df: pd.DataFrame, bars: int) -> int:
    """最後一根已收盤 K 棒是否突破前 bars 根(不含當根)的高低點。

    收盤 > 前高回 +1、收盤 < 前低回 −1,其餘(含 K 棒不足)回 0。
    """
    closed = df.iloc[:-1]
    if len(closed) < bars + 1:
        return 0
    window = closed.iloc[-(bars + 1):-1]
    close = closed["close"].iloc[-1]
    if close > window["high"].max():
        return 1
    if close < window["low"].min():
        return -1
    return 0


def evaluate(
    df: pd.DataFrame,
    symbol: str | None = None,
    zones: list | None = None,
    breakout_bars: int | None = None,
) -> dict:
    """依最後一根「已收盤」K 棒計算多空分數,回傳分數、標籤與觸發理由。

    傳入 symbol 且該標的列在 config.VOLUME_CONFIRM_SYMBOLS 時,
    會額外用量能確認強化或削弱價格訊號。

    breakout_bars 有給時多計一條突破前高/前低的規則(±1),只供並行模擬使用;
    LINE 通知、儀表板與主帳都不傳,分數不受影響。

    刻意不使用最新一根 K 棒(df.iloc[-1]),因為它尚未收盤 ——
    其「收盤價」其實是即時價格,會隨每一筆成交跳動。價格落在均線附近時,
    分數會在同一根 K 棒內反覆翻轉,導致通知內容與稍後查看儀表板時不一致。
    改用已收盤 K 棒後,訊號在該根 K 棒期間保持穩定,也與量能規則的基準一致。
    """
    latest = df.iloc[-2]   # 最後一根已收盤 K 棒
    prev = df.iloc[-3]     # 再前一根,供理由文字顯示穿越前的數值
    events = rule_events(df.iloc[-3:-1]).iloc[-1]

    score = 0
    reasons = []

    # RSI 超賣回升/超買回落:只在 RSI 穿回 30/70 的那根 K 棒給分。
    # 早期用「RSI < 30 就 +1」的狀態型寫法,在單邊急跌時 RSI 會連續多根停在
    # 超賣區,這個 +1 持續抵銷 EMA、Chandelier Exit 的空方分數 —— 跌得越兇
    # 分數越接近中性;反彈時 RSI 一離開超賣區,+1 消失,分數反而變得更空。
    # 改成穿越事件後,逆勢規則只在動能真的轉向時發言。
    if events["rsi"] == 1:
        score += 1
        reasons.append(
            f"RSI 超賣回升({prev['rsi']:.1f} → {latest['rsi']:.1f},穿回 {config.RSI_OVERSOLD})"
        )
    elif events["rsi"] == -1:
        score -= 1
        reasons.append(
            f"RSI 超買回落({prev['rsi']:.1f} → {latest['rsi']:.1f},跌回 {config.RSI_OVERBOUGHT})"
        )

    # MACD 黃金/死亡交叉
    if events["macd"] == 1:
        score += 1
        reasons.append("MACD 黃金交叉(MACD 線由下往上穿越訊號線)")
    elif events["macd"] == -1:
        score -= 1
        reasons.append("MACD 死亡交叉(MACD 線由上往下穿越訊號線)")

    # EMA 多頭/空頭排列
    if latest["close"] > latest["ema_fast"] > latest["ema_slow"]:
        score += 1
        reasons.append(
            f"價格站上 EMA{config.EMA_FAST} 且 EMA{config.EMA_FAST} > EMA{config.EMA_SLOW}(多頭排列)"
        )
    elif latest["close"] < latest["ema_fast"] < latest["ema_slow"]:
        score -= 1
        reasons.append(
            f"價格跌破 EMA{config.EMA_FAST} 且 EMA{config.EMA_FAST} < EMA{config.EMA_SLOW}(空頭排列)"
        )

    # 布林通道:收盤從通道外收回通道內才給分,理由同 RSI ——
    # 急跌時價格會沿著下軌走,「碰到下軌就 +1」會一路抵銷趨勢規則。
    if events["bb"] == 1:
        score += 1
        reasons.append("價格由布林下軌外收回通道內")
    elif events["bb"] == -1:
        score -= 1
        reasons.append("價格由布林上軌外收回通道內")

    # Chandelier Exit:ATR 移動停損所判定的趨勢狀態。
    # 這是狀態型規則,恆為 ±1(不會是 0),與其他「條件成立才給分」的規則不同。
    ce_dir = int(latest["ce_direction"])
    ce_stop = float(latest["ce_stop"]) if pd.notna(latest["ce_stop"]) else None
    if ce_stop is not None:
        if ce_dir == 1:
            score += 1
            reasons.append(
                f"Chandelier Exit 處於多方,停損位於 {formatting.format_price(ce_stop)}"
            )
        else:
            score -= 1
            reasons.append(
                f"Chandelier Exit 處於空方,停損位於 {formatting.format_price(ce_stop)}"
            )

    # 壓力支撐:價格接近日線級別的支撐區偏多(有機會獲得支撐),接近壓力區偏空。
    # 只採計最接近的一個區,避免多個區間重複給分。
    near_zone_info = None
    if zones:
        zone = levels.nearest_zone(zones, latest["close"])
        if zone is not None:
            kind = zone.kind(latest["close"])
            near_zone_info = {
                "kind": kind,
                "low": zone.low,
                "high": zone.high,
                "touches": zone.touches,
            }
            band = f"{formatting.format_price(zone.low)}~{formatting.format_price(zone.high)}"
            if kind == "支撐":
                score += 1
                reasons.append(f"接近日線支撐區 {band}(歷史測試 {zone.touches} 次)")
            else:
                score -= 1
                reasons.append(f"接近日線壓力區 {band}(歷史測試 {zone.touches} 次)")

    # 突破前高/前低(只供並行模擬)。放在量能確認之前,放量突破會再加強,與回測一致
    if breakout_bars:
        direction = breakout_direction(df, breakout_bars)
        score += direction
        if direction:
            reasons.append(f"收盤{'突破' if direction == 1 else '跌破'}前 {breakout_bars} 根{'高' if direction == 1 else '低'}點")

    # 量能確認:量能沒有方向性,所以不獨立給分,而是調整既有價格訊號的強度。
    # 與價格規則同樣取最後一根已收盤 K 棒 —— 未收盤那根的成交量只累積了一部分,
    # 拿它跟完整 K 棒的均量相比會系統性地誤判為縮量。
    volume_ratio = None
    if symbol in config.VOLUME_CONFIRM_SYMBOLS and score != 0:
        ratio = latest["volume_ratio"]
        if pd.notna(ratio):
            volume_ratio = float(ratio)
            direction = 1 if score > 0 else -1
            if volume_ratio >= config.VOLUME_SURGE_RATIO:
                score += direction
                reasons.append(
                    f"成交量為均量的 {volume_ratio:.2f} 倍(放量),量價配合,訊號加強"
                )
            elif volume_ratio <= config.VOLUME_DRY_RATIO:
                score -= direction
                reasons.append(
                    f"成交量僅均量的 {volume_ratio:.2f} 倍(縮量),推力不足,訊號減弱"
                )

    if not reasons:
        reasons.append("目前沒有任何指標觸發訊號條件")

    return {
        "score": score,
        "label": _label_for_score(score),
        "reasons": reasons,
        # price 為訊號所依據的已收盤 K 棒收盤價;live_price 為當前形成中 K 棒的
        # 即時價格。兩者會有落差,顯示時需清楚區分以免誤解訊號的時間基準。
        "price": latest["close"],
        "live_price": df["close"].iloc[-1],
        "candle_time": latest["timestamp"],
        "rsi": latest["rsi"],
        "macd": latest["macd"],
        "macd_signal": latest["macd_signal"],
        "ema_fast": latest["ema_fast"],
        "ema_slow": latest["ema_slow"],
        "volume_ratio": volume_ratio,
        "near_zone": near_zone_info,
        "ce_direction": ce_dir,
        "ce_stop": ce_stop,
    }
