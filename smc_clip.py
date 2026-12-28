"""CPI dan keyingi shamlarda SELL sxemasini (EQH, CHoCH, FVG) topadi."""


def detect(c, tol=0.10):
    """c: [(open, high, low, close)], eskisidan yangisiga. Sxema topilmasa None."""
    if len(c) < 10:
        return None
    rng = max(x[1] for x in c) - min(x[2] for x in c)
    H = [x[1] for x in c]
    L = [x[2] for x in c]
    peaks = [i for i in range(2, len(c) - 2) if H[i] == max(H[i - 2:i + 3])]
    for a, b in reversed(list(zip(peaks, peaks[1:]))):
        if b - a < 3 or abs(H[a] - H[b]) > tol * rng:  # EQH
            continue
        low = min(L[a:b + 1])
        brk = next((i for i in range(b + 1, len(c)) if c[i][3] < low), None)  # CHoCH
        if brk is None:
            continue
        for i in range(b + 1, min(brk + 2, len(c) - 1)):
            if H[i + 1] < L[i - 1]:  # bearish FVG
                entry = H[i + 1]
                sl = max(H[b:i + 1])
                # kirish faqat FVG ham, CHoCH ham tasdiqlangandan keyin
                e = next((j for j in range(max(i + 2, brk + 1), len(c)) if H[j] >= entry), None)
                if e is None or sl <= entry:
                    continue
                return dict(eqh=(a, b, max(H[a], H[b])), choch=(a + L[a:b + 1].index(low), brk, low),
                            fvg=(i, H[i + 1], L[i - 1]), entry_i=e, entry=entry, sl=sl,
                            tp=entry - 2 * (sl - entry))  # 1:2
    return None
