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
                return {"at": i, "zone": (H[i + 1], L[i - 1]), "entry": entry, "sl": sl, "tp": tp,
                        "state": state}, wait
    return None, wait


def strategy(c: list[dict]) -> dict:
    """SELL sxemasi va uning oynadagi aksi (BUY). Eng yangi sxema olinadi."""
    sell, sell_wait = _sell([(x["o"], x["h"], x["l"], x["c"]) for x in c])
    buy, buy_wait = _sell([(-x["o"], -x["l"], -x["h"], -x["c"]) for x in c])
    if buy:
        lo, hi = buy["zone"]
        buy.update(zone=(-hi, -lo), **{k: -buy[k] for k in ("entry", "sl", "tp")})
    found = [dict(x, side=side) for x, side in ((sell, "SELL"), (buy, "BUY")) if x]
    live = [x for x in found if x["state"] in ("wait", "open")]
    best = max(live or found, key=lambda x: x["at"], default=None)
    return {"trade": best, "wait_sell": sell_wait, "wait_buy": None if buy_wait is None else -buy_wait}


STATES = {"wait": "narx kirish zonasiga qaytishi kutilyapti", "open": "narx zonaga kirdi, savdo ochiq",
          "tp": "tugagan: TP ga yetdi", "sl": "tugagan: SL ga yetdi"}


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


def text(a: dict, when: str, stale: bool) -> str:
    trend = {"up": "yuqoriga (cho‘qqi ham, tub ham ko‘tarilyapti)", "down": "pastga (cho‘qqi ham, tub ham pasayyapti)",
             "flat": "aniq emas (yon harakat)"}[a["trend"]]
    out = [f"📐 <b>XAU/USD tahlili</b> · M5 · {when}"]
    if stale:
        out.append("⚠️ Bu oxirgi mavjud narxlar: bozor yopiq yoki narx oqimi to‘xtagan.")
    out.append(f"\nNarx: <b>{a['price']:.2f}</b>\nYo‘nalish: <b>{trend}</b>")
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
    t, out_wait = a["setup"]["trade"], []
    if t:
        out.append(f"\n<b>Strategiya: {t['side']}</b> ({STATES[t['state']]})\n"
                   f"Kirish zonasi: <b>{t['zone'][0]:.2f}–{t['zone'][1]:.2f}</b>\n"
                   f"Kirish: {t['entry']:.2f}\nSL: {t['sl']:.2f}\nTP (chiqish): {t['tp']:.2f}")
    if not t or t["state"] in ("tp", "sl"):
        if a["setup"]["wait_sell"]:
            out_wait.append(f"SELL uchun sham {a['setup']['wait_sell']:.2f} dan pastda yopilishi kerak")
        if a["setup"]["wait_buy"]:
            out_wait.append(f"BUY uchun sham {a['setup']['wait_buy']:.2f} dan yuqorida yopilishi kerak")
        out.append("\nHozir yangi kirish yo‘q. " + ("; ".join(out_wait) or "Teng cho‘qqi yoki tub kutilyapti") + ".")
    out.append("\nSignal emas. Bu sxema CPI kunlaridagi sinovda foyda bermagan.")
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
        lo, hi = t["zone"]
        col = "#2ecc8f" if t["side"] == "BUY" else "#f0605d"
        ax.add_patch(Rectangle((t["at"], lo), n - t["at"], hi - lo, color=col, alpha=0.3, zorder=0.5))
        ax.text(t["at"], hi, f"{t['side']} kirish zonasi", color=col, fontsize=9, va="bottom")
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
