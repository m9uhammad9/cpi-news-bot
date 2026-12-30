"""Zona usuli: M15 da struktura yorilishi, narxning zonaga qaytishi, M1 da tasdiq, TP = 2 x SL.

Holat saqlanmaydi: har safar oxirgi bir necha kunlik M1 shamlar qaytadan o'qiladi.
"""
from datetime import datetime

TF_SEC = 15 * 60
SWING = 3          # cho'qqi/tub: har tomonda shuncha sham
LOOKBACK = 30      # zona shamini qidirish oralig'i (M15)
BUFFER = 1.0       # SL uchun zaxira, $
MIN_RISK = 0.5     # $
RR = 2
ZONE_TTL = 2 * 86400
FRESH = 3          # tasdiq oxirgi shuncha shamdan birida bo'lsa ham signal beriladi


def scan(bars: list[dict], start_hour: int = 7, end_hour: int = 20) -> tuple[dict | None, str | None]:
    """(signal, kutilayotgan tomon). bars: ts (sham yopilish vaqti, UTC), h, l, o, c."""
    candles: list[list[float]] = []
    key = None
    zone = None
    sw_hi = sw_lo = None
    found = None
    n_bars = len(bars)
    for i, b in enumerate(bars):
        close_at = datetime.fromisoformat(b["ts"])
        # sham ochilgan vaqt (epoch dan daqiqalar)
        t = int((close_at - datetime(1970, 1, 1)).total_seconds()) - 60
        o, h, l, c = b["o"], b["h"], b["l"], b["c"]
        bucket = t // TF_SEC
        if bucket != key:
            if key is not None:
                n = len(candles)
                if n > 2 * SWING:
                    m = n - 1 - SWING
                    window = candles[m - SWING:]
                    if candles[m][1] == max(x[1] for x in window):
                        sw_hi = (m, candles[m][1])
                    if candles[m][2] == min(x[2] for x in window):
                        sw_lo = (m, candles[m][2])
                last = candles[-1]
                for s, br in ((-1, sw_lo), (1, sw_hi)):
                    if not br or not ((last[3] < br[1]) if s < 0 else (last[3] > br[1])):
                        continue
                    if zone is None or zone["s"] != s or zone["used"]:
                        rng = range(max(0, br[0] - LOOKBACK), n)
                        p = max(rng, key=lambda j: candles[j][1]) if s < 0 else min(rng, key=lambda j: candles[j][2])
                        zone = {"s": s, "lo": candles[p][2], "hi": candles[p][1], "made": t, "touch": None, "used": False}
            candles.append([o, h, l, c])
            key = bucket
        else:
            x = candles[-1]
            x[1], x[2], x[3] = max(x[1], h), min(x[2], l), c

        z = zone
        if not z or z["used"]:
            continue
        s = z["s"]
        if t - z["made"] > ZONE_TTL or ((h > z["hi"] + BUFFER) if s < 0 else (l < z["lo"] - BUFFER)):
            z["used"] = True
            continue
        if z["touch"] is None:
            if not ((h >= z["lo"]) if s < 0 else (l <= z["hi"])):
                continue
            z["touch"] = (i, h if s < 0 else l)
        weekday = (t // 86400 + 3) % 7
        if weekday >= 5 or not start_hour <= t % 86400 // 3600 < end_hour:
            continue
        i0, ext = z["touch"]
        ext = max(ext, h) if s < 0 else min(ext, l)
        z["touch"] = (i0, ext)
        if i <= i0 + 1 or i < 5:
            continue
        prev = bars[i - 5:i]
        if not ((c < min(x["l"] for x in prev)) if s < 0 else (c > max(x["h"] for x in prev))):
            continue
        sl = ext - s * BUFFER
        if (c - sl) * s <= MIN_RISK:
            continue
        z["used"] = True
        if i >= n_bars - FRESH:
            found = {"s": s, "sl": sl, "lo": z["lo"], "hi": z["hi"]}

    if not bars:
        return None, None
    signal = None
    if found:
        s, sl, entry = found["s"], found["sl"], bars[-1]["c"]
        risk = (entry - sl) * s
        if risk > MIN_RISK:
            signal = {
                "side": "BUY" if s > 0 else "SELL",
                "strategy": "ZONE",
                "entry": entry,
                "sl": sl,
                "tp1": entry + s * RR * risk,
                "tp2": entry + s * (RR + 1) * risk,
                "zone": (found["lo"], found["hi"]),
                "reason": ("Narx yuqoriga yorib o‘tgach talab zonasiga qaytdi va yuqoriga burildi." if s > 0
                           else "Narx pastga yorib o‘tgach taklif zonasiga qaytdi va pastga burildi."),
            }
    waiting = None
    if zone and not zone["used"] and zone["touch"] is not None:
        waiting = "BUY" if zone["s"] > 0 else "SELL"
    return signal, waiting
