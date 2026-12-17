"""
signals_module.py  -  mavjud aiogram 3 botingizga qo'shiladigan modul.

Nima qiladi:
  * /start bosgan har bir foydalanuvchini yozadi -> kunlik "yangi qo'shilganlar" statistikasi
  * News vaqtidan 5 daqiqa oldin eslatma yuboradi
  * News vaqtidan 3 daqiqa oldin BUY yoki SELL signalini hammaga BIR XIL yuboradi
  * Kuniga maksimum 10 ta signal
  * Narx har yangilanganda ochiq signallarni TP1/TP2/TP3/SL/BE bo'yicha kuzatadi
  * Kun oxirida hisobot: nechta TP, nechta SL, necha pips

Ulash (main.py):
    import signals_module as sm
    await sm.setup(bot, dp, gemini_ask)   # gemini_ask = async def (prompt:str)->str
    # TradingView webhook handleringizda narx kelganda:
    await sm.update_price(bot, price)
"""
import asyncio
import datetime as dt
import logging
import os
import aiosqlite
from aiogram import Router, Bot, Dispatcher
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

DB = os.getenv("SIGNALS_DB_PATH", "signals.db")
ADMIN_IDS = {6328362853}

PIP = 0.1                    # XAU/USD: 1 pip = $0.10 (broker bo'yicha farq qiladi, tekshiring)
SL_PIPS = 15                 # 10 / 15 / 20 dan tanlang
TP_PIPS = (100, 150, 200)    # TP1, TP2, TP3
MAX_SIGNALS_PER_DAY = 10
REMIND_MIN = 5               # news'dan necha daqiqa oldin eslatma
SIGNAL_MIN = 3               # news'dan necha daqiqa oldin signal
REPORT_HOUR_UTC = 21         # kunlik hisobot soati (UTC)

router = Router()
_last_price: float | None = None
_gemini = None
_last_report_date: str | None = None


# ---------------------------------------------------------------- DB
async def init_db():
    async with aiosqlite.connect(DB) as db:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, joined_at TEXT);
        CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, ts TEXT,
            reminded INTEGER DEFAULT 0, signaled INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS signals(
            id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, event TEXT,
            side TEXT, entry REAL, sl_pips INTEGER,
            tp1 INTEGER DEFAULT 0, tp2 INTEGER DEFAULT 0, tp3 INTEGER DEFAULT 0,
            max_pips REAL DEFAULT 0, status TEXT DEFAULT 'OPEN', pips REAL DEFAULT 0);
        """)
        await db.commit()


def now() -> dt.datetime:
    return dt.datetime.utcnow().replace(microsecond=0)


async def broadcast(bot: Bot, text: str):
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute("SELECT user_id FROM users")).fetchall()
    for (uid,) in rows:
        try:
            await bot.send_message(uid, text)
        except Exception as e:  # bloklagan foydalanuvchilar va h.k.
            logging.debug("send fail %s: %s", uid, e)
        await asyncio.sleep(0.05)  # Telegram limitidan oshmaslik uchun


# ---------------------------------------------------------------- foydalanuvchilar
async def register_user(user_id: int):
    """Mavjud /start handleringiz ichida chaqiring: await sm.register_user(m.from_user.id)"""
    async with aiosqlite.connect(DB) as db:
        await db.execute("INSERT OR IGNORE INTO users VALUES(?,?)",
                         (user_id, now().isoformat()))
        await db.commit()


@router.message(Command("stats"))
async def cmd_stats(m: Message):
    if m.from_user.id not in ADMIN_IDS:
        return
    today = now().date().isoformat()
    async with aiosqlite.connect(DB) as db:
        total = (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
        new = (await (await db.execute(
            "SELECT COUNT(*) FROM users WHERE substr(joined_at,1,10)=?", (today,))).fetchone())[0]
        rows = await (await db.execute(
            "SELECT substr(joined_at,1,10) d, COUNT(*) FROM users "
            "GROUP BY d ORDER BY d DESC LIMIT 7")).fetchall()
    lines = "\n".join(f"{d}: +{c}" for d, c in rows)
    await m.answer(f"👥 Jami: {total}\n🆕 Bugun qo'shilgan: {new}\n\nOxirgi 7 kun:\n{lines}")


# ---------------------------------------------------------------- news qo'shish
@router.message(Command("addnews"))
async def cmd_addnews(m: Message):
    """/addnews 2026-12-18 13:30 CPI   (vaqt UTC da)"""
    if m.from_user.id not in ADMIN_IDS:
        return
    try:
        _, d, t, *name = m.text.split()
        ts = dt.datetime.fromisoformat(f"{d} {t}")
    except Exception:
        return await m.answer("Format: /addnews 2026-12-18 13:30 CPI  (UTC)")
    async with aiosqlite.connect(DB) as db:
        await db.execute("INSERT INTO events(name, ts) VALUES(?,?)",
                         (" ".join(name) or "NEWS", ts.isoformat()))
        await db.commit()
    await m.answer(f"✅ Qo'shildi: {' '.join(name)} — {ts} UTC")


@router.message(Command("report"))
async def cmd_report(m: Message):
    if m.from_user.id in ADMIN_IDS:
        await m.answer(await build_report())


# ---------------------------------------------------------------- signal
async def decide_side(event: str, price: float) -> str | None:
    """Gemini'dan BUY/SELL/SKIP so'raydi. Bank manipulyatsiyasini hisobga oladi."""
    if _gemini is None:
        return None
    prompt = (
        f"XAU/USD narxi {price}. Bir necha daqiqadan keyin {event} news chiqadi. "
        "Katta banklar odatda news oldidan likvidlikni yig'ish uchun soxta harakat (fake move, "
        "stop-hunt) qiladi va spread kengayadi. Shuni tanqidiy hisobga olib, ushbu news "
        "bo'yicha tarixiy reaksiyaga tayanib faqat bitta so'z bilan javob ber: BUY, SELL yoki SKIP "
        "(agar aniq ustunlik bo'lmasa SKIP)."
    )
    ans = (await _gemini(prompt)).strip().upper()
    for w in ("BUY", "SELL"):
        if w in ans:
            return w
    return None


async def publish_signal(bot: Bot, event: str):
    if _last_price is None:
        for a in ADMIN_IDS:
            await bot.send_message(a, "⚠️ Narx yo'q (TradingView webhook kelmayapti), signal yuborilmadi.")
        return
    today = now().date().isoformat()
    async with aiosqlite.connect(DB) as db:
        cnt = (await (await db.execute(
            "SELECT COUNT(*) FROM signals WHERE substr(created_at,1,10)=?", (today,))).fetchone())[0]
    if cnt >= MAX_SIGNALS_PER_DAY:
        return
    side = await decide_side(event, _last_price)
    if side is None:
        return
    entry = _last_price
    k = 1 if side == "BUY" else -1
    sl = entry - k * SL_PIPS * PIP
    tps = [entry + k * p * PIP for p in TP_PIPS]
    ts = now()
    async with aiosqlite.connect(DB) as db:
        await db.execute(
            "INSERT INTO signals(created_at,event,side,entry,sl_pips) VALUES(?,?,?,?,?)",
            (ts.isoformat(), event, side, entry, SL_PIPS))
        await db.commit()
    await broadcast(bot,
        f"📊 {event} — signal #{cnt + 1}/{MAX_SIGNALS_PER_DAY}\n"
        f"🕐 {ts.strftime('%H:%M')} UTC\n\n"
        f"{'🟢 BUY' if side == 'BUY' else '🔴 SELL'} XAU/USD\n"
        f"Kirish: {entry:.2f}\n"
        f"SL: {sl:.2f} ({SL_PIPS} pips)\n"
        f"TP1: {tps[0]:.2f} ({TP_PIPS[0]} pips)\n"
        f"TP2: {tps[1]:.2f} ({TP_PIPS[1]} pips)\n"
        f"TP3: {tps[2]:.2f} ({TP_PIPS[2]} pips)\n\n"
        "⚠️ News paytida spread kengayadi va slippage bo'ladi. Risk o'zingizda.")


# ---------------------------------------------------------------- narxni kuzatish
async def update_price(bot: Bot, price: float):
    """TradingView webhook narx yuborganda shuni chaqiring."""
    global _last_price
    _last_price = price
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute(
            "SELECT id,event,side,entry,sl_pips,tp1,tp2,tp3,max_pips FROM signals "
            "WHERE status='OPEN'")).fetchall()
        for sid, ev, side, entry, slp, t1, t2, t3, mx in rows:
            k = 1 if side == "BUY" else -1
            mv = k * (price - entry) / PIP          # pips (+ foyda / - zarar)
            mx = max(mx, mv)
            t1 = t1 or int(mv >= TP_PIPS[0])
            t2 = t2 or int(mv >= TP_PIPS[1])
            stop = 0 if t1 else -slp                # TP1 dan keyin SL -> breakeven
            status, pips = "OPEN", 0.0
            if mv >= TP_PIPS[2]:
                status, pips, t3 = "TP3", TP_PIPS[2], 1
            elif mv <= stop:
                status, pips = ("BE", 0.0) if t1 else ("SL", -slp)
            await db.execute(
                "UPDATE signals SET tp1=?,tp2=?,tp3=?,max_pips=?,status=?,pips=? WHERE id=?",
                (t1, t2, t3, mx, status, pips, sid))
            if status != "OPEN":
                await db.commit()
                await broadcast(bot,
                    f"✅ Signal yopildi: {ev} {side}\nNatija: {status} ({pips:+.0f} pips)\n"
                    f"Narx maksimal {mx:.0f} pips yurdi.")
        await db.commit()


# ---------------------------------------------------------------- hisobot
async def build_report() -> str:
    today = now().date().isoformat()
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute(
            "SELECT created_at,event,side,status,pips,max_pips,tp1,tp2,tp3 FROM signals "
            "WHERE substr(created_at,1,10)=? ORDER BY id", (today,))).fetchall()
        new = (await (await db.execute(
            "SELECT COUNT(*) FROM users WHERE substr(joined_at,1,10)=?", (today,))).fetchone())[0]
    if not rows:
        return f"📅 {today}: bugun signal bo'lmadi.\n🆕 Yangi foydalanuvchilar: {new}"
    n = len(rows)
    c = lambda s: sum(1 for r in rows if r[3] == s)
    tp1 = sum(r[6] for r in rows); tp2 = sum(r[7] for r in rows); tp3 = sum(r[8] for r in rows)
    total = sum(r[4] for r in rows)
    lines = "\n".join(
        f"{r[0][11:16]} {r[1]} {r[2]} → {r[3]} ({r[4]:+.0f} pips, max {r[5]:.0f})" for r in rows)
    return (f"📅 Kunlik hisobot {today}\n\n"
            f"Signallar: {n}/{MAX_SIGNALS_PER_DAY}\n"
            f"TP1 yetdi: {tp1} | TP2 yetdi: {tp2} | TP3 yetdi: {tp3}\n"
            f"Breakeven: {c('BE')} | SL: {c('SL')} | Ochiq: {c('OPEN')}\n"
            f"Sof natija: {total:+.0f} pips\n"
            f"🆕 Yangi foydalanuvchilar: {new}\n\n{lines}")


# ---------------------------------------------------------------- scheduler
async def scheduler(bot: Bot):
    global _last_report_date
    while True:
        try:
            t = now()
            async with aiosqlite.connect(DB) as db:
                evs = await (await db.execute(
                    "SELECT id,name,ts,reminded,signaled FROM events "
                    "WHERE signaled=0")).fetchall()
                for eid, name, ts, rem, sig in evs:
                    left = (dt.datetime.fromisoformat(ts) - t).total_seconds() / 60
                    if left < -1:                       # o'tib ketgan
                        await db.execute("UPDATE events SET signaled=1 WHERE id=?", (eid,))
                    elif left <= SIGNAL_MIN and not sig:
                        await db.execute("UPDATE events SET signaled=1,reminded=1 WHERE id=?", (eid,))
                        await db.commit()
                        await publish_signal(bot, name)
                    elif left <= REMIND_MIN and not rem:
                        await db.execute("UPDATE events SET reminded=1 WHERE id=?", (eid,))
                        await db.commit()
                        await broadcast(bot,
                            f"⏰ {name} news'ga {int(left) + 1} daqiqa qoldi!\n"
                            f"{SIGNAL_MIN} daqiqa qolganda BUY/SELL signali yuboriladi.")
                await db.commit()
            if t.hour >= REPORT_HOUR_UTC and _last_report_date != t.date().isoformat():
                _last_report_date = t.date().isoformat()
                await broadcast(bot, await build_report())
        except Exception:
            logging.exception("scheduler xato")
        await asyncio.sleep(15)


async def setup(bot: Bot, dp: Dispatcher, gemini_ask):
    global _gemini
    _gemini = gemini_ask
    await init_db()
    dp.include_router(router)
    asyncio.create_task(scheduler(bot))
