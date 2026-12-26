"""集中管理追蹤幣種、時框與技術指標參數。"""

import os

# 使用 OKX:Binance(451)與 Bybit(403)會封鎖雲端主機 IP,
# OKX 實測可從 GitHub Actions / Streamlit Cloud 存取,且有股票永續合約。
# symbol 格式為 ccxt 慣例,":USDT" 後綴代表永續合約(perpetual swap)。
#
# SYMBOLS 是儀表板顯示的完整清單;ALERT_SYMBOLS 與 DIGEST_SYMBOLS 是其中會發 LINE
# 通知的子集。分開是因為 LINE 免費額度每月僅 200 則,標的越多通知越多,
# 全部都通知會超量。不通知的標的仍可隨時打開儀表板查看。
SYMBOLS = [
    "BTC/USDT",         # 比特幣(現貨)
    "ETH/USDT",         # 以太幣(現貨)
    "MU/USDT:USDT",     # 美光科技
    "QQQ/USDT:USDT",    # 納斯達克100 ETF
    "MRVL/USDT:USDT",   # Marvell
    "DRAM/USDT:USDT",   # DRAM 記憶體指數
    "NVDA/USDT:USDT",   # NVIDIA
    "TSLA/USDT:USDT",   # Tesla
    "AAPL/USDT:USDT",   # Apple
    "GOOGL/USDT:USDT",  # Alphabet A 股(OKX 無 GOOG,GOOGL 為有投票權的股別)
    "COIN/USDT:USDT",   # Coinbase
    "SPCX/USDT:USDT",   # OKX 上架的 SPCX 合約
]

# 每小時檢查、訊號一有變化就發 LINE 的標的。
ALERT_SYMBOLS = [
    "BTC/USDT",
    "ETH/USDT",
]

# 股票早報:這些標的不即時通知,改成每天早上整理成一則。
# 美股盤中(台灣 21:30–05:00)大半落在夜間靜音時段,即時通知多半發在休市的時候:
# 2026-09-27 ~ 12-26 實際發出的 172 次股票通知,只有 38 次在盤中,41 次在週末或假日。
DIGEST_SYMBOLS = [
    "MU/USDT:USDT",
    "QQQ/USDT:USDT",
    "MRVL/USDT:USDT",
    "DRAM/USDT:USDT",
]

# 早報的發送時間(台灣時間)。這時間之後的第一次執行就發,發送失敗時下一次執行會再試,
# 到 DIGEST_DEADLINE 為止;前一晚美股沒開盤(週日、週一和美股假日隔天)就不發。
# 每小時的排程在第 2 分執行,對不上 08:55,所以由 workflow 的 digest-timer 等到那時再執行一次。
DIGEST_TIME = "08:55"
DIGEST_DEADLINE = "12:00"

# K 線時框(1 小時)
# 與每小時檢查一次的排程對齊,每次檢查剛好有一根新收盤的 K 棒。
# 這是 LINE 通知所用的時框;儀表板可另行切換,不影響通知。
TIMEFRAME = "1h"

# 儀表板可切換的時框選項
DASHBOARD_TIMEFRAMES = ["1h", "4h", "1d"]

# 顯示時區。交易所回傳的時間戳為 UTC,抓取後即轉為此時區,
# 因此 K 線圖橫軸與所有時間標示都是這個時區的時間。
DISPLAY_TIMEZONE = "Asia/Taipei"

# 每次抓取的 K 線根數(需足夠計算 EMA50 等指標的暖機期)
OHLCV_LIMIT = 200

# 指標參數
RSI_PERIOD = 14
RSI_OVERSOLD = 30
RSI_OVERBOUGHT = 70

EMA_FAST = 20
EMA_SLOW = 50

MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9

BB_PERIOD = 20
BB_STD = 2

# Chandelier Exit(ATR 移動停損)。
# LeBeau 的原始建議值 22 是針對日線 —— 22 根日線約等於一個交易月,
# 停損緩衝反映的是「近一個月的波動範圍」。
#
# 直接把 22 套到 1 小時線會失去這個用意:22 根只有不到一天,停損線
# 反映的是昨天到今天的價格結構,而非一段有意義的趨勢。因此期數隨時框
# 縮放,讓各時框都涵蓋相當長度的時間。
CE_PERIOD_BY_TIMEFRAME = {
    "1h": 72,   # 3 天
    "4h": 42,   # 一週
    "1d": 22,   # 一個月(原始建議值)
}
CE_PERIOD_DEFAULT = 22
CE_MULTIPLIER = 3.0
# 以收盤價而非最高/最低價取極值,較不受長影線影響(everget 版本的預設)
CE_USE_CLOSE = True


def ce_period(timeframe: str) -> int:
    """取得該時框對應的 Chandelier Exit 期數。"""
    return CE_PERIOD_BY_TIMEFRAME.get(timeframe, CE_PERIOD_DEFAULT)


# Squeeze Momentum(John Carter 的 TTM Squeeze,LazyBear 移植版)。
# 布林通道量測統計波動(標準差)、肯特納通道量測實際波動(真實區間);
# 布林縮進肯特納內代表波動壓縮,價格被壓在極窄範圍,後續常見波動放大。
# 此指標僅供參考,不納入計分 —— 擠壓本身沒有方向性,它回答的是
# 「現在是盤整還是趨勢」,與其他判斷多空的規則性質不同。
SQZ_BB_PERIOD = 20
SQZ_BB_MULT = 2.0
SQZ_KC_PERIOD = 20
SQZ_KC_MULT = 1.5

# 量能確認參數
# 量能本身沒有方向性,因此不當作獨立訊號,而是用來強化或削弱既有的價格訊號:
# 放量代表這個方向有籌碼支撐,縮量則代表推力不足、訊號存疑。
VOLUME_MA_PERIOD = 20        # 均量計算期數
VOLUME_SURGE_RATIO = 1.5     # 達均量幾倍視為放量
VOLUME_DRY_RATIO = 0.7       # 低於均量幾倍視為縮量

# 只有這些標的套用量能確認。
# 股票永續合約(MU/QQQ/MRVL/DRAM)追蹤的美股有開收盤時段,休市時量能會大幅萎縮,
# 用混合開盤與休市 K 棒算出的均量當基準會失真,量能規則會淪為偵測「美股是否開盤」,
# 因此僅對 24 小時連續交易的加密貨幣套用。
VOLUME_CONFIRM_SYMBOLS = ["BTC/USDT", "ETH/USDT"]

# 壓力支撐參數
# 用日線找主要區間、1 小時看價格接近時的反應,是搭配短線操作的標準組合。
# 高時框的區間累積了更多成交與時間,比低時框的價位更受重視;時框太短則雜訊過多,
# 到處都是「支撐」反而失去參考價值。
SR_TIMEFRAME = "1d"
SR_LOOKBACK = 120            # 取幾根日線,約半年
SR_PIVOT_WINDOW = 3          # 前後各幾根都不越過,才算擺動高低點
SR_CLUSTER_PCT = 1.5         # 相距多少 % 以內的轉折點視為同一區
SR_MIN_TOUCHES = 2           # 至少被測試幾次才算有效區間
SR_NEAR_PCT = 1.0            # 現價距離區間多少 % 以內算「接近」
SR_MAX_ZONES = 6             # 最多保留離現價最近的幾個區
# 距離現價超過此 % 的區間一律捨棄。除了短期內碰不到、參考價值低之外,
# 也用來擋掉合約規格變更造成的假區間 —— 例如 SPCX 曾在 2026 年 6 月重設
# 換算基準,價格由二千餘跌至一百餘,變更前的歷史價位與現價並非同一基準。
SR_MAX_DISTANCE_PCT = 25.0

# 儀表板「最近觸發、仍成立」往回找幾根 K 棒。
# 事件型規則只在穿越那一根給分,下一根分數就歸零;這份清單讓使用者看得到
# 最近發生過、狀態仍成立的事件。只供顯示,不影響計分與通知。
CONDITION_LOOKBACK = 20

# 訊號對答案(回測):用過去的 K 線逐根重算分數,看分數出現之後價格怎麼走。
# 抓 1h 2000 根約 9 秒、重算約 5 秒,因此儀表板只在選了標的之後才計算並快取。
BACKTEST_BARS = {"1h": 2000, "4h": 1500, "1d": 1000}   # 約 83 天 / 250 天 / 2.7 年
BACKTEST_WARMUP = 100        # 前幾根指標尚未暖機(EMA50、CE 72 根),不計入
BACKTEST_DAILY_BARS = 1200   # 壓力支撐所需的日線根數(涵蓋回測期間再加 SR_LOOKBACK)
# 每個時框看幾根之後的漲跌,以及顯示名稱
BACKTEST_HORIZONS = {
    "1h": [(4, "4 小時後"), (24, "24 小時後")],
    "4h": [(6, "1 天後"), (18, "3 天後")],
    "1d": [(3, "3 天後"), (7, "7 天後")],
}

# 通知門檻:分數絕對值達到此值才發送 LINE 通知。
# 設為 3 表示需要三條規則同時指向同一方向。
#
# 門檻隨規則數量調整過:Chandelier Exit 是狀態型規則,恆為 ±1 而非條件成立
# 才給分,加入後幾乎每個標的隨時都帶 1 分,湊到 2 分變得過於容易。
# 回溯實測每月通知量:門檻 2 約 456 則(超出 LINE 免費額度 200 則的兩倍以上)、
# 門檻 3 約 93 則、門檻 4 約 3 則。
ALERT_MIN_SCORE = 3

# 通知冷卻時間(小時):與該標的上一則通知相同的標籤,這段時間內不再重發。
# 趨勢行情中分數會隨量能在 ±2 與 ±3 之間來回,每次回到 ±3 都算「訊號改變」,
# 同一個「強烈做空」一天可能被推播好幾次。只比對上一則通知:中間若已翻成
# 反方向並通知過,再翻回來仍會通知,因為方向確實又變了。
#
# 回溯 6 個通知標的近 9 天(含 2026-12 初的急跌,波動偏高)、門檻 3:
# 無冷卻約 194 則/月、6 小時約 181、12 小時約 135、24 小時約 99。
#
# 設為 0 即關閉冷卻(目前設定)。無冷卻時在波動大的期間會逼近 LINE 每月
# 200 則的額度;額度用完後當月剩下的通知都送不出去。
ALERT_COOLDOWN_HOURS = 0

# 夜間靜音(台灣時間,含頭不含尾):這段時間排程照跑、自動交易照做,
# 但不發 LINE。訊號通知整段略過、狀態不動,早上第一次執行時與入夜前比較,
# 訊號若已改變就照常通知;夜間的交易暫存起來,附在早上第一則通知裡。
QUIET_HOURS = (0, 8)


def is_quiet_hour(hour: int) -> bool:
    start, end = QUIET_HOURS
    return start <= hour < end


# ===== 合約自動交易(auto_trader.py)=====
#
# 模式由環境變數 TRADE_MODE 決定,不寫在這裡:
#   paper(預設)只模擬,不送任何訂單到交易所
#   off           完全不執行
#   live          實盤 —— 尚未實作,設了也會拒絕執行
# 切成實盤必須由使用者自己在 GitHub 設定,程式預設永遠是模擬。

# 交易的標的(訊號沿用 OKX 現貨 K 線,和合約價格相近但不完全相同)
TRADE_SYMBOLS = ["BTC/USDT", "ETH/USDT"]

# 開倉門檻:分數 ≥ 此值開多、≤ 負值開空。與 LINE 通知門檻(ALERT_MIN_SCORE)各自獨立,
# 所以收到「強烈做多/做空」(3 分起)通知時不一定會開倉。
#
# 2021-01 ~ 2026-12 BTC、ETH 1h 回測(每筆倉位 30 USDT,已扣手續費、未計資金費率與滑價):
# 門檻 3 共 2441 筆、淨 −22.4 USDT;門檻 4 共 1110 筆、淨 +34.9 USDT。
# 門檻 4 的 95% 區間仍跨過 0,不能排除是運氣,請繼續用模擬觀察。
TRADE_ENTRY_SCORE = 4

# ---------- 並行模擬:突破規則 ----------
# 另開一本模擬帳,與上面的 4 分規則同時跑、互不影響,用來比較哪個較好。
# 計分多一條:1 小時收盤突破前 BREAKOUT_BARS 根(不含當根)的最高價 +1、
# 跌破最低價 −1,只在突破的那一根給分;開倉門檻改用 BREAKOUT_ENTRY_SCORE。
# 停損、平倉、倉位大小與風控都和主帳相同。不影響 LINE 通知與儀表板的分數。
#
# 2021-01 ~ 2026-12 回測:395 筆、淨 +93.1 USDT(同期 4 分規則 1115 筆、+46.9)。
# 但這是試過 42 種組合後挑出來的,還不能排除是運氣,所以先並行觀察。
BREAKOUT_BARS = 168        # 7 天的 1 小時 K 棒;需小於 OHLCV_LIMIT − 1
BREAKOUT_ENTRY_SCORE = 5

TRADE_LEVERAGE = 3            # 逐倉槓桿倍數
TRADE_MARGIN_USDT = 10.0      # 每筆投入的保證金,倉位價值 = 保證金 × 槓桿
TRADE_STOP_LOSS_PCT = 4.0     # 價格反向幾 % 停損;3 倍槓桿下約虧掉保證金的 12%
TRADE_FEE_RATE = 0.0006       # 單邊手續費率(合約 taker 0.06%,實際以帳戶等級為準)

# 風控
TRADE_MAX_ENTRIES_PER_DAY = 4  # 每天(台灣時間)最多開幾次倉,平倉不受限
# 累計已實現虧損達此金額即停止開新倉(既有倉位仍照常停損、平倉)。
# 要恢復就把數字調高,不需另外清除狀態。
TRADE_MAX_LOSS_USDT = 20.0

# 儀表板讀取模擬交易紀錄與通知成績單的位置:排程把 trade_log.json、alert_log.json
# 推到 trade-log 分支。raw.githubusercontent.com 本身有約 5 分鐘快取,儀表板看到的
# 會稍有延遲。本機測試可用同名的環境變數指向其他位置。
_LOG_BRANCH_URL = "https://raw.githubusercontent.com/hannashow/crypto-signals-dashboard/trade-log"
TRADE_LOG_URL = os.environ.get("TRADE_LOG_URL") or f"{_LOG_BRANCH_URL}/trade_log.json"
ALERT_LOG_URL = os.environ.get("ALERT_LOG_URL") or f"{_LOG_BRANCH_URL}/alert_log.json"
