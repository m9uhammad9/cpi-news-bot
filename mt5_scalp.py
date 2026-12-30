"""VOLT (skalping, M1) va NITRO (razgon, M5): alohida MT5 hisoblarda.

VOLT grafik sxemasi bilan kiradi (teng cho'qqi/tub, yorib o'tish, FVG ga qaytish), NITRO trend
chizig'ining yorilishi bilan. Ikkalasida TP 1:2.
Admin bo'lmaganlar uchun faqat demo hisobda ishlaydi.
"""
import asyncio
import logging
import math
import time

import aiosqlite

import mt5_cloud as cloud
import tahlil

log = logging.getLogger("xauusd-bot.scalp")

BOTS = {
    # risk: har savdoda mablag'ning qancha qismi (None bo'lsa foydalanuvchi loti)
    "scalp": {"name": "VOLT", "table": "mt5_scalp", "magic": 20261225, "tf": 1, "risk": None,
              "day_loss": 0.05, "max_trades": 30, "max_lot": 0.10},
    "razgon": {"name": "NITRO", "table": "mt5_razgon", "magic": 20261226, "tf": 5, "risk": 1.0,  # to'liq razgon: SL da butun mablag' ketadi
               "day_loss": 1.0, "max_trades": 10, "max_lot": 50.0},
}
MIN_SL = 0.50  # $: bundan yaqin SL spred ichida qoladi
MAX_SPREAD = 0.30
LOSS_STREAK = 3  # ketma-ket shuncha zarardan keyin tanaffus
PAUSE = 1800  # soniya
GOALS = (5, 10)  # NITRO: balans necha barobar bo‘lganda to‘xtaydi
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


def trend_setup(candles: list[dict]) -> dict | None:
    """NITRO: trend chizig‘ini hozirgina yopilgan M5 sham yorgan bo‘lsa."""
    t = tahlil.trend_verdict(candles)["trade"]
    if not t or t["brk"] != len(candles) - 2:
        return None
    risk = abs(t["entry"] - t["sl"])
    if risk < MIN_SL or abs(candles[-1]["c"] - t["entry"]) > 0.25 * risk:
        return None
    return {"side": t["side"], "sl": risk, "tp": abs(t["tp"] - t["entry"]),
            "key": f"{t['side']}:{candles[t['brk']]['t']:%m%d%H%M}"}


BOTS["scalp"]["setup"] = setup
BOTS["razgon"]["setup"] = trend_setup
BOTS["razgon"]["goal"] = True


def lot_for(bot: dict, equity: float, sl: float, lot: float) -> float:
    if bot["risk"] is None:
        return lot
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
            cols = {r[1] for r in await cur.fetchall()}
            for col, kind in (("last_key", "TEXT"), ("goal", "INTEGER"), ("base", "REAL")):
                if col not in cols:
                    await db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
            await db.execute(
                f"UPDATE {table} SET status = 'error', error = 'Ulanish uzilib qoldi, qayta urinib ko‘ring' "
                "WHERE status = 'connecting'"
            )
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
        if not is_admin and info.get("type") != DEMO:
            await cloud.disconnect(db_path, uid, table)
            await notify(uid, f"❌ {name} faqat demo hisobda ishlaydi. Hisob uzildi.")
            return
        await save(day=day, day_trades=0, day_start=info["equity"], equity=info["equity"])
    positions = await get("/positions")
    if positions is None:
        return
    mine = [p for p in positions if p.get("magic") == magic]
    now = time.monotonic()
    goal = None
    if bot.get("goal"):
        if row.get("base") is None:
            info = await get("/account-information")
            if not info or info["equity"] <= 0:
                return
            await save(base=info["equity"], goal=row.get("goal") or GOALS[0])
        goal = row["base"] * row["goal"]
        if not mine:
            info = await get("/account-information")
            if not info:
                return
            if info["equity"] >= goal:
                await cloud.disconnect(db_path, uid, table)
                _before.pop(me, None)
                await notify(uid, f"🏆 {name} maqsadga yetdi: ${row['base']:.2f} → ${info['equity']:.2f} "
                                  f"({row['goal']}x). Robot to‘xtadi va hisob uzildi. Qayta boshlash uchun yana ulang.")
                return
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
    dist = signal["tp"]
    if goal:  # maqsad yaqin bo‘lsa, TP aynan maqsad narxiga qo‘yiladi
        dist = min(dist, max(MIN_SL, math.ceil((goal - info["equity"]) / (lot * 100) * 100) / 100))
    sl, tp = round(px - sgn * signal["sl"], 2), round(px + sgn * dist, 2)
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
