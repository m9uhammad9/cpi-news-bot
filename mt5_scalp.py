"""Tez robot (skalping): alohida MT5 hisobda, broker narxi bo‘yicha qisqa savdolar.

Bot signallariga bog‘liq emas. Admin bo‘lmaganlar uchun faqat demo hisobda ishlaydi.
"""
import asyncio
import logging
import time

import aiosqlite

import mt5_cloud as cloud

log = logging.getLogger("xauusd-bot.scalp")

TABLE = "mt5_scalp"
MAGIC = 20261225
TP = 0.80  # $ (narx bo‘yicha)
SL = 0.80
MOVE = 0.15  # oxirgi WINDOW soniyada shuncha yurgan bo‘lsa, o‘sha tomonga kiriladi
WINDOW = 12
MAX_HOLD = 120  # soniya
MAX_SPREAD = 0.30
MAX_TRADES = 100  # bir kunda
LOSS_STREAK = 3  # ketma-ket shuncha zarardan keyin tanaffus
PAUSE = 1800  # soniya
MAX_DAY_LOSS = 0.05  # kun boshidagi mablag‘ning shu qismi yo‘qotilsa, ertagacha to‘xtaydi
MAX_LOT = 0.10
DEMO = "ACCOUNT_TRADE_MODE_DEMO"

_prices: dict[int, list[tuple[float, float]]] = {}
_opened: dict[str, float] = {}
_before: dict[int, float] = {}  # savdo ochilishidan oldingi mablag‘
_streak: dict[int, int] = {}
_paused: dict[int, float] = {}


async def init(db_path: str):
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            "CREATE TABLE IF NOT EXISTS mt5_scalp (user_id INTEGER PRIMARY KEY, broker TEXT NOT NULL, login TEXT NOT NULL, "
            "account_id TEXT, region TEXT, symbol TEXT, lot REAL NOT NULL, status TEXT NOT NULL, error TEXT, "
            "day TEXT, day_trades INTEGER NOT NULL DEFAULT 0, day_start REAL, equity REAL)"
        )
        await db.execute(
            "UPDATE mt5_scalp SET status = 'error', error = 'Ulanish uzilib qoldi, qayta urinib ko‘ring' "
            "WHERE status = 'connecting'"
        )
        await db.commit()


def direction(samples: list[tuple[float, float]], now: float) -> str | None:
    """samples: (vaqt, o‘rta narx). Qisqa oraliqdagi harakat yo‘nalishi."""
    recent = [p for t, p in samples if now - t <= WINDOW]
    if len(recent) < 3:
        return None
    move = recent[-1] - recent[0]
    if move >= MOVE and recent[-1] > recent[-2]:
        return "BUY"
    if move <= -MOVE and recent[-1] < recent[-2]:
        return "SELL"
    return None


async def step(session, db_path: str, row: dict, day: str, entries: bool, is_admin: bool, notify):
    uid = row["user_id"]
    base = f"{cloud.CLIENT_URL.format(region=row['region'])}/users/current/accounts/{row['account_id']}"

    async def get(path: str):
        status, data = await cloud._request(session, "GET", base + path)
        return data if status == 200 else None

    async def save(**fields):
        cols = ", ".join(f"{k} = ?" for k in fields)
        await cloud._execute(db_path, f"UPDATE mt5_scalp SET {cols} WHERE user_id = ?", (*fields.values(), uid))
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
            await cloud.disconnect(db_path, uid, TABLE)
            await notify(uid, "❌ Tez robot faqat demo hisobda ishlaydi. Hisob uzildi.")
            return
        await save(day=day, day_trades=0, day_start=info["equity"], equity=info["equity"])
    positions = await get("/positions")
    if positions is None:
        return
    mine = [p for p in positions if p.get("magic") == MAGIC]
    now = time.monotonic()
    if mine:
        for p in mine:
            if now - _opened.setdefault(str(p["id"]), now) >= MAX_HOLD:
                await cloud._request(session, "POST", base + "/trade",
                                     {"actionType": "POSITION_CLOSE_ID", "positionId": str(p["id"])})
    elif uid in _before:
        info = await get("/account-information")
        if not info:
            return
        _streak[uid] = _streak.get(uid, 0) + 1 if info["equity"] < _before.pop(uid) else 0
        if _streak[uid] >= LOSS_STREAK:
            _streak[uid] = 0
            _paused[uid] = now + PAUSE
            await notify(uid, f"⏸ Tez robot ketma-ket {LOSS_STREAK} zarardan keyin {PAUSE // 60} daqiqa dam oladi.")
    quote = await get(f"/symbols/{row['symbol']}/current-price")
    if not quote:
        return
    samples = _prices.setdefault(uid, [])
    samples.append((now, (quote["bid"] + quote["ask"]) / 2))
    del samples[:-20]
    if mine or not entries or now < _paused.get(uid, 0) or row["day_trades"] >= MAX_TRADES or quote["ask"] - quote["bid"] > MAX_SPREAD:
        return
    side = direction(samples, now)
    if not side:
        return
    info = await get("/account-information")
    if not info:
        return
    await save(equity=info["equity"])
    if info["equity"] <= row["day_start"] * (1 - MAX_DAY_LOSS):
        await save(day_trades=MAX_TRADES)
        await notify(uid, f"🛑 Tez robot bugun to‘xtadi: mablag‘ {MAX_DAY_LOSS:.0%} kamaydi.")
        return
    px, sgn = (quote["ask"], 1) if side == "BUY" else (quote["bid"], -1)
    await save(day_trades=row["day_trades"] + 1)
    status, res = await cloud._request(session, "POST", base + "/trade", {
        "actionType": f"ORDER_TYPE_{side}", "symbol": row["symbol"], "volume": row["lot"],
        "stopLoss": round(px - sgn * SL, 2), "takeProfit": round(px + sgn * TP, 2), "magic": MAGIC, "comment": "XS"})
    if status == 200 and (res or {}).get("stringCode") in cloud.DONE:
        _opened[str(res.get("positionId") or res.get("orderId"))] = now
        _before[uid] = info["equity"]
    samples.clear()


async def tick(db_path: str, day: str, entries: bool, allowed, admins, notify):
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM mt5_scalp WHERE status IN ('on', 'removing')")
        rows = [dict(r) for r in await cur.fetchall()]
    if not rows:
        return
    limit = asyncio.Semaphore(20)

    async def one(session, row):
        async with limit:
            try:
                if row["status"] == "removing" or not await allowed(row["user_id"]):
                    await cloud.disconnect(db_path, row["user_id"], TABLE)
                else:
                    await step(session, db_path, row, day, entries, row["user_id"] in admins, notify)
            except Exception as e:
                log.warning("Tez robot xatosi (%s): %s", row["user_id"], type(e).__name__)

    async with cloud._session() as session:
        await asyncio.gather(*(one(session, r) for r in rows))
