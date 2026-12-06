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


def evaluate(
    df: pd.DataFrame,
    symbol: str | None = None,
    zones: list | None = None,
) -> dict:
    """依最後一根「已收盤」K 棒計算多空分數,回傳分數、標籤與觸發理由。

    傳入 symbol 且該標的列在 config.VOLUME_CONFIRM_SYMBOLS 時,
    會額外用量能確認強化或削弱價格訊號。

    刻意不使用最新一根 K 棒(df.iloc[-1]),因為它尚未收盤 ——
    其「收盤價」其實是即時價格,會隨每一筆成交跳動。價格落在均線附近時,
    分數會在同一根 K 棒內反覆翻轉,導致通知內容與稍後查看儀表板時不一致。
    改用已收盤 K 棒後,訊號在該根 K 棒期間保持穩定,也與量能規則的基準一致。
    """
    latest = df.iloc[-2]   # 最後一根已收盤 K 棒
    prev = df.iloc[-3]     # 再前一根,供 RSI、MACD、布林判斷是否發生穿越

    score = 0
    reasons = []

    # RSI 超賣回升/超買回落:只在 RSI 穿回 30/70 的那根 K 棒給分。
    # 早期用「RSI < 30 就 +1」的狀態型寫法,在單邊急跌時 RSI 會連續多根停在
    # 超賣區,這個 +1 持續抵銷 EMA、Chandelier Exit 的空方分數 —— 跌得越兇
    # 分數越接近中性;反彈時 RSI 一離開超賣區,+1 消失,分數反而變得更空。
    # 改成穿越事件後,逆勢規則只在動能真的轉向時發言。
    if prev["rsi"] < config.RSI_OVERSOLD <= latest["rsi"]:
        score += 1
        reasons.append(
            f"RSI 超賣回升({prev['rsi']:.1f} → {latest['rsi']:.1f},穿回 {config.RSI_OVERSOLD})"
        )
    elif prev["rsi"] > config.RSI_OVERBOUGHT >= latest["rsi"]:
        score -= 1
        reasons.append(
            f"RSI 超買回落({prev['rsi']:.1f} → {latest['rsi']:.1f},跌回 {config.RSI_OVERBOUGHT})"
        )

    # MACD 黃金/死亡交叉
    golden_cross = prev["macd"] < prev["macd_signal"] and latest["macd"] > latest["macd_signal"]
    death_cross = prev["macd"] > prev["macd_signal"] and latest["macd"] < latest["macd_signal"]
    if golden_cross:
        score += 1
        reasons.append("MACD 黃金交叉(MACD 線由下往上穿越訊號線)")
    elif death_cross:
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
    if prev["close"] <= prev["bb_lower"] and latest["close"] > latest["bb_lower"]:
        score += 1
        reasons.append("價格由布林下軌外收回通道內")
    elif prev["close"] >= prev["bb_upper"] and latest["close"] < latest["bb_upper"]:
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
