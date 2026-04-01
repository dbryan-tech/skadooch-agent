"""Pure-Python technical indicator library.

No numpy/pandas dependency — keeps the runtime lean and fast.
Each function takes raw price lists and returns computed values.
"""

from __future__ import annotations

from math import sqrt
from statistics import mean


def compute_sma(prices: list[float], period: int) -> float:
    """Simple Moving Average over the last `period` values."""
    if len(prices) < period:
        return prices[-1] if prices else 0.0
    return mean(prices[-period:])


def compute_ema(prices: list[float], period: int) -> float:
    """Exponential Moving Average over the full series."""
    if not prices:
        return 0.0
    if len(prices) < period:
        return mean(prices)
    multiplier = 2.0 / (period + 1)
    ema = mean(prices[:period])
    for price in prices[period:]:
        ema = (price - ema) * multiplier + ema
    return ema


def compute_ema_series(prices: list[float], period: int) -> list[float]:
    """Full EMA series for MACD computation."""
    if not prices:
        return []
    if len(prices) < period:
        return [mean(prices)] * len(prices)
    multiplier = 2.0 / (period + 1)
    ema = mean(prices[:period])
    result = [ema]
    for price in prices[period:]:
        ema = (price - ema) * multiplier + ema
        result.append(ema)
    return result


def compute_rsi(prices: list[float], period: int = 14) -> float:
    """Relative Strength Index (Wilder's smoothing).

    Returns a value between 0 and 100.
    - RSI > 70 → overbought
    - RSI < 30 → oversold
    """
    if len(prices) < period + 1:
        return 50.0  # neutral when insufficient data

    changes = [prices[i] - prices[i - 1] for i in range(1, len(prices))]

    gains = [max(c, 0.0) for c in changes[:period]]
    losses = [abs(min(c, 0.0)) for c in changes[:period]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    for change in changes[period:]:
        gain = max(change, 0.0)
        loss = abs(min(change, 0.0))
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 4)


def compute_bollinger_bands(
    prices: list[float], period: int = 20, num_std: float = 2.0
) -> tuple[float, float, float, float]:
    """Bollinger Bands.

    Returns (middle, upper, lower, bandwidth).
    - Price near lower band + low RSI → mean reversion buy
    - Price near upper band + high RSI → potential reversal
    - Narrow bandwidth → squeeze, potential breakout
    """
    if len(prices) < period:
        mid = prices[-1] if prices else 0.0
        return mid, mid, mid, 0.0

    window = prices[-period:]
    mid = mean(window)
    variance = sum((p - mid) ** 2 for p in window) / period
    std = sqrt(variance)
    upper = mid + num_std * std
    lower = mid - num_std * std
    bandwidth = (upper - lower) / mid if mid else 0.0
    return round(mid, 6), round(upper, 6), round(lower, 6), round(bandwidth, 6)


def compute_macd(
    prices: list[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[float, float, float]:
    """MACD (Moving Average Convergence Divergence).

    Returns (macd_line, signal_line, histogram).
    - Histogram > 0 and rising → bullish momentum
    - Histogram < 0 and falling → bearish momentum
    - Histogram crosses zero → trend reversal signal
    """
    if len(prices) < slow + signal:
        return 0.0, 0.0, 0.0

    fast_ema_series = compute_ema_series(prices, fast)
    slow_ema_series = compute_ema_series(prices, slow)

    # Align the two series (slow starts later)
    offset = len(fast_ema_series) - len(slow_ema_series)
    macd_series = [
        fast_ema_series[offset + i] - slow_ema_series[i]
        for i in range(len(slow_ema_series))
    ]

    if len(macd_series) < signal:
        macd_line = macd_series[-1] if macd_series else 0.0
        return round(macd_line, 6), 0.0, round(macd_line, 6)

    signal_ema_series = compute_ema_series(macd_series, signal)
    macd_line = macd_series[-1]
    signal_line = signal_ema_series[-1]
    histogram = macd_line - signal_line
    return round(macd_line, 6), round(signal_line, 6), round(histogram, 6)


def compute_atr(
    highs: list[float], lows: list[float], closes: list[float], period: int = 14
) -> float:
    """Average True Range — volatility measure.

    Used for:
    - Dynamic stop-loss placement (e.g., 2× ATR below entry)
    - Position sizing (smaller positions when ATR is high)
    """
    if len(closes) < 2 or len(highs) < 2 or len(lows) < 2:
        return 0.0

    true_ranges: list[float] = []
    for i in range(1, min(len(highs), len(lows), len(closes))):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        true_ranges.append(tr)

    if len(true_ranges) < period:
        return round(mean(true_ranges), 6) if true_ranges else 0.0

    atr = mean(true_ranges[:period])
    for tr in true_ranges[period:]:
        atr = (atr * (period - 1) + tr) / period
    return round(atr, 6)


def compute_vwap(prices: list[float], volumes: list[float]) -> float:
    """Volume-Weighted Average Price.

    Institutional price level — price above VWAP suggests bullish bias.
    """
    if not prices or not volumes or len(prices) != len(volumes):
        return prices[-1] if prices else 0.0
    total_volume = sum(volumes)
    if total_volume == 0:
        return prices[-1]
    return round(sum(p * v for p, v in zip(prices, volumes)) / total_volume, 6)


def compute_order_book_imbalance(
    bid_volumes: list[float], ask_volumes: list[float]
) -> float:
    """Order book bid/ask volume imbalance.

    Returns a value between -1 (all asks) and +1 (all bids).
    - > 0.3 → buying pressure, bullish
    - < -0.3 → selling pressure, bearish
    """
    total_bids = sum(bid_volumes) if bid_volumes else 0.0
    total_asks = sum(ask_volumes) if ask_volumes else 0.0
    total = total_bids + total_asks
    if total == 0:
        return 0.0
    return round((total_bids - total_asks) / total, 4)


def compute_volume_surge(
    volumes: list[float], period: int = 20, threshold: float = 2.0
) -> tuple[bool, float]:
    """Detect volume surge relative to recent average.

    Returns (is_surge, surge_ratio).
    Volume surge + price breakout → strong continuation signal.
    """
    if len(volumes) < period + 1:
        return False, 1.0
    avg_volume = mean(volumes[-period - 1 : -1])
    if avg_volume == 0:
        return False, 1.0
    ratio = volumes[-1] / avg_volume
    return ratio >= threshold, round(ratio, 4)


def compute_stochastic_rsi(prices: list[float], period: int = 14, smooth: int = 3) -> float:
    """Stochastic RSI — RSI of RSI for more sensitive overbought/oversold.

    Returns 0-100. More responsive than regular RSI.
    O(n) implementation using incremental RSI computation.
    """
    if len(prices) < period * 2:
        return 50.0

    # Compute full RSI series incrementally (O(n) instead of O(n²))
    changes = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains = [max(c, 0.0) for c in changes[:period]]
    losses = [abs(min(c, 0.0)) for c in changes[:period]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    rsi_values: list[float] = []
    # First RSI value
    if avg_loss == 0:
        rsi_values.append(100.0)
    else:
        rs = avg_gain / avg_loss
        rsi_values.append(round(100.0 - (100.0 / (1.0 + rs)), 4))

    # Remaining RSI values using Wilder's smoothing
    for change in changes[period:]:
        gain = max(change, 0.0)
        loss = abs(min(change, 0.0))
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0:
            rsi_values.append(100.0)
        else:
            rs = avg_gain / avg_loss
            rsi_values.append(round(100.0 - (100.0 / (1.0 + rs)), 4))

    if len(rsi_values) < period:
        return 50.0

    window = rsi_values[-period:]
    rsi_min = min(window)
    rsi_max = max(window)
    if rsi_max == rsi_min:
        return 50.0
    return round(((rsi_values[-1] - rsi_min) / (rsi_max - rsi_min)) * 100, 4)


def compute_adx(
    highs: list[float], lows: list[float], closes: list[float], period: int = 14
) -> float:
    """Average Directional Index — trend strength indicator.

    - ADX > 25 → strong trend (use trend-following)
    - ADX < 20 → weak trend (use mean reversion or stay flat)
    """
    n = min(len(highs), len(lows), len(closes))
    if n < period + 1:
        return 0.0

    plus_dm: list[float] = []
    minus_dm: list[float] = []
    tr_list: list[float] = []

    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(max(up, 0.0) if up > down else 0.0)
        minus_dm.append(max(down, 0.0) if down > up else 0.0)
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        tr_list.append(tr)

    if len(tr_list) < period:
        return 0.0

    smoothed_plus = sum(plus_dm[:period])
    smoothed_minus = sum(minus_dm[:period])
    smoothed_tr = sum(tr_list[:period])

    dx_values: list[float] = []
    for i in range(period, len(tr_list)):
        smoothed_plus = smoothed_plus - (smoothed_plus / period) + plus_dm[i]
        smoothed_minus = smoothed_minus - (smoothed_minus / period) + minus_dm[i]
        smoothed_tr = smoothed_tr - (smoothed_tr / period) + tr_list[i]

        if smoothed_tr == 0:
            continue
        plus_di = (smoothed_plus / smoothed_tr) * 100
        minus_di = (smoothed_minus / smoothed_tr) * 100
        di_sum = plus_di + minus_di
        if di_sum == 0:
            continue
        dx_values.append(abs(plus_di - minus_di) / di_sum * 100)

    if len(dx_values) < period:
        return round(mean(dx_values), 4) if dx_values else 0.0

    adx = mean(dx_values[:period])
    for dx in dx_values[period:]:
        adx = (adx * (period - 1) + dx) / period
    return round(adx, 4)


def compute_obv(prices: list[float], volumes: list[float]) -> float:
    """On-Balance Volume — confirms price moves with volume.

    Rising OBV + rising price → strong bullish confirmation.
    Falling OBV + rising price → divergence, potential reversal.
    Returns normalized OBV trend: positive = accumulation, negative = distribution.
    """
    if len(prices) < 2 or len(volumes) < 2 or len(prices) != len(volumes):
        return 0.0

    obv = 0.0
    obv_values: list[float] = [0.0]
    for i in range(1, len(prices)):
        if prices[i] > prices[i - 1]:
            obv += volumes[i]
        elif prices[i] < prices[i - 1]:
            obv -= volumes[i]
        obv_values.append(obv)

    # Normalize: return slope of OBV over last N bars as a trend signal
    if len(obv_values) < 5:
        return round(obv_values[-1] / max(sum(volumes), 1.0), 6)

    recent = obv_values[-5:]
    slope = (recent[-1] - recent[0]) / max(abs(recent[0]), 1.0)
    return round(slope, 6)


def compute_ichimoku_cloud(
    highs: list[float], lows: list[float], tenkan_period: int = 9, kijun_period: int = 26
) -> tuple[float, float, float]:
    """Simplified Ichimoku Cloud — provides support/resistance and trend.

    Returns (tenkan_sen, kijun_sen, cloud_top).
    - Price above cloud → bullish
    - Price below cloud → bearish
    - Tenkan > Kijun → bullish crossover
    """
    n = min(len(highs), len(lows))
    if n < tenkan_period:
        mid = (highs[-1] + lows[-1]) / 2 if highs and lows else 0.0
        return mid, mid, mid

    # Tenkan-sen (Conversion Line): (highest high + lowest low) / 2 over tenkan_period
    tenkan_high = max(highs[-tenkan_period:])
    tenkan_low = min(lows[-tenkan_period:])
    tenkan_sen = (tenkan_high + tenkan_low) / 2

    # Kijun-sen (Base Line): (highest high + lowest low) / 2 over kijun_period
    kijun_window = min(kijun_period, n)
    kijun_high = max(highs[-kijun_window:])
    kijun_low = min(lows[-kijun_window:])
    kijun_sen = (kijun_high + kijun_low) / 2

    # Senkou Span A (Leading Span A): (Tenkan + Kijun) / 2
    senkou_a = (tenkan_sen + kijun_sen) / 2

    return round(tenkan_sen, 6), round(kijun_sen, 6), round(senkou_a, 6)


def compute_heikin_ashi(
    opens: list[float],
    highs: list[float],
    lows: list[float],
    closes: list[float],
) -> tuple[float, float, float, float]:
    """Return the latest Heikin Ashi candle as (open, high, low, close)."""
    count = min(len(opens), len(highs), len(lows), len(closes))
    if count == 0:
        return 0.0, 0.0, 0.0, 0.0

    ha_close = (opens[0] + highs[0] + lows[0] + closes[0]) / 4
    ha_open = (opens[0] + closes[0]) / 2
    ha_high = max(highs[0], ha_open, ha_close)
    ha_low = min(lows[0], ha_open, ha_close)

    for index in range(1, count):
        current_close = (opens[index] + highs[index] + lows[index] + closes[index]) / 4
        current_open = (ha_open + ha_close) / 2
        current_high = max(highs[index], current_open, current_close)
        current_low = min(lows[index], current_open, current_close)
        ha_open = current_open
        ha_close = current_close
        ha_high = current_high
        ha_low = current_low

    return round(ha_open, 6), round(ha_high, 6), round(ha_low, 6), round(ha_close, 6)


def compute_bb_squeeze(prices: list[float], period: int = 20, squeeze_lookback: int = 40) -> bool:
    """Detects if Bollinger Band width is in a historic squeeze.
    
    Checks if the current bandwidth is exactly at or near the 40-period minimum.
    Signals impending explosive volatility breakouts.
    """
    if len(prices) < period + squeeze_lookback:
        return False
        
    bandwidths = []
    # Calculate rolling bandwidth over the lookback window
    for i in range(len(prices) - squeeze_lookback, len(prices) + 1):
        window = prices[i - period: i]
        if not window:
            continue
        mid = mean(window)
        variance = sum((p - mid) ** 2 for p in window) / period
        std = sqrt(variance)
        bw = (2 * 2.0 * std) / mid if mid else 0.0
        bandwidths.append(bw)
        
    if len(bandwidths) < squeeze_lookback:
        return False
        
    current_bw = bandwidths[-1]
    lowest_bw = min(bandwidths[:-1])
    return current_bw <= (lowest_bw * 1.05) and current_bw > 0.0001
