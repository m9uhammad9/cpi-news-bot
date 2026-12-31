"""Grafik tahlili: struktura, darajalar, teng cho'qqi/tublar va FVG. Signal bermaydi."""
import io
from datetime import datetime

TS = "%Y-%m-%d %H:%M:%S"


def resample(bars: list[tuple], minutes: int = 5) -> list[dict]:
    """bars: (ts, o, h, l, c) M1, eskisidan yangisiga."""
    out: list[dict] = []
    for ts, o, h, l, c in bars:
        t = datetime.strptime(ts, TS)
        t = t.replace(minute=t.minute - t.minute % minutes, second=0)
        if out and out[-1]["t"] == t:
            x = out[-1]
            x["h"], x["l"], x["c"] = max(x["h"], h), min(x["l"], l), c
        else:
            out.append({"t": t, "o": o, "h": h, "l": l, "c": c})
    return out


def _swings(c: list[dict], key: str, pick) -> list[int]:
    return [i for i in range(2, len(c) - 2) if c[i][key] == pick(x[key] for x in c[i - 2:i + 3])]


def _sell(c: list[tuple], tol: float = 0.10) -> tuple[dict | None, float | None]:
    """SELL sxemasi: EQH -> CHoCH -> FVG -> FVG ga qaytish, TP 1:2. c: (o, h, l, c).

    Oxirgi sham hali yopilmagan: sxema faqat yopilgan shamlardan topiladi.
    Qaytadi: (eng yangi sxema yoki None, CHoCH kutilayotgan daraja yoki None).
    """
    H = [x[1] for x in c]
    L = [x[2] for x in c]
    done = len(c) - 1
    rng = max(H) - min(L)
    peaks = [i for i in range(2, done - 2) if H[i] == max(H[i - 2:i + 3])]
    wait = None
    for a, b in reversed(list(zip(peaks, peaks[1:]))):
        if b - a < 3 or abs(H[a] - H[b]) > tol * rng:
            continue
        low = min(L[a:b + 1])
        brk = next((i for i in range(b + 1, done) if c[i][3] < low), None)
        if brk is None:
            if wait is None and max(H[b + 1:]) <= max(H[a], H[b]):
                wait = low
            continue
        for i in range(b + 1, min(brk + 2, done - 1)):
            if H[i + 1] >= L[i - 1]:
                continue
            entry, sl = H[i + 1], max(H[b:i + 1])
            if sl <= entry:
                continue
            tp, state = entry - 2 * (sl - entry), "wait"
            for j in range(max(i + 2, brk + 1), len(c)):
                if state == "wait":
                    if H[j] >= entry:
                        state = "open"
                    elif L[j] <= tp:  # narx qaytmasdan ketib qoldi
                        state = "missed"
                        break
                if state == "open":
                    if H[j] >= sl:  # bitta shamda ikkalasi bo'lsa, SL hisoblanadi
                        state = "sl"
                        break
                    if L[j] <= tp:
                        state = "tp"
                        break
            if state != "missed":
                return {"at": i, "brk": brk, "level": low, "zone": (H[i + 1], L[i - 1]), "entry": entry, "sl": sl, "tp": tp,
                        "state": state}, wait
    return None, wait


def strategy(c: list[dict]) -> dict:
    """SELL sxemasi va uning oynadagi aksi (BUY). Eng yangi sxema olinadi."""
    sell, sell_wait = _sell([(x["o"], x["h"], x["l"], x["c"]) for x in c])
    buy, buy_wait = _sell([(-x["o"], -x["l"], -x["h"], -x["c"]) for x in c])
    if buy:
        lo, hi = buy["zone"]
        buy.update(zone=(-hi, -lo), **{k: -buy[k] for k in ("entry", "sl", "tp", "level")})
    found = [dict(x, side=side) for x, side in ((sell, "SELL"), (buy, "BUY")) if x]
    live = [x for x in found if x["state"] in ("wait", "open")]
    best = max(live or found, key=lambda x: x["at"], default=None)
    return {"trade": best, "sides": {x["side"]: x for x in live}, "wait_sell": sell_wait, "wait_buy": None if buy_wait is None else -buy_wait}


STATES = {"wait": "narx kirish zonasiga qaytishi kutilyapti", "open": "narx zonaga kirdi, savdo ochiq",
          "tp": "tugagan: TP ga yetdi", "sl": "tugagan: SL ga yetdi"}


def verdict(m5: dict | None, m15: dict | None) -> dict:
    """Bitta umumiy xulosa: yo'nalishni M15 beradi, kirishni M5 tasdiqlaydi."""
    out = {"side": None, "trade": None, "why": "Narx ma’lumoti hali yetarli emas."}
    if not m5 or not m15:
        return out
    t = m15["setup"]["trade"]
    t = t if t and t["state"] in ("wait", "open") else None
    trend = {"up": "BUY", "down": "SELL"}.get(m15["trend"])
    if t and trend and t["side"] != trend:
        out["why"] = "M15 da yo‘nalish va sxema bir-biriga zid."
        return out
    side = t["side"] if t else trend
    if not side:
        out["why"] = "M15 da yo‘nalish aniq emas."
        return out
    out.update(side=side, trade=m5["setup"]["sides"].get(side), why="")
    if not out["trade"]:
        level = m5["setup"]["wait_buy" if side == "BUY" else "wait_sell"]
        out["why"] = f"M15 {side} tomonda, lekin M5 da {side} sxemasi hali tasdiqlanmadi."
        if level:
            out["why"] += f" M5 sham {level:.2f} dan {'yuqorida' if side == 'BUY' else 'pastda'} yopilishi kerak."
    return out


def analyze(c: list[dict]) -> dict | None:
    if len(c) < 30:
        return None
    price = c[-1]["c"]
    atr = sum(x["h"] - x["l"] for x in c[-14:]) / 14
    highs, lows = _swings(c, "h", max), _swings(c, "l", min)
    if len(highs) < 2 or len(lows) < 2:
        return None
    hh = c[highs[-1]]["h"] - c[highs[-2]]["h"]
    hl = c[lows[-1]]["l"] - c[lows[-2]]["l"]
    trend = "up" if hh > 0 and hl > 0 else "down" if hh < 0 and hl < 0 else "flat"
    # oxirgi yorib o'tilgan burilish nuqtasi (yopilish bo'yicha)
    breaks = []
    for idx, key, sg in ((highs, "h", 1), (lows, "l", -1)):
        for i in idx[-6:]:
            j = next((j for j in range(i + 3, len(c)) if sg * (c[j]["c"] - c[i][key]) > 0), None)
            if j is not None:
                breaks.append((j, i, c[i][key], sg))
    brk = max(breaks) if breaks else None
    res = min((c[i]["h"] for i in highs if c[i]["h"] > price), default=None)
    sup = max((c[i]["l"] for i in lows if c[i]["l"] < price), default=None)

    def equal(idx, key):
        for a, b in reversed(list(zip(idx, idx[1:]))):
            if b - a >= 3 and abs(c[a][key] - c[b][key]) <= 0.3 * atr:
                return (a, b, (c[a][key] + c[b][key]) / 2)
        return None

    # hali to'ldirilmagan bo'shliqlar (FVG)
    gaps = []
    for i in range(1, len(c) - 1):
        for sg, lo, hi in ((1, c[i - 1]["h"], c[i + 1]["l"]), (-1, c[i + 1]["h"], c[i - 1]["l"])):
            if hi - lo < 0.25 * atr:
                continue
            filled = any((x["l"] <= lo) if sg > 0 else (x["h"] >= hi) for x in c[i + 2:])
            if not filled:
                gaps.append((i, lo, hi, sg))
    gaps = sorted(gaps, key=lambda g: abs((g[1] + g[2]) / 2 - price))[:2]
    return {"price": price, "trend": trend, "break": brk, "res": res, "sup": sup,
            "eqh": equal(highs, "h"), "eql": equal(lows, "l"), "fvg": gaps,
            "setup": strategy(c)}


def lines(c: list[dict]) -> list[dict]:
    """Trend chiziqlari: cho‘qqilardan (qarshilik) va tublardan (tayanch).

    Chiziq shamlarni kesmaydi, eng ko‘p burilish nuqtasiga tegadi. Yopilish bilan
    yorib o‘tilgan bo‘lsa, o‘sha shamda tugaydi. Mos chiziq bo‘lmasa, chizilmaydi.
    """
    if len(c) < 30:
        return []
    last = len(c) - 2  # oxirgi sham hali yopilmagan
    tol = 0.25 * sum(x["h"] - x["l"] for x in c[-30:]) / 30
    out = []
    for key, sg, pick in (("h", 1, max), ("l", -1, min)):
        swings = [i for i in range(3, len(c) - 3) if c[i][key] == pick(x[key] for x in c[i - 3:i + 4])]
        best = None
        for n, a in enumerate(swings):
            for b in swings[n + 1:]:
                if b - a < 10 or b < last - 40:  # ikkinchi nuqta yaqinda bo‘lsin
                    continue
                k = (c[b][key] - c[a][key]) / (b - a)

                def at(i):
                    return c[a][key] + k * (i - a)

                if any(sg * (c[i][key] - at(i)) > tol for i in range(a, b + 1)):
                    continue
                brk = next((i for i in range(b + 1, last + 1) if sg * (c[i]["c"] - at(i)) > tol), None)
                if brk is not None and last - brk > 20:  # eskirgan chiziq
                    continue
                touches = [i for i in swings if i >= a and (brk is None or i < brk) and abs(c[i][key] - at(i)) <= tol]
                gap = abs(at(last) - c[last]["c"]) / tol
                if brk is None and gap > 14:  # narxdan juda uzoq
                    continue
                score = (len(touches), brk is None, -gap, b - a)
                if best is None or score > best[0]:
                    end = brk if brk is not None else len(c) - 1
                    best = (score, {"key": key, "a": (c[a]["t"], c[a][key]), "end": (c[end]["t"], at(end)),
                                    "touch": [(c[i]["t"], c[i][key]) for i in touches], "broken": brk is not None})
        if best:
            out.append(best[1])
    return out


def trend_verdict(c: list[dict] | None, max_sl: float | None = None) -> dict:
    """Trend chizig‘i oldindan chiziladi; M5 sham uni yorib yopilsa, tasdiq.

    Kirish o‘sha yopilish narxida, SL oxirgi 10 sham uchidan narida, TP = 2R.
    max_sl berilsa (narxda), SL kirishdan shundan uzoqqa qo‘yilmaydi.
    Narx TP tomonga 1R yurib bo‘lgan yoki 1 soatdan eskirgan tasdiq ko‘rsatilmaydi.
    """
    out = {"side": None, "trade": None, "why": "Narx ma’lumoti hali yetarli emas."}
    if not c or len(c) < 32:
        return out
    last = len(c) - 2  # oxirgi yopilgan sham
    for i in range(last, max(last - 12, 30), -1):
        found = None
        tol = 0.25 * sum(x["h"] - x["l"] for x in c[i - 29:i + 1]) / 30
        for line in lines(c[:i + 1]):  # chiziq shu shamdan oldingi shamlardan
            sg = 1 if line["key"] == "h" else -1
            if not line["broken"] and sg * (c[i]["c"] - line["end"][1]) > tol:
                found = (line, sg)
        if not found:
            continue
        line, sg = found
        entry = c[i]["c"]
        ext = min(x["l"] for x in c[i - 9:i + 1]) if sg > 0 else max(x["h"] for x in c[i - 9:i + 1])
        sl = ext - sg * 0.3
        risk = abs(entry - sl)
        if max_sl and risk > max_sl:
            risk, sl = max_sl, entry - sg * max_sl
        after = c[i + 1:]
        if any(sg * ((x["l"] if sg > 0 else x["h"]) - sl) <= 0 or sg * ((x["h"] if sg > 0 else x["l"]) - entry) >= risk
               for x in after):
            break  # eng yangi tasdiq tugagan yoki narx allaqachon ketgan
        side = "BUY" if sg > 0 else "SELL"
        trade = {"side": side, "state": "open", "entry": entry, "sl": sl, "tp": entry + 2 * sg * risk,
                 "zone": None, "at": i, "brk": i, "level": line["end"][1], "line": dict(line, broken=True)}
        return {"side": side, "trade": trade, "why": ""}
    wait = []
    tol = 0.25 * sum(x["h"] - x["l"] for x in c[-30:]) / 30
    for line in lines(c):
        if not line["broken"]:
            sg = 1 if line["key"] == "h" else -1
            wait.append(f"{'BUY' if sg > 0 else 'SELL'}: M5 sham {line['end'][1] + sg * tol:.2f} dan "
                        f"{'yuqorida' if sg > 0 else 'pastda'} yopilsa")
    out["why"] = "Kutilyapti. " + "; ".join(wait) if wait else "Hozir yaroqli trend chizig‘i yo‘q."
    return out


def text(a: dict, when: str, stale: bool, v: dict) -> str:
    trend = {"up": "yuqoriga (cho‘qqi ham, tub ham ko‘tarilyapti)", "down": "pastga (cho‘qqi ham, tub ham pasayyapti)",
             "flat": "aniq emas (yon harakat)"}[a["trend"]]
    out = [f"📐 <b>XAU/USD tahlili</b> · M5 · {when}"]
    if stale:
        out.append("⚠️ Bu oxirgi mavjud narxlar: bozor yopiq yoki narx oqimi to‘xtagan.")
    out.append(f"\nNarx: <b>{a['price']:.2f}</b>\nM5 yo‘nalishi: <b>{trend}</b>")
    if a["break"]:
        _, _, level, sg = a["break"]
        out.append(f"Oxirgi yorib o‘tish: {'yuqoriga' if sg > 0 else 'pastga'}, {level:.2f} darajasi")
    out.append(f"Qarshilik (tepada): {a['res']:.2f}" if a["res"] else "Tepada yaqin qarshilik yo‘q")
    out.append(f"Tayanch (pastda): {a['sup']:.2f}" if a["sup"] else "Pastda yaqin tayanch yo‘q")
    if a["eqh"]:
        out.append(f"Teng cho‘qqilar (EQH): {a['eqh'][2]:.2f}")
    if a["eql"]:
        out.append(f"Teng tublar (EQL): {a['eql'][2]:.2f}")
    for _, lo, hi, sg in a["fvg"]:
        out.append(f"{'Pastdan tayanch' if sg > 0 else 'Tepadan qarshilik'} bo‘shlig‘i (FVG): {lo:.2f}–{hi:.2f}")
    t = v["trade"]
    if t:
        out.append(f"\n<b>Xulosa: {v['side']}</b> (M5 sham trend chizig‘ini yorib yopildi)\n"
                   f"Kirish: {t['entry']:.2f}\nSL: {t['sl']:.2f}\nTP (chiqish): {t['tp']:.2f}")
    else:
        out.append(f"\n<b>Xulosa: hozir kirish yo‘q.</b> {v['why']}")
    out.append("\nSignal emas. Bu usul 2026-yil sentyabr–noyabr sinovida foyda bermagan.")
    return "\n".join(out)


def chart(c: list[dict], a: dict) -> bytes:
    from matplotlib.figure import Figure
    from matplotlib.patches import Rectangle

    fig = Figure(figsize=(10, 6), dpi=130, facecolor="#131724")
    ax = fig.add_subplot()
    ax.set_facecolor("#131724")
    n = len(c)
    for i, x in enumerate(c):
        col = "#2ecc8f" if x["c"] >= x["o"] else "#f0605d"
        ax.vlines(i, x["l"], x["h"], color=col, linewidth=1)
        ax.add_patch(Rectangle((i - 0.35, min(x["o"], x["c"])), 0.7, abs(x["c"] - x["o"]) or 0.05, color=col))
    for i, lo, hi, sg in a["fvg"]:
        col = "#2ecc8f" if sg > 0 else "#f0605d"
        ax.add_patch(Rectangle((i - 1, lo), n - i + 1, hi - lo, color=col, alpha=0.16))
        ax.text(i - 1, hi, "FVG", color=col, fontsize=9, va="bottom")
    t = a["setup"]["trade"]
    if t and t["state"] in ("wait", "open"):
        col = "#2ecc8f" if t["side"] == "BUY" else "#f0605d"
        ax.text(t["at"], t["level"], f"{t['side']} tasdiq", color=col, fontsize=9, va="bottom")
        for label, level, line in (("Kirish", t["entry"], "#ffffff"), ("SL", t["sl"], "#f0605d"), ("TP", t["tp"], "#2ecc8f")):
            ax.hlines(level, t["at"], n, color=line, linewidth=1.2)
            ax.text(n + 1, level, f"{label} {level:.2f}", color=line, fontsize=9, va="center")
    for key, label in (("eqh", "EQH"), ("eql", "EQL")):
        if a[key]:
            first, second, level = a[key]
            ax.hlines(level, first, second, color="#8ab4ff", linewidth=1.6)
            ax.text(first, level, label, color="#8ab4ff", fontsize=9, va="bottom" if key == "eqh" else "top")
    for key, label, col in (("price", "Narx", "#8b909c"),):
        if a[key]:
            ax.hlines(a[key], -1, n, color=col, linewidth=0.9, linestyle="--")
            ax.text(n + 1, a[key], f"{label} {a[key]:.2f}", color=col, fontsize=9, va="center")
    ax.set_xlim(-1, n + 14)
    ticks = list(range(0, n, 12))
    ax.set_xticks(ticks, [c[i]["t"].strftime("%H:%M") for i in ticks])
    ax.tick_params(colors="#8b909c", labelsize=8)
    ax.yaxis.set_visible(True)
    for s in ax.spines.values():
        s.set_color("#2a3040")
    ax.set_title("XAU/USD · M5 (UTC)", color="white", fontsize=12)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    return buf.getvalue()
