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
            "eqh": equal(highs, "h"), "eql": equal(lows, "l"), "fvg": gaps}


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
    plan = []
    if a["res"]:
        plan.append(f"M5 sham {a['res']:.2f} dan yuqorida yopilsa, o‘sish kuchayishi mumkin")
    if a["sup"]:
        plan.append(f"{a['sup']:.2f} dan pastda yopilsa, tushish kuchayishi mumkin")
    if plan:
        out.append("\n<b>Nimani kuzatish:</b> " + "; ".join(plan) + ".")
    out.append("\nBu tahlil, signal emas. Natija kafolatlanmaydi.")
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
    for key, label in (("eqh", "EQH"), ("eql", "EQL")):
        if a[key]:
            first, second, level = a[key]
            ax.hlines(level, first, second, color="#8ab4ff", linewidth=1.6)
            ax.text(first, level, label, color="#8ab4ff", fontsize=9, va="bottom" if key == "eqh" else "top")
    for key, label, col in (("res", "Qarshilik", "#f5c542"), ("sup", "Tayanch", "#f5c542"), ("price", "Narx", "#ffffff")):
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
