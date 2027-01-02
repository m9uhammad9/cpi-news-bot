"""VOLT (skalping, M1), NITRO (razgon, M5) va OTE (M5): alohida MT5 hisoblarda.

VOLT grafik sxemasi bilan kiradi (teng cho'qqi/tub, yorib o'tish, FVG ga qaytish), TP 1:2.
NITRO videodagi SMC usulini sinaydi: likvidlik yechilishi, order blok + FVG, zonaning 70% idan kirish.
VOLT admin bo'lmaganlar uchun faqat demo hisobda; NITRO va OTE hamma uchun faqat demo va 0.01 lot.
OTE: teng cho‘qqilar, impulsning 0.786 qismiga qaytish va BPR; TP impuls cho‘qqisida.
"""
import asyncio
import logging
import time

import aiosqlite

import mt5_cloud as cloud
import tahlil

log = logging.getLogger("xauusd-bot.scalp")

BOTS = {
    # risk: har savdoda mablag'ning qancha qismi (None bo'lsa foydalanuvchi loti)
    "scalp": {"name": "VOLT", "table": "mt5_scalp", "magic": 20261225, "tf": 1, "risk": None,
              "day_loss": 0.05, "max_trades": 30, "max_lot": 0.10},
    "razgon": {"name": "NITRO", "table": "mt5_razgon", "magic": 20261226, "tf": 5, "risk": None,
               "day_loss": 0.10, "max_trades": 10, "max_lot": 0.01, "demo_only": True, "bars": 400},
    "ote": {"name": "OTE", "table": "mt5_ote", "magic": 20261227, "tf": 5, "risk": None,
            "day_loss": 0.10, "max_trades": 10, "max_lot": 0.01, "demo_only": True, "bars": 600},
}
MIN_SL = 0.50  # $: bundan yaqin SL spred ichida qoladi
MAX_SPREAD = 0.30
LOSS_STREAK = 3  # ketma-ket shuncha zarardan keyin tanaffus
PAUSE = 1800  # soniya
DEMO = "ACCOUNT_TRADE_MODE_DEMO"

_before: dict[tuple, float] = {}  # savdo ochilishidan oldingi mablag‘
_streak: dict[tuple, int] = {}
_paused: dict[tuple, float] = {}


def setup(candles: list[dict]) -> dict | None:
    """Hozirgina ochilgan kirish: narx zonaga tegdi va kirishdan uzoqlashmagan."""
    if len(candles) < 30:
        return None
    price = candles[-1]["c"]
    for t in sorted(tahlil.strategy(candles)["sides"].values(), key=lambda x: -x["at"]):
        risk = abs(t["entry"] - t["sl"])
        if t["state"] == "open" and risk >= MIN_SL and abs(price - t["entry"]) <= 0.25 * risk:
            return {"side": t["side"], "sl": risk, "tp": abs(t["tp"] - t["entry"]),
                    "key": f"{t['side']}:{t['entry']:.2f}:{t['sl']:.2f}"}
    return None


SWING = 3        # cho‘qqi/tub: har tomonda shuncha sham
DEPTH = 0.7      # zonaning 70% idan kirish
ZONE_TP = 6.0    # $ (60 pips)
ZONE_TTL = 144   # zona shuncha M5 shamdan keyin eskiradi


def _zones(b: list) -> list[tuple]:
    """BUY zonalari: (paydo bo‘lgan sham, kirish, SL). b: (o, h, l, c, soat), hammasi yopilgan."""
    highs, lows, sweep, out = [], [], None, []
    for n in range(SWING * 2, len(b)):
        j = n - SWING
        w = b[j - SWING:n + 1]
        if b[j][1] == max(x[1] for x in w):
            highs.append(j)
        if b[j][2] == min(x[2] for x in w):
            lows.append(j)
        if not highs or not lows:
            continue
        if b[n][2] < b[lows[-1]][2]:  # likvidlik yechildi: oxirgi tub ostiga tushdi
            sweep = (n, b[highs[-1]][1])
        if not sweep:
            continue
        i, level = sweep
        if n - i > 12:
            sweep = None
            continue
        if not b[n][3] > level:
            continue
        k = min(range(i, n + 1), key=lambda x: b[x][2])
        sweep = None
        if not any(b[x + 1][2] > b[x - 1][1] for x in range(k + 1, n)):  # FVG yo‘q
            continue
        hi, lo = b[k][1], b[k][2]
        entry, sl = hi - DEPTH * (hi - lo), lo - 0.5
        if b[n][3] > entry and 1.0 <= entry - sl <= 6.0 and 7 <= b[n][4] < 20:
            out.append((n, entry, sl))
    return out


def smc_setup(candles: list[dict]) -> dict | None:
    """NITRO: narx zonaga birinchi marta hozir ochiq turgan M5 shamda yetib kelgan bo‘lsa."""
    if len(candles) < 30:
        return None
    price, last = candles[-1]["c"], len(candles) - 1
    for side, sg in (("BUY", 1), ("SELL", -1)):
        # sell = narxlari teskari (manfiy) qilingan buy
        b = [(x["o"], x["h"], x["l"], x["c"], x["t"].hour) if sg > 0 else
             (-x["o"], -x["l"], -x["h"], -x["c"], x["t"].hour) for x in candles]
        p = sg * price
        for n, entry, sl in reversed(_zones(b[:-1])):
            if last - n > ZONE_TTL or b[-1][2] > entry or any(x[2] <= entry for x in b[n + 1:last]):
                continue
            if sl + MIN_SL <= p <= entry + 0.25 * (entry - sl):
                return {"side": side, "sl": p - sl, "tp": ZONE_TP,
                        "key": f"{side}:{sg * entry:.2f}:{candles[n]['t']:%m%d%H%M}"}
    return None


BOTS["scalp"]["setup"] = setup
BOTS["razgon"]["setup"] = smc_setup


OTE_TTL = 60     # kutilayotgan kirish shuncha M5 shamdan keyin bekor bo‘ladi
OTE_LEVEL = 0.786


def _ote_zones(b: list) -> list[tuple]:
    """BUY: (paydo bo‘lgan sham, kirish, SL, TP). b: (o, h, l, c), hammasi yopilgan."""
    n_bars = len(b)
    atr = [sum(x[1] - x[2] for x in b[i - 49:i + 1]) / 50 if i >= 49 else None for i in range(n_bars)]
    highs, out = [], []
    for i in range(SWING * 2, n_bars):
        p = i - SWING
        if b[p][1] != max(x[1] for x in b[p - SWING:i + 1]):
            continue
        highs.append(p)
        a = atr[i]
        if len(highs) < 2 or a is None:
            continue
        q1, q2 = highs[-2], highs[-1]
        if abs(b[q1][1] - b[q2][1]) > 0.5 * a:  # teng cho‘qqilar = likvidlik
            continue
        top = max(x[1] for x in b[q1:i + 1])
        g = min(range(max(q1 - 60, 0), q1 + 1), key=lambda j: b[j][2])  # impuls boshi
        leg = top - b[g][2]
        if leg < 4 * a or min(x[2] for x in b[q1:i + 1]) < top - 0.618 * leg:
            continue
        entry = top - OTE_LEVEL * leg
        up = [(b[j - 2][1], b[j][2]) for j in range(g + 2, q1 + 1) if b[j][2] > b[j - 2][1]]
        down = [(b[j][1], b[j - 2][2]) for j in range(max(g - 60, 2), g + 1) if b[j][1] < b[j - 2][2]]
        bpr = ((max(x, u), min(y, w)) for x, y in up for u, w in down if max(x, u) < min(y, w))
        zone = next((z for z in bpr if z[0] <= entry + 0.5 * a and z[1] >= entry - 0.5 * a), None)
        if zone:
            sl = min(zone[0], entry - 0.5 * a) - 0.1 * a
            if top - entry >= 1.5 * (entry - sl):
                out.append((i, entry, sl, top))
    return out


def ote_setup(candles: list[dict]) -> dict | None:
    """OTE: narx kirishga birinchi marta hozir ochiq turgan M5 shamda yetib kelgan bo‘lsa."""
    if len(candles) < 200:
        return None
    price, last = candles[-1]["c"], len(candles) - 1
    for side, sg in (("BUY", 1), ("SELL", -1)):
        # sell = narxlari teskari (manfiy) qilingan buy
        b = [(x["o"], x["h"], x["l"], x["c"]) if sg > 0 else (-x["o"], -x["l"], -x["h"], -x["c"]) for x in candles]
        p = sg * price
        for n, entry, sl, tp in reversed(_ote_zones(b[:-1])):
            if last - n > OTE_TTL or b[-1][2] > entry or any(x[2] <= entry or x[1] >= tp for x in b[n + 1:last]):
                continue
            if sl + MIN_SL <= p <= entry + 0.25 * (entry - sl):
                return {"side": side, "sl": p - sl, "tp": tp - p,
                        "key": f"{side}:{sg * entry:.2f}:{candles[n]['t']:%m%d%H%M}"}
    return None


BOTS["ote"]["setup"] = ote_setup


def lot_for(bot: dict, equity: float, sl: float, lot: float) -> float:
    if bot["risk"] is None:
        return min(lot, bot["max_lot"])
    # XAUUSD: 1 lot = $100 har $1 harakatga
    return max(0.01, min(bot["max_lot"], int(equity * bot["risk"] / (sl * 100) * 100) / 100))


async def init(db_path: str):
    async with aiosqlite.connect(db_path) as db:
        for bot in BOTS.values():
            table = bot["table"]
            await db.execute(
                f"CREATE TABLE IF NOT EXISTS {table} (user_id INTEGER PRIMARY KEY, broker TEXT NOT NULL, login TEXT NOT NULL, "
                "account_id TEXT, region TEXT, symbol TEXT, lot REAL NOT NULL, status TEXT NOT NULL, error TEXT, "
                "day TEXT, day_trades INTEGER NOT NULL DEFAULT 0, day_start REAL, equity REAL, last_key TEXT)"
            )
            cur = await db.execute(f"PRAGMA table_info({table})")
            if "last_key" not in {r[1] for r in await cur.fetchall()}:
                await db.execute(f"ALTER TABLE {table} ADD COLUMN last_key TEXT")
            await db.execute(
                f"UPDATE {table} SET status = 'error', error = 'Ulanish uzilib qoldi, qayta urinib ko‘ring' "
                "WHERE status = 'connecting'"
            )
        # demo tekshiruvi kun boshida o‘tadi: qayta ishga tushganda darhol takrorlansin
        await db.execute("UPDATE mt5_razgon SET day = NULL")
        await db.commit()


async def step(session, db_path: str, kind: str, row: dict, day: str, signal: dict | None, is_admin: bool, notify):
    bot = BOTS[kind]
    name, table, magic = bot["name"], bot["table"], bot["magic"]
    uid = row["user_id"]
    me = (kind, uid)
    base = f"{cloud.CLIENT_URL.format(region=row['region'])}/users/current/accounts/{row['account_id']}"

    async def get(path: str):
        status, data = await cloud._request(session, "GET", base + path)
        return data if status == 200 else None

    async def save(**fields):
        cols = ", ".join(f"{k} = ?" for k in fields)
        await cloud._execute(db_path, f"UPDATE {table} SET {cols} WHERE user_id = ?", (*fields.values(), uid))
        row.update(fields)

    if not row["symbol"]:
        symbol = cloud.pick_symbol(await get("/symbols") or [])
        if not symbol:
            return
        await save(symbol=symbol)
    if row["day"] != day or row["day_start"] is None:
        info = await get("/account-information")
        if not info:
            return
        if (bot.get("demo_only") or not is_admin) and info.get("type") != DEMO:
            await cloud.disconnect(db_path, uid, table)
            await notify(uid, f"❌ {name} faqat demo hisobda ishlaydi. Hisob uzildi.")
            return
        await save(day=day, day_trades=0, day_start=info["equity"], equity=info["equity"])
    positions = await get("/positions")
    if positions is None:
        return
    mine = [p for p in positions if p.get("magic") == magic]
    now = time.monotonic()
    if not mine and me in _before:
        info = await get("/account-information")
        if not info:
            return
        _streak[me] = _streak.get(me, 0) + 1 if info["equity"] < _before.pop(me) else 0
        await save(equity=info["equity"])
        if _streak[me] >= LOSS_STREAK:
            _streak[me] = 0
            _paused[me] = now + PAUSE
            await notify(uid, f"⏸ {name} ketma-ket {LOSS_STREAK} zarardan keyin {PAUSE // 60} daqiqa dam oladi.")
    if (mine or not signal or signal["key"] == row["last_key"] or now < _paused.get(me, 0)
            or row["day_trades"] >= bot["max_trades"]):
        return
    quote = await get(f"/symbols/{row['symbol']}/current-price")
    if not quote or quote["ask"] - quote["bid"] > MAX_SPREAD:
        return
    info = await get("/account-information")
    if not info:
        return
    await save(equity=info["equity"])
    if info["equity"] <= row["day_start"] * (1 - bot["day_loss"]):
        await save(day_trades=bot["max_trades"])
        await notify(uid, f"🛑 {name} bugun to‘xtadi: mablag‘ {bot['day_loss']:.0%} kamaydi.")
        return
    side = signal["side"]
    px, sgn = (quote["ask"], 1) if side == "BUY" else (quote["bid"], -1)
    lot = lot_for(bot, info["equity"], signal["sl"], row["lot"])
    sl, tp = round(px - sgn * signal["sl"], 2), round(px + sgn * signal["tp"], 2)
    # avval yozib qo‘yiladi: javob yo‘qolsa ham shu sxema bo‘yicha ikki marta ochilmaydi
    await save(day_trades=row["day_trades"] + 1, last_key=signal["key"])
    status, res = await cloud._request(session, "POST", base + "/trade", {
        "actionType": f"ORDER_TYPE_{side}", "symbol": row["symbol"], "volume": lot,
        "stopLoss": sl, "takeProfit": tp, "magic": magic, "comment": "XS"})
    if status == 200 and (res or {}).get("stringCode") in cloud.DONE:
        _before[me] = info["equity"]
        await notify(uid, f"🤖 {name}: {side} ochildi ({lot} lot). SL {sl}, TP {tp}")


async def tick(db_path: str, kind: str, day: str, signal: dict | None, allowed, admins, notify):
    table = BOTS[kind]["table"]
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(f"SELECT * FROM {table} WHERE status IN ('on', 'removing')")
        rows = [dict(r) for r in await cur.fetchall()]
    if not rows:
        return
    limit = asyncio.Semaphore(20)

    async def one(session, row):
        async with limit:
            try:
                if row["status"] == "removing" or not await allowed(row["user_id"]):
                    await cloud.disconnect(db_path, row["user_id"], table)
                else:
                    await step(session, db_path, kind, row, day, signal, row["user_id"] in admins, notify)
            except Exception as e:
                log.warning("%s xatosi (%s): %s", BOTS[kind]["name"], row["user_id"], type(e).__name__)

    async with cloud._session() as session:
        await asyncio.gather(*(one(session, r) for r in rows))
