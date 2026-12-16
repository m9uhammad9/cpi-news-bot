import asyncio
import hmac
import html
import logging
import os
import re
import time
from datetime import datetime, timezone

import aiosqlite
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("xauusd-bot")

# --------------------------------------------------------------------------
# Sozlamalar. Maxfiy qiymatlar FAQAT environment variable orqali beriladi.
# --------------------------------------------------------------------------
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
if not BOT_TOKEN or not WEBHOOK_SECRET:
    raise SystemExit("BOT_TOKEN va WEBHOOK_SECRET environment variable sifatida berilishi shart.")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
PORT = int(os.getenv("PORT", "8080"))
# Railway'da bu yo'l Volume ichida bo'lishi kerak (masalan /data/cpi_xauusd.db),
# aks holda har deploy'da baza o'chib ketadi.
DB_NAME = os.getenv("DB_PATH", "cpi_xauusd.db")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}

NEWS_TYPES = [
    ("CPI", "📊 CPI (Infilyatsiya)"),
    ("NFP", "👥 NFP (Mehnat bozori)"),
    ("FOMC", "🏦 FOMC / Stavka"),
    ("PPI", "🏭 PPI"),
    ("CORE_CPI", "📈 Core CPI"),
    ("GDP", "🌍 GDP (YaIM)"),
]
VALID_CODES = {code for code, _ in NEWS_TYPES}
FORECAST_LABEL = "🔮 Yangilik Taxmini (AI)"

# Signal qoidalari
MIN_SAMPLES = 5        # signal uchun kamida shuncha tarixiy voqea kerak
BIAS_EDGE = 0.2        # ▲/▼ farqi kamida 20% bo'lsa yo'nalish beriladi
FAKE_RATIO = 0.6       # otkat impulsning 60%+ ini qaytarsa "soxta harakat" deb sanaladi

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
_signal_locks = {code: asyncio.Lock() for code in VALID_CODES}
_last_ai: dict[int, float] = {}
_bg_tasks: set[asyncio.Task] = set()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# Matn yordamchilari
# --------------------------------------------------------------------------
def to_safe_html(text: str) -> str:
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    cleaned = cleaned.replace("*", "").replace("#", "").replace("`", "")
    return html.escape(cleaned)


def split_text(text: str, limit: int = 3800) -> list[str]:
    parts: list[str] = []
    cur = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts or [""]


async def send_safe_html(target: Message, text: str, reply_markup=None):
    for i, part in enumerate(split_text(text)):
        markup = reply_markup if i == 0 else None
        try:
            await target.answer(part, parse_mode="HTML", reply_markup=markup)
        except Exception:
            plain = re.sub(r"<[^>]+>", "", part)
            await target.answer(plain, reply_markup=markup)


# --------------------------------------------------------------------------
# Baza
# --------------------------------------------------------------------------
async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS cpi_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                news_code TEXT NOT NULL,
                event_date TEXT NOT NULL,
                year INTEGER NOT NULL,
                price REAL DEFAULT 0.0,
                direction TEXT DEFAULT '▲',
                move_pts REAL DEFAULT 0.0,
                otkat_pts REAL DEFAULT 0.0,
                extra_info TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        # Takroriy yozuvlarni tozalaymiz va bitta voqea = bitta yozuv qoidasini qo'yamiz
        await db.execute(
            """
            DELETE FROM cpi_events WHERE id NOT IN (
                SELECT MAX(id) FROM cpi_events GROUP BY news_code, event_date
            )
            """
        )
        await db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_event ON cpi_events(news_code, event_date)"
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                subscribed INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                news_code TEXT NOT NULL,
                event_stamp INTEGER NOT NULL,
                bias TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        await db.commit()


async def add_event(
    news_code: str,
    event_date: str,
    year: int,
    price: float = 0.0,
    direction: str = "▲",
    move_pts: float = 0.0,
    otkat_pts: float = 0.0,
    extra_info: str = "",
):
    # INSERT OR REPLACE: bir xil (kod, sana) qayta kelsa yangilanadi va yangi id oladi,
    # shu sababli signal keshi avtomatik eskirgan hisoblanadi.
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT OR REPLACE INTO cpi_events (
                news_code, event_date, year, price, direction,
                move_pts, otkat_pts, extra_info, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                news_code.upper(),
                event_date,
                year,
                price,
                direction,
                abs(move_pts),
                abs(otkat_pts),
                extra_info,
                utc_now().strftime("%Y-%m-%d %H:%M"),
            ),
        )
        await db.commit()


async def get_events(
    code: str | None,
    years_back: int | None = None,
    limit: int = 200,
) -> list[dict]:
    conds, args = [], []
    if code:
        conds.append("news_code = ?")
        args.append(code.upper())
    if years_back:
        conds.append("year >= ?")
        args.append(utc_now().year - years_back + 1)
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            f"SELECT * FROM cpi_events {where} ORDER BY event_date DESC, id DESC LIMIT ?",
            (*args, limit),
        )
        return [dict(r) for r in await cur.fetchall()]


async def latest_event_id(code: str) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT COALESCE(MAX(id), 0) FROM cpi_events WHERE news_code = ?", (code,)
        )
        row = await cur.fetchone()
        return int(row[0])


async def upsert_user(user_id: int, subscribed: int = 1):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, subscribed, created_at) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET subscribed = excluded.subscribed
            """,
            (user_id, subscribed, utc_now().strftime("%Y-%m-%d %H:%M")),
        )
        await db.commit()


async def get_subscribers() -> list[int]:
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("SELECT user_id FROM users WHERE subscribed = 1")
        return [int(r[0]) for r in await cur.fetchall()]


# --------------------------------------------------------------------------
# Signal mantiqi (hamma uchun bir xil: bir marta hisoblanadi va bazada saqlanadi)
# --------------------------------------------------------------------------
def compute_stats(rows: list[dict]) -> dict | None:
    n = len(rows)
    if n == 0:
        return None
    up = sum(1 for r in rows if r["direction"] == "▲")
    dn = sum(1 for r in rows if r["direction"] == "▼")
    fake = sum(
        1 for r in rows if r["move_pts"] > 0 and r["otkat_pts"] / r["move_pts"] >= FAKE_RATIO
    )
    return {
        "n": n,
        "up": up,
        "dn": dn,
        "avg_move": sum(r["move_pts"] for r in rows) / n,
        "avg_otkat": sum(r["otkat_pts"] for r in rows) / n,
        "max_move": max(r["move_pts"] for r in rows),
        "fake_rate": fake / n,
    }


def build_signal(rows: list[dict]) -> dict:
    s = compute_stats(rows)
    if not s or s["n"] < MIN_SAMPLES:
        return {"bias": "NEUTRAL", "manip": "UNKNOWN", "stats": s, "insufficient": True}
    directional = max(s["up"] + s["dn"], 1)
    score = (s["up"] - s["dn"]) / directional
    if score >= BIAS_EDGE:
        bias = "BUY"
    elif score <= -BIAS_EDGE:
        bias = "SELL"
    else:
        bias = "NEUTRAL"
    fr = s["fake_rate"]
    manip = "HIGH" if fr >= 0.5 else "MEDIUM" if fr >= 0.3 else "LOW"
    return {"bias": bias, "manip": manip, "stats": s, "insufficient": False}


BIAS_LABEL = {
    "BUY": "🟢 BUY (yuqoriga)",
    "SELL": "🔴 SELL (pastga)",
    "NEUTRAL": "⚪ NEYTRAL (kuting)",
}
MANIP_LABEL = {
    "HIGH": "🔴 YUQORI",
    "MEDIUM": "🟠 O‘RTA",
    "LOW": "🟢 PAST",
    "UNKNOWN": "⚪ noma’lum",
}


def plan_text(sig: dict) -> str:
    if sig["insufficient"]:
        return f"Tarixiy ma’lumot yetarli emas (kamida {MIN_SAMPLES} ta voqea kerak). Signal berilmaydi."
    if sig["bias"] == "NEUTRAL":
        return "Aniq yo‘nalish ustunligi yo‘q. Yangilikdan keyin kuting, bozorga shoshilib kirmang."
    s = sig["stats"]
    side = "yuqoriga" if sig["bias"] == "BUY" else "pastga"
    if sig["manip"] == "HIGH":
        return (
            f"Birinchi impulsga kirmang: narx ko‘pincha avval likvidlikni olib (stop-hunt), keyin qaytadi "
            f"(o‘rtacha otkat ~{s['avg_otkat']:.0f} pt). Otkat tugab, narx {side} yurishni tasdiqlagach kiring."
        )
    if sig["manip"] == "MEDIUM":
        return "Impuls tasdig‘ini (yopilgan sham) kuting va kichik hajm bilan kiring."
    return f"Impuls yo‘nalishi odatda saqlangan. Otkatda {side} kirishni ko‘rib chiqish mumkin."


def render_signal(code: str, sig: dict, comment: str | None, stamp: int, created_at: str) -> str:
    s = sig["stats"]
    lines = [f"🎯 <b>XAU/USD — {html.escape(code)} signali</b>", ""]
    lines.append(f"Yo‘nalish: <b>{BIAS_LABEL[sig['bias']]}</b>")
    if s:
        directional = max(s["up"] + s["dn"], 1)
        lines.append(
            f"Tarixiy ustunlik: {s['up'] / directional * 100:.0f}% ▲ / "
            f"{s['dn'] / directional * 100:.0f}% ▼ ({s['n']} ta voqea)"
        )
        lines.append(
            f"Kutilgan yurish: ~{s['avg_move']:.1f} pt | o‘rtacha otkat: ~{s['avg_otkat']:.1f} pt"
        )
        lines.append(
            f"Manipulyatsiya xavfi: <b>{MANIP_LABEL[sig['manip']]}</b> "
            f"({s['fake_rate'] * 100:.0f}% voqeada otkat impulsning {int(FAKE_RATIO * 100)}%+ qismini qaytargan)"
        )
    lines += ["", f"📌 <b>Reja:</b> {html.escape(plan_text(sig))}"]
    if comment:
        lines += ["", f"🧠 <b>AI tanqidiy izoh:</b>\n{comment}"]
    lines += [
        "",
        f"🕒 {created_at} UTC | 🆔 {html.escape(code)}-{stamp}",
        "⚠️ Bu moliyaviy maslahat emas, faqat tahliliy ehtimol.",
    ]
    return "\n".join(lines)


async def _run_gemini(prompt: str, temperature: float = 0.0) -> str | None:
    if _client is None:
        return None
    try:
        resp = await asyncio.wait_for(
            asyncio.to_thread(
                _client.models.generate_content,
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=temperature),
            ),
            timeout=45,
        )
        raw = (resp.text or "").strip()
        return raw or None
    except Exception:
        log.exception("Gemini xatosi")
        return None


def _rows_summary(rows: list[dict], limit: int) -> str:
    return "\n".join(
        f"- [{r['news_code']}] {r['event_date']} | Narx: {r['price']} | "
        f"Yurish {r['direction']}: {r['move_pts']} pt | Otkat: {r['otkat_pts']} pt"
        for r in rows[:limit]
    ) or "Bazada tarixiy yozuv yo‘q."


async def ai_comment(code: str, sig: dict, rows: list[dict]) -> str | None:
    if sig["insufficient"]:
        return None
    s = sig["stats"]
    prompt = (
        "Siz XAU/USD makro tahlilchisiz. O‘zbek tilida, 3-4 gapda, tanqidiy yozing. "
        "Yulduzcha (**) va hashtag (#) ishlatmang.\n"
        f"Yangilik: {code}\n"
        f"Hisoblangan signal: {sig['bias']}, manipulyatsiya xavfi: {sig['manip']}, "
        f"▲ {s['up']} / ▼ {s['dn']}, o‘rtacha yurish {s['avg_move']:.1f} pt, o‘rtacha otkat {s['avg_otkat']:.1f} pt.\n"
        f"Tarix:\n{_rows_summary(rows, 12)}\n\n"
        "Vazifa: (1) bu signal nima uchun noto‘g‘ri chiqishi mumkinligini ayting; "
        "(2) yirik ishtirokchilar likvidlikni olishi (stop-hunt, soxta breakout) ehtimoli ikkala yo‘nalishda qanday ko‘rinishini yozing; "
        "(3) signal qaysi holatda bekor bo‘lishini ayting. Signalni o‘zgartirmang, yangi BUY/SELL chiqarmang."
    )
    raw = await _run_gemini(prompt, temperature=0.0)
    if not raw:
        return None
    return to_safe_html(raw)[:900]


async def get_signal(code: str) -> dict:
    """Har bir voqea holati uchun signal bir marta hisoblanadi; hamma foydalanuvchi bir xil matnni oladi."""
    async with _signal_locks[code]:
        stamp = await latest_event_id(code)
        async with aiosqlite.connect(DB_NAME) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM signals WHERE news_code = ? AND event_stamp = ? ORDER BY id DESC LIMIT 1",
                (code, stamp),
            )
            row = await cur.fetchone()
            if row:
                return dict(row)

        rows = await get_events(code, years_back=5, limit=60)
        sig = build_signal(rows)
        comment = await ai_comment(code, sig, rows)
        created_at = utc_now().strftime("%Y-%m-%d %H:%M")
        text = render_signal(code, sig, comment, stamp, created_at)
        async with aiosqlite.connect(DB_NAME) as db:
            await db.execute(
                "INSERT INTO signals (news_code, event_stamp, bias, text, created_at) VALUES (?, ?, ?, ?, ?)",
                (code, stamp, sig["bias"], text, created_at),
            )
            await db.commit()
        return {"news_code": code, "event_stamp": stamp, "bias": sig["bias"], "text": text}


async def broadcast(text: str) -> tuple[int, int]:
    sent = failed = 0
    for uid in await get_subscribers():
        try:
            await bot.send_message(uid, text, parse_mode="HTML")
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.send_message(uid, text, parse_mode="HTML")
                sent += 1
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            await upsert_user(uid, 0)  # bot bloklangan, obunani o'chiramiz
            failed += 1
        except Exception:
            log.exception("Yuborishda xato: %s", uid)
            failed += 1
        await asyncio.sleep(0.05)  # Telegram limiti (~30 xabar/soniya) ichida qolish uchun
    return sent, failed


async def broadcast_signal(code: str) -> tuple[int, int]:
    sig = await get_signal(code)
    return await broadcast(sig["text"])


# --------------------------------------------------------------------------
# Savol-javob (AI)
# --------------------------------------------------------------------------
def cooldown_left(user_id: int, seconds: int = 10) -> int:
    now = time.monotonic()
    last = _last_ai.get(user_id, 0.0)
    if now - last < seconds:
        return int(seconds - (now - last)) + 1
    _last_ai[user_id] = now
    return 0


async def ask_question(question: str, rows: list[dict]) -> str:
    prompt = (
        "Siz XAU/USD va makro yangiliklar (CPI, NFP, FOMC, PPI, CORE_CPI, GDP) bo‘yicha yordamchisiz. "
        "Javobni o‘zbek tilida, yulduzcha (**) ishlatmasdan yozing. "
        "O‘zingizdan yangi BUY/SELL signal chiqarmang: signal uchun foydalanuvchiga "
        "'🔮 Yangilik Taxmini (AI)' tugmasini bosishni ayting.\n"
        f"Oxirgi tarixiy yozuvlar:\n{_rows_summary(rows, 15)}\n\n"
        f"Foydalanuvchi savoli: {question}\n"
        "Qisqa, aniq javob bering. Oxirida qisqa risk eslatmasi bering."
    )
    raw = await _run_gemini(prompt, temperature=0.3)
    if not raw:
        if _client is None:
            return "⚠️ AI hozircha sozlanmagan (GEMINI_API_KEY yo‘q)."
        return "⚠️ AI hozir javob bera olmadi, birozdan keyin qayta urinib ko‘ring."
    return to_safe_html(raw)


# --------------------------------------------------------------------------
# Telegram: menyu va handlerlar
# --------------------------------------------------------------------------
main_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 CPI (Infilyatsiya)"), KeyboardButton(text="👥 NFP (Mehnat bozori)")],
        [KeyboardButton(text="🏦 FOMC / Stavka"), KeyboardButton(text="🏭 PPI")],
        [KeyboardButton(text="📈 Core CPI"), KeyboardButton(text="🌍 GDP (YaIM)")],
        [KeyboardButton(text=FORECAST_LABEL)],
    ],
    resize_keyboard=True,
)


def years_kb(code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="1 yillik", callback_data=f"yrs:{code}:1"),
                InlineKeyboardButton(text="2 yillik", callback_data=f"yrs:{code}:2"),
            ],
            [
                InlineKeyboardButton(text="3 yillik", callback_data=f"yrs:{code}:3"),
                InlineKeyboardButton(text="5 yillik", callback_data=f"yrs:{code}:5"),
            ],
            [InlineKeyboardButton(text="🗂 Barcha tarix", callback_data=f"yrs:{code}:all")],
        ]
    )


def is_admin(message: Message) -> bool:
    return bool(message.from_user) and message.from_user.id in ADMIN_IDS


@dp.message(CommandStart())
async def cmd_start(message: Message):
    await upsert_user(message.from_user.id, 1)
    await send_safe_html(
        message,
        "Assalomu alaykum! <b>XAU/USD CPI & Makro Tarix Bot</b>iga xush kelibsiz.\n\n"
        "• Menyudan <b>CPI</b> yoki boshqa yangilikni tanlang.\n"
        "• <b>🔮 Yangilik Taxmini (AI)</b> — hamma uchun bir xil signal.\n"
        "• Signal yangilanishlarini olishni to‘xtatish: /stop, qayta yoqish: /start",
        reply_markup=main_menu,
    )


@dp.message(Command("stop"))
async def cmd_stop(message: Message):
    await upsert_user(message.from_user.id, 0)
    await send_safe_html(message, "Obuna o‘chirildi. Qayta yoqish uchun /start bosing.")


@dp.message(Command("addtest"))
async def cmd_addtest(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    now = utc_now()
    day = now.strftime("%Y-%m-%d")
    prev = datetime.fromtimestamp(now.timestamp() - 86400, timezone.utc).strftime("%Y-%m-%d")
    await add_event("CPI", day, now.year, 2685.50, "▲", 24.0, 9.5, "Test yozuv")
    await add_event("CPI", prev, int(prev[:4]), 2661.00, "▼", 31.0, 22.0, "Test yozuv")
    await send_safe_html(
        message,
        "✅ CPI uchun 2 ta test yozuv qo‘shildi (▲ va ▼). O‘chirish: /cleartest",
    )


@dp.message(Command("cleartest"))
async def cmd_cleartest(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("DELETE FROM cpi_events WHERE extra_info = 'Test yozuv'")
        await db.commit()
    await send_safe_html(message, f"🧹 {cur.rowcount} ta test yozuv o‘chirildi.")


@dp.message(Command("broadcast"))
async def cmd_broadcast(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    parts = (message.text or "").split()
    code = parts[1].upper() if len(parts) > 1 else ""
    if code not in VALID_CODES:
        await send_safe_html(
            message, "Foydalanish: <code>/broadcast CPI</code>\nKodlar: " + ", ".join(sorted(VALID_CODES))
        )
        return
    sent, failed = await broadcast_signal(code)
    await send_safe_html(message, f"📣 Yuborildi: {sent} ta, xato: {failed} ta.")


@dp.message(F.text.in_([label for _, label in NEWS_TYPES]))
async def choose_news(message: Message):
    code = {label: c for c, label in NEWS_TYPES}[message.text]
    await send_safe_html(
        message,
        f"<b>{html.escape(message.text)}</b> bo‘yicha <b>necha yillik tarixni</b> ko‘rmoqchisiz?",
        reply_markup=years_kb(code),
    )


@dp.callback_query(F.data.startswith("yrs:"))
async def send_history(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    try:
        _, code, yrs = callback.data.split(":")
    except ValueError:
        return
    if code not in VALID_CODES or yrs not in {"1", "2", "3", "5", "all"}:
        return
    years_back = None if yrs == "all" else int(yrs)
    rows = await get_events(code, years_back=years_back)
    period_lbl = "barcha tarix" if years_back is None else f"{years_back} yillik tarix"

    if not rows:
        await send_safe_html(
            callback.message,
            f"<b>{html.escape(code)}</b> ({period_lbl}) bo‘yicha hali yozuv yo‘q.",
        )
        return

    s = compute_stats(rows)
    otkat_pct = (s["avg_otkat"] / s["avg_move"] * 100.0) if s["avg_move"] > 0 else 0.0
    header = (
        f"📜 <b>XAU/USD — {html.escape(code)} ({period_lbl})</b>\n"
        f"• Holatlar: <b>{s['n']} ta</b>\n"
        f"• O‘rtacha yurish: <b>{s['avg_move']:.2f} pt</b> | Eng kuchli: <b>{s['max_move']:.2f} pt</b>\n"
        f"• O‘rtacha otkat: <b>{s['avg_otkat']:.2f} pt ({otkat_pct:.1f}%)</b>\n"
        f"• Yo‘nalish: <b>{s['up']} ▲ / {s['dn']} ▼</b>\n\n"
    )
    items = [
        f"{i}. <b>{html.escape(str(r['event_date']))}</b> | Narx: <code>{r['price']:.2f}</code> | "
        f"Yurish {html.escape(str(r['direction']))}: <b>{r['move_pts']:.2f} pt</b> | "
        f"Otkat: <b>{r['otkat_pts']:.2f} pt</b>"
        for i, r in enumerate(rows[:15], start=1)
    ]
    await send_safe_html(callback.message, header + "\n".join(items))


@dp.message(F.text == FORECAST_LABEL)
async def forecast_menu(message: Message):
    codes = [c for c, _ in NEWS_TYPES]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=c, callback_data=f"fc:{c}") for c in codes[:3]],
            [InlineKeyboardButton(text=c, callback_data=f"fc:{c}") for c in codes[3:]],
        ]
    )
    await send_safe_html(message, "Qaysi yangilik bo‘yicha signal ko‘rsatay?", reply_markup=kb)


@dp.callback_query(F.data.startswith("fc:"))
async def forecast_result(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    code = callback.data.split(":", 1)[1]
    if code not in VALID_CODES:
        return
    wait = await callback.message.answer(f"⏳ {html.escape(code)} signali tayyorlanmoqda...")
    sig = await get_signal(code)
    try:
        await wait.edit_text(sig["text"], parse_mode="HTML")
    except Exception:
        try:
            await wait.delete()
        except Exception:
            pass
        await send_safe_html(callback.message, sig["text"])


@dp.message()
async def qa_handler(message: Message):
    if not message.text:
        return
    if message.text.startswith("/"):
        await send_safe_html(message, "Noma’lum buyruq. Menyudan foydalaning yoki /start bosing.")
        return
    wait_s = cooldown_left(message.from_user.id)
    if wait_s:
        await send_safe_html(message, f"⏳ Iltimos, {wait_s} soniyadan keyin qayta so‘rang.")
        return
    wait = await message.answer("⏳ Javob tayyorlanmoqda...")
    rows = await get_events(None, years_back=3, limit=15)
    ans = await ask_question(message.text.strip()[:1000], rows)
    try:
        await wait.edit_text(ans[:4000], parse_mode="HTML")
    except Exception:
        try:
            await wait.delete()
        except Exception:
            pass
        await send_safe_html(message, ans)


# --------------------------------------------------------------------------
# TradingView webhook
# --------------------------------------------------------------------------
BUY_WORDS = {"buy", "long", "up", "bull", "bullish", "▲", "+", "1", "green"}
SELL_WORDS = {"sell", "short", "down", "bear", "bearish", "▼", "-", "-1", "red"}


def normalize_direction(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip().lower()
    if s in BUY_WORDS:
        return "▲"
    if s in SELL_WORDS:
        return "▼"
    return None


def resolve_direction(payload: dict, raw_move: float) -> str | None:
    """Yo'nalishni aniq aniqlaymiz. Aniqlab bo'lmasa None (jimgina ▲ qo'ymaymiz)."""
    d = normalize_direction(
        payload.get("direction") or payload.get("side") or payload.get("action")
    )
    if d:
        return d
    if raw_move:  # ishorali move_pts: musbat = ▲, manfiy = ▼
        return "▲" if raw_move > 0 else "▼"
    o, c = payload.get("open"), payload.get("close")
    if o is not None and c is not None:
        diff = float(c) - float(o)
        if diff:
            return "▲" if diff > 0 else "▼"
    return None


def _spawn(coro):
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


async def health_check(request: web.Request):
    return web.json_response({"ok": True, "status": "running"})


async def tv_webhook(request: web.Request):
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(payload, dict):
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)

    secret = str(payload.get("secret", ""))
    if not hmac.compare_digest(secret.encode(), WEBHOOK_SECRET.encode()):
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)

    try:
        news_code = str(payload.get("news_code", "CPI")).upper().strip()
        if news_code not in VALID_CODES:
            return web.json_response({"ok": False, "error": "unknown news_code"}, status=400)

        event_date = str(payload.get("event_date") or utc_now().strftime("%Y-%m-%d"))
        parsed = datetime.strptime(event_date, "%Y-%m-%d")

        price = float(payload.get("price") or payload.get("close") or 0.0)
        raw_move = float(payload.get("move_pts") or 0.0)
        otkat_pts = abs(float(payload.get("otkat_pts") or 0.0))
        direction = resolve_direction(payload, raw_move)
        move_pts = abs(raw_move)
        if not move_pts and payload.get("open") is not None and payload.get("close") is not None:
            move_pts = abs(float(payload["close"]) - float(payload["open"]))
    except (ValueError, TypeError):
        return web.json_response({"ok": False, "error": "invalid field value"}, status=400)

    if direction is None:
        return web.json_response(
            {
                "ok": False,
                "error": "direction aniqlanmadi: 'direction' (buy/sell/▲/▼), ishorali 'move_pts' "
                "yoki 'open'+'close' yuboring",
            },
            status=400,
        )

    await add_event(
        news_code=news_code,
        event_date=event_date,
        year=parsed.year,
        price=price,
        direction=direction,
        move_pts=move_pts,
        otkat_pts=otkat_pts,
        extra_info=str(payload.get("extra_info") or "")[:200],
    )
    if payload.get("broadcast"):
        _spawn(broadcast_signal(news_code))
    return web.json_response({"ok": True, "direction": direction})


async def start_web() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/health", health_check)
    app.router.add_post("/webhook/tv", tv_webhook)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    return runner


async def main():
    await init_db()
    runner = await start_web()
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
