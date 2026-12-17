"""
signals_module.py - avtomatik news signallari (ikki bosqichli) + tarif bo'yicha yetkazish.

Har bir news uchun jarayon (hammasi avtomatik):
  1) news'dan REMIND_MIN daqiqa oldin  -> eslatma (tugma bosganlar + obunachilar)
  2) news'dan BIAS_MIN daqiqa oldin    -> faqat yo'nalish: BUY/SELL "tayyorlaning" (signal emas)
  3) news chiqqan paytda narx yoziladi
  4) chiqqandan CONFIRM_WAIT_MIN daqiqa keyin narx tekshiriladi:
        taxmin tomonga >= CONFIRM_PIPS yursa -> haqiqiy signal (kirish, SL, TP)
        teskari yursa                        -> "bekor, kirmang"
        aniq yurmasa                         -> "aniq harakat yo'q, kirmang"
Faqat 4-bosqichdagi haqiqiy kirishlar statistikaga yoziladi. Natijalar avtomatik yoziladi.

Tariflar: Start / Pro / VIP kunlik signal limiti (PLAN_DAILY_CAP) bilan. VIP birinchi oladi.
Natija (TP/SL) kafolatlanmaydi.
"""
import asyncio
import datetime as dt
import logging
import os
import re

import aiosqlite
import billing
import econ_calendar
from aiogram import Router, Bot, Dispatcher
from aiogram.filters import Command
from aiogram.types import Message

DB = os.getenv("SIGNALS_DB_PATH", "signals.db")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.lstrip("-").isdigit()} or {6328362853}

PIP = 0.1                    # XAU/USD: 1 pip = $0.10 (broker bo'yicha farq qiladi, tekshiring)
SL_PIPS = 20                 # news signallari uchun SL (10 / 15 / 20 dan tanlang)
TP_PIPS = (100, 150, 200)    # TP1, TP2, TP3
MAX_SIGNALS_PER_DAY = 10
PLAN_DAILY_CAP = {"START": 5, "PRO": 7, "VIP": 10}   # kunlik MAKSIMUM (kafolat emas)
PLAN_ORDER = {"VIP": 0, "PRO": 1, "START": 2}        # kichik = birinchi yuboriladi

REMIND_MIN = 5               # eslatma: news'dan necha daqiqa oldin
BIAS_MIN = 3                 # yo'nalish: news'dan necha daqiqa oldin
CONFIRM_WAIT_MIN = 2.5       # news chiqqandan necha daqiqa keyin tasdiqlash
CONFIRM_PIPS = 20            # taxmin tomonga necha pips yursa tasdiqlanadi
PRICE_MAX_AGE_SEC = 120      # narx shundan eski bo'lsa signal berilmaydi
REPORT_HOUR_UTC = 21         # kunlik hisobot soati (UTC)
CALENDAR_SYNC_SEC = 7200     # kalendarni necha soniyada bir yangilash

router = Router()
_last_price: float | None = None
_last_price_at: dt.datetime | None = None
_gemini = None
_last_report_date: str | None = None
_record_history = None       # main.py dagi add_event funksiyasi (tarixni avtomatik yozish uchun)
_cal_status = {"at": None, "added": 0, "error": None}
TRACK_MIN = 30               # news'dan keyin necha daqiqa narx harakati yoziladi (tarix uchun)


def _is_test(name: str) -> bool:
    return str(name).upper().startswith("TEST")


def now() -> dt.datetime:
    return dt.datetime.utcnow().replace(microsecond=0)


def fresh_price() -> float | None:
    if _last_price is None or _last_price_at is None:
        return None
    return _last_price if (now() - _last_price_at).total_seconds() <= PRICE_MAX_AGE_SEC else None


# ---------------------------------------------------------------- DB
async def init_db():
    async with aiosqlite.connect(DB) as db:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, joined_at TEXT);
        CREATE TABLE IF NOT EXISTS reminders(user_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, ts TEXT,
            stage INTEGER DEFAULT 0, bias TEXT, reason TEXT,
            ref_price REAL, outcome TEXT, tracked INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS signals(
            id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, event TEXT,
            side TEXT, entry REAL, sl_pips INTEGER,
            tp1 INTEGER DEFAULT 0, tp2 INTEGER DEFAULT 0, tp3 INTEGER DEFAULT 0,
            max_pips REAL DEFAULT 0, status TEXT DEFAULT 'OPEN', pips REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS deliveries(
            signal_id INTEGER, user_id INTEGER, plan TEXT);
        CREATE TABLE IF NOT EXISTS news_track(
            id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER, name TEXT,
            ref_price REAL, start_ts TEXT, hi REAL, lo REAL, done INTEGER DEFAULT 0);
        """)
        # eski versiyadagi bazalar uchun ustunlarni qo'shamiz
        for col, typ in (("stage", "INTEGER DEFAULT 0"), ("bias", "TEXT"), ("reason", "TEXT"),
                         ("ref_price", "REAL"), ("outcome", "TEXT"), ("tracked", "INTEGER DEFAULT 0")):
            try:
                await db.execute(f"ALTER TABLE events ADD COLUMN {col} {typ}")
            except Exception:
                pass
        await db.commit()


async def register_user(user_id: int):
    """Mavjud /start handleringiz ichida chaqiring: await sm.register_user(m.from_user.id)"""
    async with aiosqlite.connect(DB) as db:
        await db.execute("INSERT OR IGNORE INTO users VALUES(?,?)",
                         (user_id, now().isoformat()))
        await db.commit()


async def _set_event(eid: int, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    async with aiosqlite.connect(DB) as db:
        await db.execute(f"UPDATE events SET {cols} WHERE id=?", (*fields.values(), eid))
        await db.commit()


# ---------------------------------------------------------------- yuborish
async def plans_map() -> dict[int, str]:
    m = await billing.active_plans()
    for a in ADMIN_IDS:
        m.setdefault(a, "VIP")
    return m


def _ordered(m: dict[int, str]):
    return sorted(m.items(), key=lambda kv: PLAN_ORDER.get(kv[1], 9))


async def _send(bot: Bot, uid: int, text: str):
    try:
        await bot.send_message(uid, text)
    except Exception as e:  # bloklagan foydalanuvchilar va h.k.
        logging.debug("send fail %s: %s", uid, e)
    await asyncio.sleep(0.05)  # Telegram limitidan oshmaslik uchun


async def notify_admins(bot: Bot, text: str):
    for a in ADMIN_IDS:
        await _send(bot, a, text)


async def broadcast(bot: Bot, text: str, kind: str = "subs", text_pro: str | None = None,
                    test: bool = False):
    """kind: 'subs' (obunachilar, VIP birinchi), 'remind' (obunachilar + eslatma yoqganlar).
    text_pro berilsa, Pro va VIP shu matnni oladi. test=True bo'lsa faqat adminlarga."""
    m = {a: "VIP" for a in ADMIN_IDS} if test else await plans_map()
    for uid, plan in _ordered(m):
        await _send(bot, uid, text_pro if (text_pro and plan in ("PRO", "VIP")) else text)
    if kind == "remind" and not test:
        async with aiosqlite.connect(DB) as db:
            rows = await (await db.execute("SELECT user_id FROM reminders")).fetchall()
        for (uid,) in rows:
            if uid not in m:
                await _send(bot, uid, text)


async def followup(bot: Bot, signal_id: int, text: str):
    """Signal qaysi foydalanuvchilarga yuborilgan bo'lsa, faqat o'shalarga."""
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute(
            "SELECT user_id, plan FROM deliveries WHERE signal_id=?", (signal_id,))).fetchall()
    for uid, _ in sorted(rows, key=lambda r: PLAN_ORDER.get(r[1], 9)):
        await _send(bot, uid, text)


async def today_signal_count() -> int:
    today = now().date().isoformat()
    async with aiosqlite.connect(DB) as db:
        return (await (await db.execute(
            "SELECT COUNT(*) FROM signals WHERE substr(created_at,1,10)=? AND event NOT LIKE 'TEST%'", (today,))).fetchone())[0]


# ---------------------------------------------------------------- eslatma / yo'nalish
async def toggle_reminder(uid: int) -> bool:
    """Eslatmani yoqadi/o'chiradi. Yoqilgan bo'lsa True qaytaradi."""
    async with aiosqlite.connect(DB) as db:
        row = await (await db.execute("SELECT 1 FROM reminders WHERE user_id=?", (uid,))).fetchone()
        if row:
            await db.execute("DELETE FROM reminders WHERE user_id=?", (uid,))
        else:
            await db.execute("INSERT INTO reminders VALUES(?)", (uid,))
        await db.commit()
    return not row


async def next_event():
    """Eng yaqin kelajakdagi news: (nom, datetime UTC) yoki None."""
    async with aiosqlite.connect(DB) as db:
        row = await (await db.execute(
            "SELECT name, ts FROM events WHERE ts > ? ORDER BY ts LIMIT 1",
            (now().isoformat(),))).fetchone()
    return (row[0], dt.datetime.fromisoformat(row[1])) if row else None


async def decide_side(event: str, price: float) -> tuple[str | None, str]:
    """Gemini'dan (BUY/SELL, sabab) so'raydi. Bank manipulyatsiyasini hisobga oladi."""
    if _gemini is None:
        return None, ""
    prompt = (
        f"XAU/USD narxi {price}. Bir necha daqiqadan keyin {event} news chiqadi. "
        "Katta banklar odatda news oldidan likvidlikni yig'ish uchun soxta harakat (fake move, "
        "stop-hunt) qiladi va spread kengayadi. Shuni tanqidiy hisobga olib, ushbu news bo'yicha "
        "tarixiy reaksiyaga tayanib quyidagi formatda o'zbek tilida javob ber:\n"
        "SIDE: BUY yoki SELL yoki SKIP (aniq ustunlik bo'lmasa SKIP)\n"
        "SEBAB: 1-2 qisqa gap"
    )
    ans = (await _gemini(prompt)).strip()
    if not ans:
        return None, "ERROR"   # Gemini javob bermadi (kalit/model/limit muammosi)
    m = re.search(r"SIDE\s*:\s*\**\s*(BUY|SELL|SKIP)", ans.upper())
    side = m.group(1) if m and m.group(1) != "SKIP" else None
    r = re.search(r"SEBAB\s*:\s*(.+)", ans, re.I | re.S)
    reason = (r.group(1).strip().replace("*", "")[:300]) if r else ""
    return side, reason


async def send_reminder(bot: Bot, name: str, left: float):
    await broadcast(bot,
        f"⏰ {name} news'ga ≈{max(1, round(left))} daqiqa qoldi!\n"
        f"{BIAS_MIN} daqiqa qolganda BUY/SELL yo'nalishi, news chiqqach narx tasdiqlasa "
        "kirish, SL va TP signali Gold signal obunachilariga yuboriladi.",
        "remind", test=_is_test(name))


async def send_bias(bot: Bot, ev: dict):
    name = ev["name"]
    price = fresh_price()
    if price is None:
        await notify_admins(bot, f"⚠️ {name}: narx yo'q yoki eski (TradingView webhook), signal o'tkazib yuborildi.")
        return await _set_event(ev["id"], stage=4, outcome="SKIP")
    if await today_signal_count() >= MAX_SIGNALS_PER_DAY:
        return await _set_event(ev["id"], stage=4, outcome="LIMIT")
    side, reason = await decide_side(name, price)
    if reason == "ERROR":
        err = getattr(_gemini, "last_error", None) or "noma'lum xato"
        await notify_admins(bot, f"⚠️ {name}: Gemini javob bermadi ({err}). Signal berilmadi. /diag ni tekshiring.")
        return await _set_event(ev["id"], stage=4, outcome="SKIP")
    if side is None:
        await broadcast(bot, f"📊 {name}: aniq yo'nalish yo'q, bu news bo'yicha signal bo'lmaydi.",
                        test=_is_test(name))
        return await _set_event(ev["id"], stage=4, outcome="SKIP")
    icon = "🟢 BUY" if side == "BUY" else "🔴 SELL"
    base = (f"📊 {name} — {BIAS_MIN} daqiqadan keyin chiqadi\n\n"
            f"{icon} ga tayyorlaning\n\n"
            "⚠️ Bu hali signal EMAS, kirmang! Kirish, SL va TP news chiqqandan keyin, "
            "narx taxminni tasdiqlasagina yuboriladi.")
    pro = base + (f"\n\n💡 Sabab: {reason}" if reason else "")
    await broadcast(bot, base, text_pro=pro, test=_is_test(name))
    await _set_event(ev["id"], stage=2, bias=side, reason=reason)


async def resolve_event(bot: Bot, ev: dict):
    name, side, ref = ev["name"], ev["bias"], ev["ref_price"]
    price = fresh_price()
    if price is None or ref is None:
        await notify_admins(bot, f"⚠️ {name}: tasdiqlash uchun narx yo'q, signal berilmadi.")
        return await _set_event(ev["id"], stage=4, outcome="SKIP")
    k = 1 if side == "BUY" else -1
    mv = k * (price - ref) / PIP
    if mv >= CONFIRM_PIPS:
        await create_signal(bot, name, side, price)
        outcome = "SIGNAL"
    elif mv <= -CONFIRM_PIPS:
        await broadcast(bot, f"❌ {name}: taxmin tasdiqlanmadi, narx teskari yurdi. Kirmang.", test=_is_test(name))
        outcome = "CANCEL"
    else:
        await broadcast(bot, f"⚪️ {name}: aniq harakat yo'q. Kirmang.", test=_is_test(name))
        outcome = "NOMOVE"
    await _set_event(ev["id"], stage=4, outcome=outcome)


async def create_signal(bot: Bot, event: str, side: str, entry: float):
    n = await today_signal_count()
    k = 1 if side == "BUY" else -1
    sl = entry - k * SL_PIPS * PIP
    tps = [entry + k * p * PIP for p in TP_PIPS]
    ts = now()
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute(
            "INSERT INTO signals(created_at,event,side,entry,sl_pips) VALUES(?,?,?,?,?)",
            (ts.isoformat(), event, side, entry, SL_PIPS))
        sid = cur.lastrowid
        await db.commit()
    text = (f"✅ {event} — signal #{n + 1} (tasdiqlandi)\n"
            f"🕐 {ts.strftime('%H:%M')} UTC\n\n"
            f"{'🟢 BUY' if side == 'BUY' else '🔴 SELL'} XAU/USD\n"
            f"Kirish: {entry:.2f}\n"
            f"SL: {sl:.2f} ({SL_PIPS} pips)\n"
            f"TP1: {tps[0]:.2f} ({TP_PIPS[0]} pips)\n"
            f"TP2: {tps[1]:.2f} ({TP_PIPS[1]} pips)\n"
            f"TP3: {tps[2]:.2f} ({TP_PIPS[2]} pips)\n\n"
            "TP1 ga yetsa SL kirish narxiga (breakeven) ko'chiriladi.\n"
            "⚠️ News paytida spread kengayadi va slippage bo'ladi. Natija kafolatlanmaydi, risk o'zingizda.")
    m = {a: "VIP" for a in ADMIN_IDS} if _is_test(event) else await plans_map()
    for uid, plan in _ordered(m):          # VIP birinchi
        if n >= PLAN_DAILY_CAP.get(plan, 0):
            continue                        # tarifning kunlik limiti
        await _send(bot, uid, text)
        async with aiosqlite.connect(DB) as db:
            await db.execute("INSERT INTO deliveries VALUES(?,?,?)", (sid, uid, plan))
            await db.commit()


# ---------------------------------------------------------------- narxni kuzatish
async def update_price(bot: Bot, price: float):
    """TradingView webhook narx yuborganda shuni chaqiring."""
    global _last_price, _last_price_at
    _last_price, _last_price_at = price, now()
    async with aiosqlite.connect(DB) as db:   # tarix uchun yuqori/past narxni yangilaymiz
        await db.execute("UPDATE news_track SET hi=MAX(hi,?), lo=MIN(lo,?) WHERE done=0", (price, price))
        await db.commit()
    msgs: list[tuple[int, str]] = []
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute(
            "SELECT id,event,side,entry,sl_pips,tp1,tp2,tp3,max_pips FROM signals "
            "WHERE status='OPEN'")).fetchall()
        for sid, ev, side, entry, slp, t1, t2, t3, mx in rows:
            k = 1 if side == "BUY" else -1
            mv = k * (price - entry) / PIP          # pips (+ foyda / - zarar)
            mx = max(mx, mv)
            new_t1 = (not t1) and mv >= TP_PIPS[0]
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
                msgs.append((sid, f"✅ Signal yopildi: {ev} {side}\nNatija: {status} ({pips:+.0f} pips)\n"
                                  f"Narx maksimal {mx:.0f} pips yurdi."))
            elif new_t1:
                msgs.append((sid, f"🎯 {ev} {side}: TP1 ({TP_PIPS[0]} pips) bajarildi!\n"
                                  "SL kirish narxiga (breakeven) ko'chirildi."))
        await db.commit()
    for sid, text in msgs:
        await followup(bot, sid, text)


# ---------------------------------------------------------------- hisobot
async def build_report(include_users: bool = True) -> str:
    today = now().date().isoformat()
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute(
            "SELECT created_at,event,side,status,pips,max_pips,tp1,tp2,tp3 FROM signals "
            "WHERE substr(created_at,1,10)=? AND event NOT LIKE 'TEST%' ORDER BY id", (today,))).fetchall()
        new = (await (await db.execute(
            "SELECT COUNT(*) FROM users WHERE substr(joined_at,1,10)=?", (today,))).fetchone())[0]
        cancelled = (await (await db.execute(
            "SELECT COUNT(*) FROM events WHERE substr(ts,1,10)=? AND outcome IN ('CANCEL','NOMOVE') AND name NOT LIKE 'TEST%'",
            (today,))).fetchone())[0]
    users_line = f"🆕 Yangi foydalanuvchilar: {new}\n" if include_users else ""
    canc_line = f"Bekor qilingan news: {cancelled}\n" if cancelled else ""
    if not rows:
        return f"📅 {today}: bugun tasdiqlangan signal bo'lmadi.\n{canc_line}{users_line}".strip()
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
            f"{canc_line}Sof natija: {total:+.0f} pips\n"
            f"{users_line}\n{lines}")


async def build_week() -> str:
    since = (now() - dt.timedelta(days=7)).isoformat()
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute(
            "SELECT status,pips,tp1,tp2,tp3 FROM signals WHERE created_at>=? AND event NOT LIKE 'TEST%'", (since,))).fetchall()
        cancelled = (await (await db.execute(
            "SELECT COUNT(*) FROM events WHERE ts>=? AND outcome IN ('CANCEL','NOMOVE') AND name NOT LIKE 'TEST%'",
            (since,))).fetchone())[0]
    if not rows:
        return "📈 Oxirgi 7 kunda tasdiqlangan signal bo'lmadi."
    c = lambda s: sum(1 for r in rows if r[0] == s)
    return (f"📈 Oxirgi 7 kun\n\nSignallar: {len(rows)}\n"
            f"TP3: {c('TP3')} | Breakeven: {c('BE')} | SL: {c('SL')} | Ochiq: {c('OPEN')}\n"
            f"TP1 yetgan: {sum(r[2] for r in rows)} | TP2 yetgan: {sum(r[3] for r in rows)}\n"
            f"Bekor qilingan news: {cancelled}\n"
            f"Sof natija: {sum(r[1] for r in rows):+.0f} pips")


# ---------------------------------------------------------------- kalendar
async def sync_calendar() -> int:
    events = await econ_calendar.fetch_events()
    added = 0
    async with aiosqlite.connect(DB) as db:
        for name, ts in events:
            if ts <= now():
                continue
            exists = await (await db.execute(
                "SELECT 1 FROM events WHERE ts=?", (ts.isoformat(),))).fetchone()
            if not exists:
                await db.execute("INSERT INTO events(name, ts) VALUES(?,?)", (name, ts.isoformat()))
                added += 1
        await db.commit()
    return added


async def calendar_loop(bot: Bot):
    failed_notified = False
    while True:
        try:
            added = await sync_calendar()
            logging.info("kalendar yangilandi, yangi news: %s", added)
            _cal_status.update(at=now(), added=added, error=None)
            failed_notified = False
        except Exception as e:
            logging.exception("kalendarni olib bo'lmadi")
            _cal_status.update(at=now(), error=f"{type(e).__name__}: {str(e)[:150]}")
            if not failed_notified:
                failed_notified = True
                await notify_admins(bot, "⚠️ Iqtisodiy kalendarni olib bo'lmadi. Keyingi urinishda qayta uriniladi. "
                                         "Zarur bo'lsa /addnews bilan qo'lda qo'shing.")
        await asyncio.sleep(CALENDAR_SYNC_SEC)


# ---------------------------------------------------------------- tarixni avtomatik yozish
def codes_for(name: str) -> list[str]:
    n = name.lower()
    out = []
    if "core cpi" in n:
        out.append("CORE_CPI")
    if re.search(r"\bcpi\b", n.replace("core cpi", "")):
        out.append("CPI")
    if "nfp" in n or "non-farm" in n:
        out.append("NFP")
    if "fomc" in n or "federal funds" in n:
        out.append("FOMC")
    if "ppi" in n:
        out.append("PPI")
    if "gdp" in n:
        out.append("GDP")
    return out


async def process_tracking():
    """Har bir news chiqqanda narxni yozib boradi va TRACK_MIN dan keyin tarixga qo'shadi."""
    t = now()
    async with aiosqlite.connect(DB) as db:
        db.row_factory = aiosqlite.Row
        new = [dict(r) for r in await (await db.execute(
            "SELECT * FROM events WHERE tracked=0 AND ts <= ? AND ts > ?",
            (t.isoformat(), (t - dt.timedelta(minutes=3)).isoformat()))).fetchall()]
    for ev in new:
        await _set_event(ev["id"], tracked=1)
        price = fresh_price()
        if price is None or _is_test(ev["name"]) or not codes_for(ev["name"]):
            continue
        async with aiosqlite.connect(DB) as db:
            await db.execute(
                "INSERT INTO news_track(event_id,name,ref_price,start_ts,hi,lo) VALUES(?,?,?,?,?,?)",
                (ev["id"], ev["name"], price, t.isoformat(), price, price))
            await db.commit()
    async with aiosqlite.connect(DB) as db:
        db.row_factory = aiosqlite.Row
        due = [dict(r) for r in await (await db.execute(
            "SELECT * FROM news_track WHERE done=0 AND start_ts <= ?",
            ((t - dt.timedelta(minutes=TRACK_MIN)).isoformat(),))).fetchall()]
    for r in due:
        final = fresh_price()
        started = dt.datetime.fromisoformat(r["start_ts"])
        if final is None:
            if (t - started).total_seconds() > (TRACK_MIN + 15) * 60:   # narx kelmadi, voz kechamiz
                async with aiosqlite.connect(DB) as db:
                    await db.execute("UPDATE news_track SET done=1 WHERE id=?", (r["id"],))
                    await db.commit()
            continue
        ref, hi, lo = r["ref_price"], r["hi"], r["lo"]
        up, dn = hi - ref, ref - lo
        if up >= dn:
            direction, move, otkat = "▲", up, max(0.0, hi - final)
        else:
            direction, move, otkat = "▼", dn, max(0.0, final - lo)
        if _record_history:
            for code in codes_for(r["name"]):
                await _record_history(
                    news_code=code, event_date=r["start_ts"][:10], year=int(r["start_ts"][:4]),
                    price=ref, direction=direction, move_pts=round(move, 2), otkat_pts=round(otkat, 2),
                    extra_info=f"avto ({TRACK_MIN} daq)", created_at=t.strftime("%Y-%m-%d %H:%M"))
        async with aiosqlite.connect(DB) as db:
            await db.execute("UPDATE news_track SET done=1 WHERE id=?", (r["id"],))
            await db.commit()


# ---------------------------------------------------------------- diagnostika
async def diag_lines() -> str:
    t = now()
    if _last_price is None or _last_price_at is None:
        price_line = "💲 Narx: YO'Q (TradingView webhook kelmayapti!)"
    else:
        age = int((t - _last_price_at).total_seconds())
        state = "yangi ✅" if fresh_price() is not None else "ESKI ❌ (signal berilmaydi)"
        price_line = f"💲 Narx: {_last_price} ({age} soniya oldin, {state})"
    async with aiosqlite.connect(DB) as db:
        upcoming = (await (await db.execute("SELECT COUNT(*) FROM events WHERE ts>?", (t.isoformat(),))).fetchone())[0]
        tracking = (await (await db.execute("SELECT COUNT(*) FROM news_track WHERE done=0")).fetchone())[0]
        users = (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
    nxt = await next_event()
    plans = await billing.active_plans()
    cal_at = _cal_status["at"]
    if cal_at is None:
        cal = "hali yangilanmagan"
    elif _cal_status["error"]:
        cal = f"XATO: {_cal_status['error']}"
    else:
        cal = f"{cal_at:%H:%M} UTC da yangilandi, yangi: {_cal_status['added']}"
    err = getattr(_gemini, "last_error", None)
    gem = "ishlayapti ✅" if _gemini and not err else f"XATO: {err}" if err else "ulanmagan"
    nxt_line = f"{nxt[0]} — {nxt[1]:%Y-%m-%d %H:%M} UTC" if nxt else "yo'q"
    return (f"🩺 Diagnostika\n\n{price_line}\n"
            f"📅 Kalendar: {cal}\n"
            f"📅 Kelgusi news'lar: {upcoming} ta, eng yaqini: {nxt_line}\n"
            f"🤖 Gemini: {gem}\n"
            f"💎 Faol obunachilar: {len(plans)}\n"
            f"👥 Foydalanuvchilar: {users}\n"
            f"📈 Narx yozilayotgan news'lar: {tracking}")


@router.message(Command("testnews"))
async def cmd_testnews(m: Message):
    """Admin: butun zanjirni sinash. 6 daqiqadan keyingi TEST news; xabarlar faqat adminlarga boradi."""
    if m.from_user.id not in ADMIN_IDS:
        return
    ts = now() + dt.timedelta(minutes=6)
    async with aiosqlite.connect(DB) as db:
        await db.execute("INSERT INTO events(name, ts) VALUES(?,?)", ("TEST", ts.isoformat()))
        await db.commit()
    await m.answer(f"🧪 TEST news {ts:%H:%M} UTC ga qo'yildi. Faqat sizga xabar keladi: 5 daqiqa oldin eslatma, "
                   "3 daqiqa oldin yo'nalish, so'ng tasdiqlash. Kelmasa /diag ni tekshiring.")


# ---------------------------------------------------------------- scheduler
async def process_events(bot: Bot):
    t = now()
    async with aiosqlite.connect(DB) as db:
        db.row_factory = aiosqlite.Row
        rows = [dict(r) for r in await (await db.execute(
            "SELECT * FROM events WHERE stage < 4 AND ts > ? ORDER BY ts",
            ((t - dt.timedelta(minutes=30)).isoformat(),))).fetchall()]
    for ev in rows:
        ts = dt.datetime.fromisoformat(ev["ts"])
        left = (ts - t).total_seconds() / 60            # news'gacha daqiqa (chiqqandan keyin manfiy)
        st = ev["stage"] or 0
        if st == 0 and left <= REMIND_MIN:
            if left > BIAS_MIN:
                await send_reminder(bot, ev["name"], left)
            await _set_event(ev["id"], stage=1)
            st = 1
        if st == 1 and left <= BIAS_MIN:
            if left > 0.5:
                await send_bias(bot, ev)
            else:                                        # bot kech ishga tushgan
                await _set_event(ev["id"], stage=4, outcome="MISSED")
            continue
        if st == 2 and left <= 0:
            price = fresh_price()
            if price is None:
                await notify_admins(bot, f"⚠️ {ev['name']}: news paytida narx yo'q, signal berilmaydi.")
                await _set_event(ev["id"], stage=4, outcome="SKIP")
            else:
                await _set_event(ev["id"], stage=3, ref_price=price)
            continue
        if st == 3 and -left >= CONFIRM_WAIT_MIN:
            await resolve_event(bot, ev)


async def scheduler(bot: Bot):
    global _last_report_date
    while True:
        try:
            await process_events(bot)
            await process_tracking()
            t = now()
            if t.hour >= REPORT_HOUR_UTC and _last_report_date != t.date().isoformat():
                _last_report_date = t.date().isoformat()
                await broadcast(bot, await build_report(include_users=False))
        except Exception:
            logging.exception("scheduler xato")
        await asyncio.sleep(10)


# ---------------------------------------------------------------- buyruqlar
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


@router.message(Command("events"))
async def cmd_events(m: Message):
    """Admin: avtomatik olingan kelgusi news'lar ro'yxati."""
    if m.from_user.id not in ADMIN_IDS:
        return
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute(
            "SELECT name, ts FROM events WHERE ts > ? ORDER BY ts LIMIT 15", (now().isoformat(),))).fetchall()
    await m.answer("📅 Kelgusi news'lar (UTC):\n" + ("\n".join(f"{ts[:16].replace('T', ' ')}  {n}" for n, ts in rows)
                                                     or "Hozircha yo'q (kalendar yangilanishini kuting)"))


@router.message(Command("addnews"))
async def cmd_addnews(m: Message):
    """Zaxira: /addnews 2026-12-18 13:30 CPI  (vaqt UTC da). Odatda kerak emas, kalendar avtomatik."""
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


@router.message(Command("week"))
async def cmd_week(m: Message):
    plan = (await plans_map()).get(m.from_user.id)
    if plan not in ("PRO", "VIP"):
        return await m.answer("📈 Haftalik statistika Pro va VIP tariflarda. Tariflar: /tariflar")
    await m.answer(await build_week())


@router.message(Command("lot"))
async def cmd_lot(m: Message):
    """VIP: /lot 1000 1   (balans $, risk %)"""
    plan = (await plans_map()).get(m.from_user.id)
    if plan != "VIP":
        return await m.answer("🧮 Lot hisoblagich VIP tarifda. Tariflar: /tariflar")
    try:
        _, bal, risk = m.text.split()
        bal, risk = float(bal), float(risk)
        assert bal > 0 and 0 < risk <= 100
    except Exception:
        return await m.answer("Format: /lot 1000 1   (balans $ va risk %)")
    risk_usd = bal * risk / 100
    pip_value = PIP * 100                 # 1 lot = 100 oz => 1 pip (0.1$) = 10$
    lot = risk_usd / (SL_PIPS * pip_value)
    await m.answer(f"🧮 Balans ${bal:,.0f}, risk {risk}% = ${risk_usd:,.2f}\n"
                   f"SL {SL_PIPS} pips uchun lot ≈ {lot:.2f}\n"
                   "(1 lot = 100 oz deb hisoblandi; brokeringizda kontrakt hajmini tekshiring.)")


async def setup(bot: Bot, dp: Dispatcher, gemini_ask, record_history=None):
    global _gemini, _record_history
    _gemini = gemini_ask
    _record_history = record_history
    await init_db()
    await billing.init_db()
    dp.include_router(router)
    dp.include_router(billing.router)
    asyncio.create_task(calendar_loop(bot))
    asyncio.create_task(scheduler(bot))
