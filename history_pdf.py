"""
build_history.py - HAQIQIY 1 daqiqalik XAU/USD narx fayli va news vaqtlari ro'yxatidan
tarixiy natijalarni hisoblaydi. Natija botga /import qilinadigan CSV.

Ishlatish (o'z kompyuteringizda):
    pip install pandas
    python build_history.py prices.csv events.csv history_import.csv [--window 30]

prices.csv  - 1 daqiqalik shamlar, vaqt UTC da. Kerakli ustunlar (nomi farqsiz): vaqt, open, high, low, close.
              Vaqt bitta ustunda (time/datetime/timestamp) yoki date + time ikki ustunda (MT5 eksporti) bo'lishi mumkin.
              MUHIM: broker/MT5 vaqti odatda UTC emas (UTC+2/+3). Avval UTC ga o'tkazing yoki --offset-hours bering.
events.csv  - news_code,datetime_utc     masalan:  CPI,2025-12-10 13:30
              news_code: CPI, NFP, FOMC, PPI, CORE_CPI, GDP

Har bir news uchun hisoblanadi:
    price  = news'dan oldingi oxirgi 1 daqiqalik sham yopilish narxi (news paytidagi narx)
    window = news'dan keyingi --window daqiqa (standart 30)
    yurish = oynada narx narxdan eng ko'p ketgan masofa ($), yo'nalish = qaysi tomonga ko'p ketgan
    otkat  = shu eng chekka nuqtadan oyna oxiridagi yopilishgacha qaytish ($)
Ma'lumot yetarli bo'lmagan news'lar o'tkazib yuboriladi (to'qib chiqarilmaydi).
"""
import argparse
import sys

import pandas as pd


def load_prices(path: str, offset_hours: float) -> pd.DataFrame:
    df = pd.read_csv(path, sep=None, engine="python")
    df.columns = [str(c).strip().strip("<>").lower() for c in df.columns]
    if "date" in df.columns and "time" in df.columns:
        ts = pd.to_datetime(df["date"].astype(str) + " " + df["time"].astype(str))
    else:
        tcol = next((c for c in ("datetime", "timestamp", "time", "date", "gmt time", "local time") if c in df.columns), None)
        if tcol is None:
            sys.exit("Vaqt ustuni topilmadi (time / datetime / date+time).")
        col = df[tcol]
        if pd.api.types.is_numeric_dtype(col):
            ts = pd.to_datetime(col, unit="ms" if col.iloc[0] > 1e11 else "s")
        else:
            ts = pd.to_datetime(col, utc=True).dt.tz_localize(None)
    for c in ("high", "low", "close"):
        if c not in df.columns:
            sys.exit(f"'{c}' ustuni topilmadi.")
    out = pd.DataFrame({"high": df["high"], "low": df["low"], "close": df["close"]})
    out.index = ts - pd.Timedelta(hours=offset_hours)
    return out.sort_index()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("prices")
    ap.add_argument("events")
    ap.add_argument("out")
    ap.add_argument("--window", type=int, default=30)
    ap.add_argument("--offset-hours", type=float, default=0.0,
                    help="narx fayli vaqti UTC dan necha soat oldinda (masalan broker UTC+3 bo'lsa 3)")
    a = ap.parse_args()

    px = load_prices(a.prices, a.offset_hours)
    ev = pd.read_csv(a.events)
    ev.columns = [c.strip().lower() for c in ev.columns]
    rows, skipped = [], 0
    for _, e in ev.iterrows():
        t = pd.to_datetime(e["datetime_utc"])
        before = px.loc[: t - pd.Timedelta(seconds=1)]
        win = px.loc[t: t + pd.Timedelta(minutes=a.window) - pd.Timedelta(seconds=1)]
        # news'dan oldingi sham 5 daqiqadan eski bo'lsa yoki oyna yetarli to'lmagan bo'lsa - o'tkazib yuboramiz
        if before.empty or (t - before.index[-1]) > pd.Timedelta(minutes=5) or len(win) < a.window * 0.6:
            skipped += 1
            print(f"  o'tkazildi (ma'lumot yetarli emas): {e['news_code']} {t}")
            continue
        ref = float(before["close"].iloc[-1])
        hi, lo, final = float(win["high"].max()), float(win["low"].min()), float(win["close"].iloc[-1])
        up, dn = hi - ref, ref - lo
        if up >= dn:
            direction, move, otkat = "up", up, max(0.0, hi - final)
        else:
            direction, move, otkat = "down", dn, max(0.0, final - lo)
        rows.append((str(e["news_code"]).upper().strip(), t.strftime("%Y-%m-%d"), round(ref, 2),
                     direction, round(move, 2), round(otkat, 2)))
    pd.DataFrame(rows, columns=["news_code", "event_date", "price", "direction", "move_pts", "otkat_pts"]).to_csv(a.out, index=False)
    print(f"Tayyor: {len(rows)} ta news hisoblandi, {skipped} ta o'tkazib yuborildi -> {a.out}")


if __name__ == "__main__":
    main()
