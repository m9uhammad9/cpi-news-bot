"""Yangilik robotining demo sinovi: faqat admin demo hisobida, haqiqiy spred va sirpanish bilan.

E'londan oldin ikki stop order qo'yiladi (SL/TP brokerda turadi). Biri ishga tushsa ikkinchisi bekor qilinadi.
Real hisobda hech qachon order ochilmaydi.
"""
import logging
from datetime import datetime, timedelta

import aiosqlite

import mt5_cloud as cloud
import shadow

log = logging.getLogger("xauusd-bot.newsdemo")

MAGIC = 20261226
DEMO = "ACCOUNT_TRADE_MODE_DEMO"
PIP = 0.1
PLACE_FROM, PLACE_TO = 90, 20  # e'londan necha soniya oldin qo'yiladi
WAIT_MIN = 5  # ishga tushmagan order shundan keyin bekor qilinadi
HOLD_MIN = 15
TS = "%Y-%m-%d %H:%M:%S"


async def init(db_path: str):
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            "CREATE TABLE IF NOT EXISTS news_demo (user_id INTEGER, when_utc TEXT, code TEXT, ids TEXT NOT NULL DEFAULT '', "
            "filled_at TEXT, spread REAL, done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, when_utc))"
        )
        await db.commit()


async def _query(db_path: str, sql: str, args: tuple = ()) -> list[dict]:
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        return [dict(r) for r in await (await db.execute(sql, args)).fetchall()]


def _base(acc: dict) -> str:
    return f"{cloud.CLIENT_URL.format(region=acc['region'])}/users/current/accounts/{acc['account_id']}"


async def _place(session, db_path: str, acc: dict, code: str, when: str, notify):
    uid, base = acc["user_id"], _base(acc)
    st, info = await cloud._request(session, "GET", f"{base}/account-information")
    if st != 200:
        return
    symbol = acc["symbol"]
    if not symbol:
        st, data = await cloud._request(session, "GET", f"{base}/symbols")
        symbol = cloud.pick_symbol(data) if st == 200 else None
        if not symbol:
            return
    if info.get("type") != DEMO:
        if await cloud._execute(db_path, "INSERT OR IGNORE INTO news_demo (user_id, when_utc, code, done) VALUES (?,?,?,1)",
                                (uid, when, code)):
            await notify(uid, "📰 Yangilik roboti faqat demo hisobda ishlaydi. Order qo‘yilmadi.")
        return
    st, quote = await cloud._request(session, "GET", f"{base}/symbols/{symbol}/current-price")
    if st != 200:
        return
    spread = round(quote["ask"] - quote["bid"], 2)
    # avval yozib qo'yiladi: javob yo'qolsa ham order ikki marta qo'yilmaydi
    if not await cloud._execute(db_path, "INSERT OR IGNORE INTO news_demo (user_id, when_utc, code, spread) VALUES (?,?,?,?)",
                                (uid, when, code, spread)):
        return
    ids, errors = [], []
    for side, price, sg in (("BUY", quote["ask"], 1), ("SELL", quote["bid"], -1)):
        entry = round(price + sg * shadow.NEWS_DIST * PIP, 2)
        st, res = await cloud._request(session, "POST", f"{base}/trade", {
            "actionType": f"ORDER_TYPE_{side}_STOP", "symbol": symbol, "volume": acc["lot"], "openPrice": entry,
            "stopLoss": round(entry - sg * shadow.NEWS_SL * PIP, 2),
            "takeProfit": round(entry + sg * shadow.NEWS_TP * PIP, 2), "magic": MAGIC, "comment": "NW"})
        res = res or {}
        if st == 200 and res.get("stringCode") in cloud.DONE:
            ids.append(str(res.get("orderId")))
        else:
            errors.append(str(res.get("message", "noma’lum xato"))[:100])
    await cloud._execute(db_path, "UPDATE news_demo SET ids = ? WHERE user_id = ? AND when_utc = ?", (",".join(ids), uid, when))
    if errors:
        # bitta tomon bilan sinov noto'g'ri bo'ladi: qo'yilganini ham bekor qilamiz
        for i in ids:
            await cloud._request(session, "POST", f"{base}/trade", {"actionType": "ORDER_CANCEL", "orderId": i})
        await notify(uid, f"📰 Demo order qo‘yilmadi ({code}): {errors[0]}")
    else:
        await notify(uid, f"📰 Demo: {code} oldidan BUY STOP va SELL STOP qo‘yildi (spred {spread}$).")


async def _manage(session, db_path: str, acc: dict, row: dict, now: datetime, notify):
    uid, base, when = acc["user_id"], _base(acc), datetime.strptime(row["when_utc"], TS)
    st1, orders = await cloud._request(session, "GET", f"{base}/orders")
    st2, positions = await cloud._request(session, "GET", f"{base}/positions")
    if st1 != 200 or st2 != 200:
        return
    orders = [o for o in orders if o.get("magic") == MAGIC]
    positions = [p for p in positions if p.get("magic") == MAGIC]
    ids = [i for i in row["ids"].split(",") if i]
    ids += [str(p["id"]) for p in positions if str(p["id"]) not in ids]
    filled = row["filled_at"] or (now.strftime(TS) if positions else None)
    await cloud._execute(db_path, "UPDATE news_demo SET ids = ?, filled_at = ? WHERE user_id = ? AND when_utc = ?",
                         (",".join(ids), filled, uid, row["when_utc"]))
    expired = now >= when + timedelta(minutes=WAIT_MIN)
    if positions or expired:
        for o in orders:
            await cloud._request(session, "POST", f"{base}/trade", {"actionType": "ORDER_CANCEL", "orderId": str(o["id"])})
    if filled and now >= datetime.strptime(filled, TS) + timedelta(minutes=HOLD_MIN):
        for p in positions:
            await cloud._request(session, "POST", f"{base}/trade",
                                 {"actionType": "POSITION_CLOSE_ID", "positionId": str(p["id"])})
    if orders or positions or not (expired or filled):
        return
    profit, traded = 0.0, False
    for i in ids:
        st, deals = await cloud._request(session, "GET", f"{base}/history-deals/position/{i}")
        if st != 200:
            return  # keyingi aylanishda qayta so'raladi
        for d in deals or []:
            traded = True
            profit += sum(d.get(k) or 0 for k in ("profit", "commission", "swap"))
    await cloud._execute(db_path, "UPDATE news_demo SET done = 1 WHERE user_id = ? AND when_utc = ?", (uid, row["when_utc"]))
    result = f"natija <b>{profit:+.2f}$</b>" if traded else "order ishga tushmadi"
    await notify(uid, f"📰 Demo sinov tugadi ({row['code']}): {result}. Spred qo‘yishda {row['spread']}$ edi.")


async def tick(db_path: str, admins, now: datetime, notify):
    """now: UTC (tzinfo'siz). Har bir necha soniyada chaqiriladi."""
    if not admins:
        return
    marks = ",".join("?" * len(admins))
    accounts = {a["user_id"]: a for a in await _query(
        db_path, f"SELECT * FROM mt5_cloud WHERE status = 'on' AND user_id IN ({marks})", tuple(admins))}
    if not accounts:
        return
    active = await _query(db_path, "SELECT * FROM news_demo WHERE done = 0")
    codes = ",".join("?" * len(shadow.NEWS_CODES))
    events = await _query(
        db_path,
        f"SELECT code, when_utc FROM news_schedule WHERE code IN ({codes}) AND when_utc >= ? AND when_utc <= ? "
        "ORDER BY when_utc, code = 'CORE_CPI' LIMIT 1",
        (*shadow.NEWS_CODES, (now + timedelta(seconds=PLACE_TO)).strftime(TS),
         (now + timedelta(seconds=PLACE_FROM)).strftime(TS)),
    )
    if not active and not events:
        return
    async with cloud._session() as session:
        for uid, acc in accounts.items():
            try:
                mine = [r for r in active if r["user_id"] == uid]
                for row in mine[:1]:  # bir vaqtda bitta yangilik
                    await _manage(session, db_path, acc, row, now, notify)
                if events and not mine:
                    await _place(session, db_path, acc, events[0]["code"], events[0]["when_utc"], notify)
            except Exception as e:
                log.warning("Yangilik demo xatosi (%s): %s", uid, type(e).__name__)
