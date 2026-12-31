"""Kanal + FVG (M15) sinov usuli. Faqat adminga, haqiqiy signal emas.

Ikki ko‘tarilgan tub va ikki cho‘qqidan kanal, ikkinchi tubdan keyingi FVG ga limit kirish,
SL — FVG ortida 0.5 ATR, TP — kanalning qarama-qarshi chizig‘i. SELL — teskarisi.
"""
from datetime import timedelta

P = 3                # cho‘qqi/tub: har tomonda shuncha sham
DIST = 1.5           # FVG kanal chizig‘idan ko‘pi bilan shuncha ATR uzoqda
BUF = 0.5            # SL zaxirasi, ATR
TF = timedelta(minutes=15)
TTL = 48 * TF        # limit order shuncha kutadi


def _side(c: list, side: int) -> dict | None:
    # sell = narxlari teskari (manfiy) qilingan buy
    b = c if side > 0 else [[t, -o, -l, -h, -cl] for t, o, h, l, cl in c]
    highs, lows, used, last = [], [], None, len(b) - 1
    for n in range(P * 2, len(b)):
        j = n - P
        w = b[j - P:n + 1]
        if b[j][2] == max(x[2] for x in w):
            highs.append(j)
        if b[j][3] == min(x[3] for x in w):
            lows.append(j)
        if len(highs) < 2 or len(lows) < 2:
            continue
        l1, l2, h = lows[-2], lows[-1], highs[-1]
        if (l1, l2) == used or not (b[l2][3] > b[l1][3] and h > l2 and b[h][2] > b[highs[-2]][2]):
            continue
        m = (b[l2][3] - b[l1][3]) / (l2 - l1)
        line = b[l2][3] + m * (n - l2)
        atr = sum(x[2] - x[3] for x in b[n - 13:n + 1]) / 14
        gaps = [(b[i - 1][2], b[i + 1][3]) for i in range(l2 + 1, n) if b[i + 1][3] > b[i - 1][2]]
        if not gaps:
            continue
        lo, hi = min(gaps, key=lambda g: abs(g[1] - line))
        if abs(hi - line) > DIST * atr:
            continue
        used = (l1, l2)
        if n != last:
            continue
        entry, sl = hi, lo - BUF * atr
        k = max(range(l1, n + 1), key=lambda i: b[i][2] - m * (i - l1))
        tp = b[k][2] + m * (n - k)
        t = b[n][0]
        if b[n][4] <= entry or entry - sl < 1.0 or tp - entry < entry - sl:
            return None
        if t.weekday() >= 5 or not 7 <= t.hour < 20:
            return None
        return {"side": "BUY" if side > 0 else "SELL", "entry": round(side * entry, 2),
                "sl": round(side * sl, 2), "tp": round(side * tp, 2)}
    return None


def scan(candles: list[dict]) -> dict | None:
    """Oxirgi yopilgan M15 shamda paydo bo‘lgan setup (yoki None)."""
    c = [[x["t"], x["o"], x["h"], x["l"], x["c"]] for x in candles]
    return _side(c, 1) or _side(c, -1)


def follow(trade: dict, bars: list[tuple], born) -> tuple[str | None, float | None, object]:
    """(natija, chiqish narxi, to‘lgan vaqt). bars: (ochilish vaqti, o, h, l) M1, born dan boshlab.

    Natija: TP, SL, BEKOR (order to‘lmadi) yoki None (hali davom etyapti).
    """
    s = 1 if trade["side"] == "BUY" else -1
    entry, sl, tp = (s * trade[k] for k in ("entry", "sl", "tp"))
    filled = trade.get("filled")
    for t, o, h, l in bars:
        o, h, l = (o, h, l) if s > 0 else (-o, -l, -h)
        if filled is None:
            if t - born > TTL or h >= tp:
                return "BEKOR", None, None
            if l <= entry:
                filled = t
                if l <= sl:
                    return "SL", s * sl, filled
        elif t > filled:
            if l <= sl:
                return "SL", s * min(sl, o), filled
            if h >= tp:
                return "TP", s * tp, filled
    return None, None, filled
