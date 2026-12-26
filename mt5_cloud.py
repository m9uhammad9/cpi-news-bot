"""Telefondan bitta tugma bilan ulash: savdolar MetaApi buluti orqali ochiladi.

MT parol bazada saqlanmaydi: ulash paytida MetaApi'ga bir marta yuboriladi.
"""
import asyncio
import logging
import os
import secrets
from datetime import datetime, timezone

import aiohttp
import aiosqlite

log = logging.getLogger("xauusd-bot.cloud")

TOKEN = os.getenv("METAAPI_TOKEN", "").strip()
PROVISION_URL = os.getenv("METAAPI_PROVISION_URL", "https://mt-provisioning-api-v1.agiliumtrade.agiliumtrade.ai")
CLIENT_URL = os.getenv("METAAPI_CLIENT_URL", "https://mt-client-api-v1.{region}.agiliumtrade.ai")

MAGIC = 20261224
MAX_AGE = 90  # signal bundan eski bo‘lsa ochilmaydi (soniya)
MAX_MOVE = 1.0  # narx kirishdan bundan uzoqlashgan bo‘lsa ochilmaydi ($)
MAX_SPREAD = 0.60
MAX_LOT = 1.0
MAX_DAY_LOSS = 0.05  # kun boshidagi mablag‘ning shu qismi yo‘qotilsa, ertagacha yangi savdo ochilmaydi
DONE = ("TRADE_RETCODE_DONE", "TRADE_RETCODE_PLACED", "ERR_NO_ERROR")


class CloudError(Exception):
    pass


def enabled() -> bool:
    return bool(TOKEN)


async def init(db_path: str):
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            "CREATE TABLE IF NOT EXISTS mt5_cloud (user_id INTEGER PRIMARY KEY, broker TEXT NOT NULL, login TEXT NOT NULL, "
            "account_id TEXT, region TEXT, symbol TEXT, lot REAL NOT NULL, status TEXT NOT NULL, error TEXT)"
        )
        await db.execute(
            "CREATE TABLE IF NOT EXISTS mt5_trades (user_id INTEGER, signal_id INTEGER, kind TEXT, position_id TEXT, "
            "PRIMARY KEY (user_id, signal_id, kind))"
        )
        have = {r[1] for r in await (await db.execute("PRAGMA table_info(mt5_cloud)")).fetchall()}
        for col, kind in (("day", "TEXT"), ("day_start", "REAL"), ("stopped", "TEXT")):
            if col not in have:
                await db.execute(f"ALTER TABLE mt5_cloud ADD COLUMN {col} {kind}")
        # Qayta ishga tushganda yarim qolgan ulanishlar
        await db.execute(
            "UPDATE mt5_cloud SET status = 'error', error = 'Ulanish uzilib qoldi, qayta urinib ko‘ring' "
            "WHERE status = 'connecting'"
        )
        await db.commit()


async def get(db_path: str, uid: int, table: str = "mt5_cloud") -> dict | None:
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(f"SELECT * FROM {table} WHERE user_id = ?", (uid,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def _execute(db_path: str, sql: str, args: tuple) -> int:
    async with aiosqlite.connect(db_path) as db:
        cur = await db.execute(sql, args)
        await db.commit()
        return cur.rowcount


async def _request(session, method: str, url: str, json=None, headers=None):
    async with session.request(method, url, json=json, headers={"auth-token": TOKEN, **(headers or {})}) as r:
        body = await r.json(content_type=None) if r.content_length != 0 and r.status != 204 else None
        return r.status, body


def _session():
    return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))


async def connect(db_path: str, uid: int, broker: str, login: str, password: str, server: str, platform: str,
                  lot: float, notify, retry_wait: float = 30,
                  table: str = "mt5_cloud", magic: int = MAGIC, done_text: str | None = None):
    """Fonda ishlaydi: hisobni MetaApi'ga qo‘shadi. Bazada avval 'connecting' qatori bo‘lishi kerak."""
    try:
        async with _session() as s:
            headers = {"transaction-id": secrets.token_hex(16)}
            body = {"login": login, "password": password, "name": f"tg-{uid}", "server": server,
                    "platform": platform, "magic": magic}
            for _ in range(10):
                status, data = await _request(s, "POST", f"{PROVISION_URL}/users/current/accounts", body, headers)
                if status != 202:
                    break
                await asyncio.sleep(retry_wait)
            if status != 201 or not data or not data.get("id"):
                raise CloudError(_explain(data))
            account_id = data["id"]
            stored = await _execute(db_path, f"UPDATE {table} SET account_id = ? WHERE user_id = ? AND login = ?",
                                    (account_id, uid, login))
            if not stored:  # foydalanuvchi shu orada bekor qilgan
                await _request(s, "DELETE", f"{PROVISION_URL}/users/current/accounts/{account_id}")
                return
            status, info = await _request(s, "GET", f"{PROVISION_URL}/users/current/accounts/{account_id}")
            region = (info or {}).get("region")
            if status != 200 or not region:
                raise CloudError("Hisob ma’lumotini olib bo‘lmadi")
            await _execute(db_path, f"UPDATE {table} SET region = ?, status = 'on', error = NULL WHERE user_id = ?",
                           (region, uid))
        await notify(uid, done_text or f"✅ Robot ulandi. Keyingi signaldan savdo avtomatik ochiladi (lot {lot}).")
    except Exception as e:
        reason = str(e) if isinstance(e, CloudError) else "Bulut xizmati javob bermadi"
        log.warning("Bulutga ulanmadi (%s): %s", uid, type(e).__name__)
        await _execute(db_path, f"UPDATE {table} SET status = 'error', error = ? WHERE user_id = ?", (reason, uid))
        await notify(uid, f"❌ Robot ulanmadi: {reason}")


def _explain(data) -> str:
    details = (data or {}).get("details")
    code = details.get("code") if isinstance(details, dict) else details
    return {
        "E_AUTH": "Login, parol yoki server noto‘g‘ri",
        "E_SRV_NOT_FOUND": "Server nomi topilmadi",
        "ERR_OTP_REQUIRED": "Hisobda bir martalik parol (OTP) yoqilgan",
        "E_PASSWORD_CHANGE_REQUIRED": "Broker parolni almashtirishni so‘rayapti",
    }.get(code, "Hisobni ulab bo‘lmadi, keyinroq urinib ko‘ring")


async def disconnect(db_path: str, uid: int, table: str = "mt5_cloud") -> bool:
    """MetaApi'dagi hisobni o‘chiradi (to‘lov to‘xtaydi). Ochiq savdolar SL/TP bilan qoladi."""
    row = await get(db_path, uid, table)
    if not row:
        return True
    if row["account_id"]:
        try:
            async with _session() as s:
                status, _ = await _request(s, "DELETE", f"{PROVISION_URL}/users/current/accounts/{row['account_id']}")
        except Exception:
            status = 0
        if status not in (200, 204, 404):
            await _execute(db_path, f"UPDATE {table} SET status = 'removing' WHERE user_id = ?", (uid,))
            return False
    await _execute(db_path, f"DELETE FROM {table} WHERE user_id = ?", (uid,))
    return True


def pick_symbol(symbols: list[str]) -> str | None:
    for prefix in ("XAUUSD", "GOLD"):
        found = sorted((s for s in symbols if s.upper().startswith(prefix)), key=len)
        if found:
            return found[0]
    return None


async def sync_user(session, db_path: str, row: dict, signals: list[dict], price: float | None, notify):
    """Bitta hisobni bot signallariga moslaydi (MT ekspertidagi qoidalar bilan bir xil)."""
    uid = row["user_id"]
    base = f"{CLIENT_URL.format(region=row['region'])}/users/current/accounts/{row['account_id']}"
    symbol = row["symbol"]
    if not symbol:
        status, data = await _request(session, "GET", f"{base}/symbols")
        symbol = pick_symbol(data) if status == 200 else None
        if not symbol:
            return
        await _execute(db_path, "UPDATE mt5_cloud SET symbol = ? WHERE user_id = ?", (symbol, uid))
    status, positions = await _request(session, "GET", f"{base}/positions")
    if status != 200:
        return
    positions = {str(p["id"]): p for p in positions}
    async with aiosqlite.connect(db_path) as db:
        cur = await db.execute("SELECT signal_id, kind, position_id FROM mt5_trades WHERE user_id = ?", (uid,))
        done = {(sid, kind): pos for sid, kind, pos in await cur.fetchall()}

    async def trade(body: dict) -> tuple[bool, dict]:
        st, res = await _request(session, "POST", f"{base}/trade", body)
        res = res or {}
        return st == 200 and res.get("stringCode") in DONE, res

    async def current_price() -> dict | None:
        st, quote = await _request(session, "GET", f"{base}/symbols/{symbol}/current-price")
        if st != 200 or quote["ask"] - quote["bid"] > MAX_SPREAD:
            return None
        return quote

    async def day_loss_ok() -> bool:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if row.get("stopped") == day:
            return False
        st, info = await _request(session, "GET", f"{base}/account-information")
        if st != 200 or not (info or {}).get("equity"):
            return False  # mablag‘ noma’lum bo‘lsa savdo ochilmaydi
        if row.get("day") != day or not row.get("day_start"):
            row.update(day=day, day_start=info["equity"])
            await _execute(db_path, "UPDATE mt5_cloud SET day = ?, day_start = ? WHERE user_id = ?",
                           (day, info["equity"], uid))
        if info["equity"] > row["day_start"] * (1 - MAX_DAY_LOSS):
            return True
        row["stopped"] = day
        await _execute(db_path, "UPDATE mt5_cloud SET stopped = ? WHERE user_id = ?", (day, uid))
        await notify(uid, f"🛑 Robot bugun yangi savdo ochmaydi: mablag‘ {MAX_DAY_LOSS:.0%} kamaydi.")
        return False

    async def open_order(sig: dict, kind: str, sl: float, tp: float):
        if not await day_loss_ok():
            return
        # avval yozib qo‘yiladi: javob yo‘qolsa ham savdo ikki marta ochilmaydi
        if not await _execute(db_path, "INSERT OR IGNORE INTO mt5_trades (user_id, signal_id, kind) VALUES (?, ?, ?)",
                              (uid, sig["id"], kind)):
            return
        ok, res = await trade({"actionType": f"ORDER_TYPE_{sig['side']}", "symbol": symbol, "volume": row["lot"],
                               "stopLoss": sl, "takeProfit": tp, "magic": MAGIC, "comment": f"XR{sig['id']}"})
        if ok:
            await _execute(db_path, "UPDATE mt5_trades SET position_id = ? WHERE user_id = ? AND signal_id = ? AND kind = ?",
                           (str(res.get("positionId") or res.get("orderId")), uid, sig["id"], kind))
            await notify(uid, f"🤖 {sig['side']} ochildi ({row['lot']} lot). SL {sl}, TP {tp}")
        else:
            await notify(uid, f"⚠️ Robot savdo ocholmadi: {str(res.get('message', 'noma’lum xato'))[:120]}")

    for sig in signals:
        buy = sig["side"] == "BUY"
        mine = [positions[p] for k in ("main", "add") if (p := done.get((sig["id"], k))) in positions]
        if sig["status"] in ("EXP", "CANCEL"):
            for p in mine:
                await trade({"actionType": "POSITION_CLOSE_ID", "positionId": str(p["id"])})
            continue
        if sig.get("be_sent") or sig["status"] in ("TP1", "TP2", "TP3", "BE"):
            for p in mine:
                open_, sl, now = p["openPrice"], p.get("stopLoss") or 0, p.get("currentPrice", 0)
                if (buy and now > open_ and sl < open_) or (not buy and now < open_ and (sl > open_ or sl == 0)):
                    body = {"actionType": "POSITION_MODIFY", "positionId": str(p["id"]), "stopLoss": open_}
                    if p.get("takeProfit"):
                        body["takeProfit"] = p["takeProfit"]
                    await trade(body)
        if sig["status"] != "OPEN":
            continue
        if (sig["id"], "main") not in done:
            age = (datetime.now(timezone.utc) - datetime.strptime(sig["created_at"], "%Y-%m-%d %H:%M:%S")
                   .replace(tzinfo=timezone.utc)).total_seconds()
            move = 0.0 if price is None else abs(price - sig["entry"])
            if age > MAX_AGE or move > MAX_MOVE or not (quote := await current_price()):
                continue
            px, sgn = quote["ask" if buy else "bid"], 1 if buy else -1
            await open_order(sig, "main", round(px - sgn * abs(sig["entry"] - sig["sl"]), 2),
                             round(px + sgn * abs(sig["tp1"] - sig["entry"]), 2))
        elif sig.get("dolivka") and (sig["id"], "add") not in done and len(mine) == 1:
            sl, tp = mine[0].get("stopLoss"), mine[0].get("takeProfit")
            if sl and tp and (quote := await current_price()) and min(sl, tp) < quote["ask" if buy else "bid"] < max(sl, tp):
                await open_order(sig, "add", sl, tp)


async def tick(db_path: str, signals: list[dict], price: float | None, allowed, notify):
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM mt5_cloud WHERE status IN ('on', 'removing')")
        rows = [dict(r) for r in await cur.fetchall()]
    limit = asyncio.Semaphore(20)

    async def one(session, row):
        async with limit:
            try:
                if row["status"] == "removing" or not await allowed(row["user_id"], row["login"]):
                    await disconnect(db_path, row["user_id"])
                elif signals:
                    await sync_user(session, db_path, row, signals, price, notify)
            except Exception as e:
                log.warning("Bulut savdo xatosi (%s): %s", row["user_id"], type(e).__name__)

    async with _session() as session:
        await asyncio.gather(*(one(session, r) for r in rows))
