import asyncio
import base64
import hashlib
import hmac
import html
import io
import json
import logging
import os
import secrets
import re
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import aiosqlite
import aiohttp
from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    BotCommand,
    BotCommandScopeChat,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from dotenv import load_dotenv
from google import genai
from google.genai import types
import mt5_cloud
import mt5_scalp
import robot_chat
import mt5_stats
import channels
import kanal
import tahlil
import news_demo
import shadow
import zona
from support_handlers import is_support_waiting, register_support_handlers

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("xauusd-bot")
logging.getLogger("aiogram.event").setLevel(logging.WARNING)

# --------------------------------------------------------------------------
# Sozlamalar
# --------------------------------------------------------------------------
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
if not BOT_TOKEN or not WEBHOOK_SECRET:
    raise SystemExit("BOT_TOKEN va WEBHOOK_SECRET environment variable sifatida berilishi shart.")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
PORT = int(os.getenv("PORT", "8080"))
DB_NAME = os.getenv("DB_PATH", "cpi_xauusd.db")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}

BOT_TZ_NAME = os.getenv("BOT_TZ", "Asia/Tashkent").strip()
try:
    LOCAL_TZ = ZoneInfo(BOT_TZ_NAME)
except Exception:
    LOCAL_TZ, BOT_TZ_NAME = timezone.utc, "UTC"

PIP_SIZE = float(os.getenv("PIP_SIZE", "0.1"))
if PIP_SIZE <= 0:
    PIP_SIZE = 0.1


MAX_SIGNALS_PER_DAY = int(os.getenv("MAX_SIGNALS_PER_DAY", "10"))
SIGNAL_COOLDOWN_MIN = int(os.getenv("SIGNAL_COOLDOWN_MIN", "10"))
SIGNAL_MAX_MIN = int(os.getenv("SIGNAL_MAX_MIN", "180"))
DEFAULT_MODE = "live" if os.getenv("SIGNAL_MODE", "live").strip().lower() == "live" else "paper"
TRADE_START_UTC = int(os.getenv("TRADE_START_UTC", "7")) % 24
TRADE_END_UTC = int(os.getenv("TRADE_END_UTC", "20")) % 24
NEWS_LEAD_MIN = int(os.getenv("NEWS_LEAD_MIN", "5"))
NEWS_BLACKOUT_MIN = int(os.getenv("NEWS_BLACKOUT_MIN", "30"))
NEWS_REMIND_MIN = int(os.getenv("NEWS_REMIND_MIN", "30"))
MAX_SL_PER_DAY = int(os.getenv("MAX_SL_PER_DAY", "3"))
MILESTONE_50_PIPS = float(os.getenv("MILESTONE_50_PIPS", "50"))
BE_ARM_PIPS = float(os.getenv("BE_ARM_PIPS", "40"))
BE_PULLBACK_PIPS = float(os.getenv("BE_PULLBACK_PIPS", "15"))
PRE_ALERT_PIPS = float(os.getenv("PRE_ALERT_PIPS", "8"))
SL_STEPS = (10, 15, 20)
TP_PIPS = (100, 150, 200)
ZONE_MAX_MIN = 3 * 24 * 60  # zona signali shuncha vaqt ochiq turadi
BAR_DAYS = 7  # zona usuli uchun saqlanadigan M1 tarixi
ZONE_PIPS = 3
TWELVEDATA_API_KEY = os.getenv("TWELVEDATA_API_KEY", "").strip()
PRICE_SYMBOL = os.getenv("PRICE_SYMBOL", "XAU/USD").strip()
PAY_DETAILS_ENV = os.getenv("PAY_DETAILS", "").strip()
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "muhammad_0413").strip().lstrip("@")
SUPPORT_LABEL = "💬 Admin bilan bog‘lanish"

_pub = os.getenv("PUBLIC_URL", "").strip().rstrip("/")
if not _pub and os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip():
    _pub = "https://" + os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
PUBLIC_URL = _pub
WEBAPP_URL = f"{PUBLIC_URL}/app" if PUBLIC_URL.startswith("https://") else ""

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
GOLD_LABEL = "🥇 Gold Signal"
NEWS_LABEL = "🗓 Haftalik newslar"
OLD_NEWS_LABELS = ("📰 News natijalar", "📰 Yangiliklar", "Haftalik newslar")
SUB_LABEL = "💎 Obuna"
REF_LABEL = "👥 Referal"
PLANS = {
    1: ("Start", 30, "$14", 5),
    2: ("Pro", 90, "$34", 7),
    3: ("VIP", 180, "$79", 10),
}
PLAN_ICON = {1: "🔹", 2: "🔸", 3: "👑"}
PAID_KINDS = {"gold", "result", "be", "prealert", "news"}
HELP_LABEL = "ℹ️ Yordam"
REPORT_LABEL = "📅 Kunlik hisobot"

MIN_SAMPLES = 5
BIAS_EDGE = 0.2
FAKE_RATIO = 0.6

bot = Bot(token=BOT_TOKEN)


@bot.session.middleware
async def retry_connect_errors(make_request, bot_, method):
    """api.telegram.org ulanishni uzib qo‘ysa qayta urinadi.

    Faqat ulanish o‘rnatilmagan holat (so‘rov ketmagan), shuning uchun xabar ikki marta bormaydi.
    """
    for attempt in range(3):
        try:
            return await make_request(bot_, method)
        except TelegramNetworkError as exc:
            if "ClientConnectorError" not in str(exc) or attempt == 2:
                raise
            await asyncio.sleep(attempt + 1)
dp = Dispatcher()
_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
_signal_locks = {code: asyncio.Lock() for code in VALID_CODES}
_last_ai: dict[int, float] = {}
_bg_tasks: set[asyncio.Task] = set()
_bot_username: str | None = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _spawn(coro):
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return task


async def get_bot_username() -> str:
    global _bot_username
    if _bot_username:
        return _bot_username
    info = await bot.get_me()
    _bot_username = info.username or "cpi_news_uz_bot"
    return _bot_username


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


async def send_safe_html(target: Message = None, text: str = "", reply_markup=None, message: Message = None):
    if target is None:
        target = message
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
        cur = await db.execute("PRAGMA table_info(users)")
        cols = {r[1] for r in await cur.fetchall()}
        if "blocked" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0")
        if "last_seen" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN last_seen TEXT")
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS activity (
                day TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                hits INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, user_id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS broadcast_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                created_at TEXT NOT NULL,
                sent INTEGER NOT NULL,
                failed INTEGER NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS gold_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                side TEXT NOT NULL,
                entry REAL NOT NULL,
                sl REAL NOT NULL,
                tp1 REAL NOT NULL,
                tp2 REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                result_pips REAL,
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                closed_at TEXT
            )
            """
        )
        cur = await db.execute("PRAGMA table_info(gold_signals)")
        gcols = {r[1] for r in await cur.fetchall()}
        for name, ddl in (
            ("tp3", "REAL"),
            ("zone_lo", "REAL"),
            ("zone_hi", "REAL"),
            ("mfe", "REAL"),
            ("strategy", "TEXT NOT NULL DEFAULT 'MANUAL'"),
            ("reason", "TEXT NOT NULL DEFAULT ''"),
            ("live", "INTEGER NOT NULL DEFAULT 0"),
            ("be_sent", "INTEGER NOT NULL DEFAULT 0"),
            ("p50_sent", "INTEGER NOT NULL DEFAULT 0"),
            ("paper", "INTEGER NOT NULL DEFAULT 0"),
            ("seq", "INTEGER NOT NULL DEFAULT 0"),
            ("dolivka", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in gcols:
                await db.execute(f"ALTER TABLE gold_signals ADD COLUMN {name} {ddl}")
        await db.execute(
            "CREATE TABLE IF NOT EXISTS bars (ts TEXT PRIMARY KEY, o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL)"
        )
        await db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        await db.execute(
            "CREATE TABLE IF NOT EXISTS analysis_trades (t INTEGER PRIMARY KEY, side TEXT NOT NULL, entry REAL NOT NULL, "
            "sl REAL NOT NULL, tp REAL NOT NULL, result TEXT, pips REAL)"
        )
        await db.execute(
            "CREATE TABLE IF NOT EXISTS kanal_trades (t INTEGER PRIMARY KEY, side TEXT NOT NULL, entry REAL NOT NULL, "
            "sl REAL NOT NULL, tp REAL NOT NULL, filled INTEGER, result TEXT, pips REAL)"
        )
        await db.execute("CREATE TABLE IF NOT EXISTS robot_downloads (user_id INTEGER, platform TEXT, at TEXT)")
        await db.execute(
            "CREATE TABLE IF NOT EXISTS mt5_accounts (user_id INTEGER PRIMARY KEY, broker TEXT NOT NULL, account TEXT NOT NULL, "
            "robot_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS news_schedule (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                when_utc TEXT NOT NULL,
                sent INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        cur = await db.execute("PRAGMA table_info(news_schedule)")
        ncols = {r[1] for r in await cur.fetchall()}
        for name in ("auto", "recorded"):
            if name not in ncols:
                await db.execute(f"ALTER TABLE news_schedule ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS subscriptions (
                user_id INTEGER PRIMARY KEY,
                plan INTEGER NOT NULL,
                expires_at TEXT NOT NULL,
                remind INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                plan INTEGER NOT NULL,
                status TEXT NOT NULL,
                file_id TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS referrals (
                referred_id INTEGER PRIMARY KEY,
                referrer_id INTEGER NOT NULL,
                verified INTEGER NOT NULL DEFAULT 0,
                reward_claimed INTEGER NOT NULL DEFAULT 0,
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
    keep_old: bool = False,
):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            f"""
            INSERT OR {"IGNORE" if keep_old else "REPLACE"} INTO cpi_events (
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
            ON CONFLICT(user_id) DO UPDATE SET subscribed = excluded.subscribed,
                blocked = CASE WHEN excluded.subscribed = 1 THEN 0 ELSE users.blocked END
            """,
            (user_id, subscribed, utc_now().strftime("%Y-%m-%d %H:%M")),
        )
        await db.commit()


async def get_subscribers() -> list[int]:
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("SELECT user_id FROM users WHERE subscribed = 1")
        return [int(r[0]) for r in await cur.fetchall()]


# --------------------------------------------------------------------------
# Signal mantiqi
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


async def _run_gemini(prompt: str | list, temperature: float = 0.0) -> str | None:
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


def chart_kb(sig: dict):
    """Signalni terminal grafigida ochadigan tugma (faqat shaxsiy chatda ishlaydi)."""
    if not WEBAPP_URL or not sig.get("id"):
        return None
    button = InlineKeyboardButton(text="📈 Terminalda ko‘rish", web_app=WebAppInfo(url=f"{WEBAPP_URL}?signal={sig['id']}"))
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


async def broadcast(text: str, kind: str = "other", seq: int = 0, markup=None) -> tuple[int, int]:
    sent = failed = admin_ok = 0
    for uid in await get_recipients(kind, seq):
        ok = False
        extra = {"reply_markup": markup} if markup and uid > 0 else {}
        try:
            await bot.send_message(uid, text, parse_mode="HTML", **extra)
            ok = True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.send_message(uid, text, parse_mode="HTML", **extra)
                ok = True
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            await mark_blocked(uid)
            failed += 1
        except Exception:
            log.exception("Yuborishda xato: %s", uid)
            failed += 1
        if ok:
            sent += 1
            if uid in ADMIN_IDS:
                admin_ok += 1
        await asyncio.sleep(0.05)
    try:
        await log_broadcast(kind, sent - admin_ok, failed)
    except Exception:
        log.exception("Broadcast logi yozilmadi")
    return sent, failed


async def broadcast_signal(code: str) -> tuple[int, int]:
    sig = await get_signal(code)
    return await broadcast(sig["text"], "news")


# --------------------------------------------------------------------------
# Gold signallar va kunlik hisobot
# --------------------------------------------------------------------------
GOLD_STATUS_LABEL = {
    "OPEN": "⏳ Ochiq",
    "TP1": "✅ TP1",
    "TP2": "✅✅ TP2",
    "TP3": "✅✅✅ TP3",
    "BE": "➖ Bez ubitka",
    "SL": "❌ SL",
    "EXP": "⌛ Vaqt tugadi",
    "CANCEL": "🚫 Bekor qilingan",
}
GOLD_RESULT_KEYS = {"TP1", "TP2", "TP3", "BE", "SL", "CANCEL"}
WIN_STATUSES = ("TP1", "TP2", "TP3")
STRATEGY_LABEL = {
    "ZONE": "Zonaga qaytish (M15 + M1 tasdiq)",
    "SWEEP": "Likvidlik tuzog‘i (bank manipulyatsiyasi)",
    "IMPULSE": "Impuls (kuchli harakat)",
    "NEWS": "News signal",
    "MANUAL": "",
}
TS_FMT = "%Y-%m-%d %H:%M:%S"


def local_now() -> datetime:
    return utc_now().astimezone(LOCAL_TZ)


def pips_between(a: float, b: float) -> float:
    return abs(a - b) / PIP_SIZE


def fmt_local_dt(ts: str, with_date: bool = True) -> str:
    dt = datetime.strptime(ts, TS_FMT).replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ)
    return dt.strftime("%d.%m.%Y %H:%M" if with_date else "%H:%M")


def normalize_side(value) -> str | None:
    return {"▲": "BUY", "▼": "SELL"}.get(normalize_direction(value))


def validate_levels(side: str, entry: float, sl: float, tp1: float, tp2: float) -> str | None:
    if min(entry, sl, tp1, tp2) <= 0:
        return "Narxlar musbat bo‘lishi kerak."
    if side == "BUY" and not (sl < entry < tp1 < tp2):
        return "BUY uchun tartib: SL < Entry < TP1 < TP2 bo‘lishi kerak."
    if side == "SELL" and not (sl > entry > tp1 > tp2):
        return "SELL uchun tartib: SL > Entry > TP1 > TP2 bo‘lishi kerak."
    return None


async def get_gold_signal(sig_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM gold_signals WHERE id = ?", (sig_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def latest_gold_signal() -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM gold_signals WHERE status != 'CANCEL' AND paper = 0 ORDER BY id DESC LIMIT 1"
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def open_gold_signals(limit: int = 10) -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM gold_signals WHERE status IN ('OPEN', 'TP1') ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def create_gold_signal(
    side: str,
    entry: float,
    sl: float,
    tp1: float,
    tp2: float,
    note: str = "",
    *,
    tp3: float | None = None,
    zone_lo: float | None = None,
    zone_hi: float | None = None,
    strategy: str = "MANUAL",
    reason: str = "",
    live: int = 0,
    paper: int = 0,
    seq: int = 0,
) -> tuple[dict, bool]:
    now = utc_now()
    ts = now.strftime(TS_FMT)
    since = (now - timedelta(seconds=120)).strftime(TS_FMT)
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            """
            SELECT * FROM gold_signals
            WHERE side = ? AND entry = ? AND sl = ? AND tp1 = ? AND tp2 = ? AND created_at >= ?
            ORDER BY id DESC LIMIT 1
            """,
            (side, entry, sl, tp1, tp2, since),
        )
        dup = await cur.fetchone()
        if dup:
            return dict(dup), False
        cur = await db.execute(
            """
            INSERT INTO gold_signals
                (side, entry, sl, tp1, tp2, tp3, zone_lo, zone_hi, strategy, reason, live, paper, seq, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (side, entry, sl, tp1, tp2, tp3, zone_lo, zone_hi, strategy, reason, live, paper, seq, note, ts),
        )
        await db.commit()
        cur = await db.execute("SELECT * FROM gold_signals WHERE id = ?", (cur.lastrowid,))
        return dict(await cur.fetchone()), True


async def set_gold_result(
    sig_id: int, status: str, keep_live: bool = False, pips: float | None = None
) -> tuple[dict | None, bool]:
    sig = await get_gold_signal(sig_id)
    if not sig:
        return None, False
    if sig["status"] == status:
        return sig, False
    if pips is None:
        if status == "TP1":
            pips = pips_between(sig["tp1"], sig["entry"])
        elif status == "TP2":
            pips = pips_between(sig["tp2"], sig["entry"])
        elif status == "TP3":
            if not sig.get("tp3"):
                return sig, False
            pips = pips_between(sig["tp3"], sig["entry"])
        elif status == "BE":
            pips = 0.0
        elif status == "SL":
            pips = -pips_between(sig["sl"], sig["entry"])
    live = int(sig.get("live") or 0) if keep_live else 0
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE gold_signals SET status = ?, result_pips = ?, closed_at = ?, live = ? WHERE id = ?",
            (status, pips, utc_now().strftime(TS_FMT), live, sig_id),
        )
        await db.commit()
    return await get_gold_signal(sig_id), True


def day_bounds_utc(day: date) -> tuple[str, str]:
    nxt = day + timedelta(days=1)
    start = datetime(day.year, day.month, day.day, tzinfo=LOCAL_TZ)
    end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=LOCAL_TZ)
    return (
        start.astimezone(timezone.utc).strftime(TS_FMT),
        end.astimezone(timezone.utc).strftime(TS_FMT),
    )


async def gold_signals_for_day(day: date, paper: int | None = 0) -> list[dict]:
    a, b = day_bounds_utc(day)
    sql = "SELECT * FROM gold_signals WHERE created_at >= ? AND created_at < ?"
    args: list = [a, b]
    if paper is not None:
        sql += " AND paper = ?"
        args.append(paper)
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(sql + " ORDER BY id ASC", args)
        return [dict(r) for r in await cur.fetchall()]


def _time_line() -> str:
    return f"🕒 <b>{local_now().strftime('%H:%M')}</b> ({html.escape(BOT_TZ_NAME)})"


async def day_seq_for_signal(sig: dict) -> int:
    created_at = sig.get("created_at")
    if not created_at:
        return int(sig.get("id") or 1)
    day_key = fmt_local_dt(created_at).split(" ")[0]
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT id, created_at FROM gold_signals ORDER BY id ASC") as cur:
            rows = await cur.fetchall()
    seq = 0
    for r in rows:
        r_day = fmt_local_dt(r["created_at"]).split(" ")[0] if r["created_at"] else ""
        if r_day == day_key:
            seq += 1
            if r["id"] == sig["id"]:
                return seq
    return max(seq, 1)


async def render_gold_signal(sig: dict) -> str:
    seq = await day_seq_for_signal(sig)
    e = sig["entry"]
    side = "🟢 BUY" if sig["side"] == "BUY" else "🔴 SELL"
    date_s, time_s = fmt_local_dt(sig["created_at"]).split(" ")
    lines = [
        f"🕒 <b>{time_s}</b> · {date_s}",
        f"🥇 <b>Signal #{seq}</b> (ID #{sig['id']})",
        f"📍 <b>{side}</b> <code>{e:.2f}</code>",
    ]
    strat = STRATEGY_LABEL.get(sig.get("strategy") or "MANUAL", "")
    if strat:
        lines.append(f"🧠 {strat}")
    if sig.get("zone_lo") is not None and sig.get("zone_hi") is not None:
        lines.append(f"🎯 Kirish zonasi: <code>{sig['zone_lo']:.2f} – {sig['zone_hi']:.2f}</code>")
    lines.append(f"🛑 SL: <code>{sig['sl']:.2f}</code> (-{pips_between(sig['sl'], e):.0f} pip)")
    for n, k in ((1, "tp1"), (2, "tp2"), (3, "tp3")):
        if sig.get(k):
            lines.append(f"🎯 TP{n}: <code>{sig[k]:.2f}</code> (+{pips_between(sig[k], e):.0f} pip)")
    if sig.get("reason"):
        lines.append(f"💡 {html.escape(sig['reason'])}")
    if sig.get("note"):
        lines.append(f"📝 {html.escape(sig['note'])}")
    if sig.get("status") and sig["status"] != "OPEN":
        pips = f" ({sig['result_pips']:+.0f} pip)" if sig.get("result_pips") is not None else ""
        when = f", {fmt_local_dt(sig['closed_at'])}" if sig.get("closed_at") else ""
        status_label = GOLD_STATUS_LABEL.get(sig["status"], sig["status"])
        lines += ["", f"Natija: <b>{status_label}</b>{pips}{when}"]
    lines += ["", "⚠️ Bu moliyaviy maslahat emas. Risk o‘zingizda: SL ni doim qo‘ying."]
    return "\n".join(lines)


def render_result_update(sig: dict) -> str:
    pips = f" ({sig['result_pips']:+.0f} pip)" if sig.get("result_pips") is not None else ""
    hint = ""
    if sig.get("live") and sig["status"] in ("TP1", "TP2"):
        hint = "\n🛡 SL ni kirish narxiga (bez ubitka) o‘tkazing."
    cheer = f"✅ <b>{sig['status']} olindi! Tabriklaymiz!</b> 🎉\n" if sig["status"] in WIN_STATUSES else ""
    status_label = GOLD_STATUS_LABEL.get(sig["status"], sig["status"])
    return (
        f"{_time_line()}\n"
        f"{cheer}"
        f"📣 <b>Signal #{sig['id']} natijasi:</b> {status_label}{pips}{hint}\n"
        f"{sig['side']} {sig['entry']:.2f} | berilgan: {fmt_local_dt(sig['created_at'])}"
    )


def render_be_advice(sig: dict, price: float) -> str:
    return (
        f"{_time_line()}\n"
        f"🛡 <b>Signal #{sig['id']}: bez ubitka qiling!</b>\n"
        f"Narx foydadan qaytyapti (hozir <code>{price:.2f}</code>). "
        f"SL ni kirish narxiga <code>{sig['entry']:.2f}</code> o‘tkazing yoki pozitsiyani yoping."
    )


def render_prealert(pre: dict) -> str:
    return f"⏳ <b>{pre['side']} signal kutilyapti.</b>"


def render_dolivka(sig: dict, price: float) -> str:
    z = ZONE_PIPS * PIP_SIZE
    zl, zh = (price - z, price) if sig["side"] == "BUY" else (price, price + z)
    tps = " / ".join(f"<code>{sig[k]:.2f}</code>" for k in ("tp1", "tp2", "tp3") if sig.get(k))
    return (
        f"{_time_line()}\n"
        f"➕ <b>2-signal: {sig['side']} dolivka</b> (Signal #{sig['id']} ga)\n"
        f"🎯 Shu zonadan: <code>{zl:.2f} – {zh:.2f}</code>\n"
        f"🛑 SL: <code>{sig['sl']:.2f}</code>\n"
        f"🎯 TP: {tps}\n\n"
        "⚠️ Bu moliyaviy maslahat emas. Risk o‘zingizda."
    )


async def day_high_low(day: date) -> tuple[float, float] | None:
    a, b = day_bounds_utc(day)
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("SELECT MAX(h), MIN(l) FROM bars WHERE ts >= ? AND ts < ?", (a, b))
        row = await cur.fetchone()
    return (float(row[0]), float(row[1])) if row and row[0] is not None else None


async def gold_report_text(day: date, scope: str = "public") -> str:
    paper = 1 if scope == "paper" else 0
    rows = await gold_signals_for_day(day, paper=paper)
    tag = "🧪 Sinov rejimi hisoboti" if paper else "Kunlik hisobot"
    title = f"📅 <b>{tag} — {day:%d.%m.%Y}</b> ({html.escape(BOT_TZ_NAME)})"
    active = [r for r in rows if r["status"] != "CANCEL"]
    if not active:
        return f"{title}\n\nBu kun gold signal berilmagan."

    def cnt(s: str) -> int:
        return sum(1 for r in active if r["status"] == s)

    tp1, tp2, tp3 = cnt("TP1"), cnt("TP2"), cnt("TP3")
    be, sl, exp, op = cnt("BE"), cnt("SL"), cnt("EXP"), cnt("OPEN")
    closed = len(active) - op
    wins = tp1 + tp2 + tp3
    results = [r["result_pips"] for r in active if r["status"] != "OPEN" and r.get("result_pips") is not None]
    gross_win = sum(p for p in results if p > 0)
    gross_loss = -sum(p for p in results if p < 0)

    lines = [
        title,
        "",
        f"Jami signal: <b>{len(active)}</b>",
        f"✅ TP: <b>{wins}</b> (TP1: {tp1}, TP2: {tp2}, TP3: {tp3})",
        f"➖ Bez ubitka: <b>{be}</b>",
        f"❌ SL: <b>{sl}</b>",
    ]
    if exp:
        lines.append(f"⌛ Vaqt tugab yopilgan: <b>{exp}</b>")
    if op:
        lines.append(f"⏳ Ochiq: <b>{op}</b>")
    if closed:
        lines.append(f"📊 Yutuq ulushi: <b>{wins / closed * 100:.0f}%</b> ({closed} ta yopilgan signaldan)")
    lines.append(
        f"💰 Sof natija: <b>{gross_win - gross_loss:+.0f} pip</b> "
        f"(foyda +{gross_win:.0f}, zarar -{gross_loss:.0f})"
    )

    strat: dict[str, list[int]] = {}
    for r in active:
        k = r.get("strategy") or "MANUAL"
        if k == "MANUAL":
            continue
        d = strat.setdefault(k, [0, 0, 0, 0])
        d[0] += 1
        if r["status"] in WIN_STATUSES:
            d[1] += 1
        elif r["status"] == "SL":
            d[2] += 1
        elif r["status"] != "OPEN":
            d[3] += 1
    if strat:
        lines += ["", "🧠 <b>Strategiyalar bo‘yicha</b>"]
        for k, (t, w, s_, o) in strat.items():
            lines.append(f"• {STRATEGY_LABEL.get(k, k)}: {t} ta (TP {w} · SL {s_} · boshqa {o})")

    hl = await day_high_low(day)
    if hl:
        sweeps = strat.get("SWEEP", [0])[0]
        lines += [
            "",
            "🏦 <b>Bank manipulyatsiyasi kuzatuvi</b>",
            f"• Likvidlik tuzog‘i signallari: {sweeps} ta",
            f"• Bugungi High: <code>{hl[0]:.2f}</code> | Low: <code>{hl[1]:.2f}</code>",
            "• Ertaga narx shu zonalarga qaytsa, e’tibor bering: stop-buyruqlar shu yerda yig‘iladi.",
        ]

    lines += ["", "<b>Signallar:</b>"]
    for r in active[:40]:
        pips = f" {r['result_pips']:+.0f} pip" if r.get("result_pips") is not None else ""
        tagx = f" [{r['strategy']}]" if (r.get("strategy") or "MANUAL") != "MANUAL" else ""
        st_lbl = GOLD_STATUS_LABEL.get(r["status"], r["status"])
        lines.append(
            f"#{r['id']} {fmt_local_dt(r['created_at'], with_date=False)} {r['side']} "
            f"{r['entry']:.2f}{tagx} → {st_lbl}{pips}"
        )
    if len(active) > 40:
        lines.append(f"… va yana {len(active) - 40} ta")
    lines += ["", "ℹ️ Natijalar signal darajalariga narx yetganiga qarab hisoblanadi."]
    return "\n".join(lines)


def result_kb(sig_id: int, has_tp3: bool = False) -> InlineKeyboardMarkup:
    def b(text: str, st: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=f"gres:{sig_id}:{st}")

    rows = [[b("✅ TP1", "TP1"), b("✅✅ TP2", "TP2")]]
    if has_tp3:
        rows.append([b("✅✅✅ TP3", "TP3")])
    rows += [[b("➖ Bez ubitka", "BE"), b("❌ SL", "SL")], [b("🚫 Bekor", "CANCEL")]]
    return InlineKeyboardMarkup(inline_keyboard=rows)


# --------------------------------------------------------------------------
# Bot statistikasi
# --------------------------------------------------------------------------
def admin_filter(col: str = "user_id") -> tuple[str, list]:
    if not ADMIN_IDS:
        return "", []
    marks = ",".join("?" for _ in ADMIN_IDS)
    return f" AND {col} NOT IN ({marks})", list(ADMIN_IDS)


async def record_activity(user_id: int):
    day = local_now().strftime("%Y-%m-%d")
    now = utc_now().strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id, subscribed, created_at) VALUES (?, 1, ?)",
            (user_id, now),
        )
        await db.execute("UPDATE users SET last_seen = ? WHERE user_id = ?", (now, user_id))
        await db.execute(
            """
            INSERT INTO activity (day, user_id, hits) VALUES (?, ?, 1)
            ON CONFLICT(day, user_id) DO UPDATE SET hits = hits + 1
            """,
            (day, user_id),
        )
        await db.commit()


class ActivityMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user is not None and not getattr(user, "is_bot", False):
            try:
                await record_activity(user.id)
                await channels.remember(DB_NAME, user.id, user.username)
            except Exception:
                log.exception("Faollik yozilmadi")
        return await handler(event, data)


dp.message.outer_middleware(ActivityMiddleware())
dp.callback_query.outer_middleware(ActivityMiddleware())


async def mark_blocked(user_id: int):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE users SET subscribed = 0, blocked = 1 WHERE user_id = ?", (user_id,))
        await db.commit()


async def log_broadcast(kind: str, sent: int, failed: int):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "INSERT INTO broadcast_log (kind, created_at, sent, failed) VALUES (?, ?, ?, ?)",
            (kind, utc_now().strftime(TS_FMT), sent, failed),
        )
        await db.commit()


async def usage_stats(d1: date, d2: date) -> dict:
    a, _ = day_bounds_utc(d1)
    _, b = day_bounds_utc(d2)
    adm, adm_args = admin_filter("user_id")
    async with aiosqlite.connect(DB_NAME) as db:

        async def one(sql: str, args: tuple = ()) -> int:
            cur = await db.execute(sql, args)
            row = await cur.fetchone()
            return int(row[0] or 0)

        s = {
            "total": await one(f"SELECT COUNT(*) FROM users WHERE 1=1{adm}", tuple(adm_args)),
            "subs": await one(f"SELECT COUNT(*) FROM users WHERE subscribed = 1{adm}", tuple(adm_args)),
            "blocked": await one(f"SELECT COUNT(*) FROM users WHERE blocked = 1{adm}", tuple(adm_args)),
            "stopped": await one(
                f"SELECT COUNT(*) FROM users WHERE subscribed = 0 AND blocked = 0{adm}", tuple(adm_args)
            ),
            "new": await one(
                f"SELECT COUNT(*) FROM users WHERE created_at >= ? AND created_at < ?{adm}",
                (a[:16], b[:16], *adm_args),
            ),
            "active": await one(
                f"SELECT COUNT(DISTINCT user_id) FROM activity WHERE day >= ? AND day <= ?{adm}",
                (d1.isoformat(), d2.isoformat(), *adm_args),
            ),
            "hits": await one(
                f"SELECT SUM(hits) FROM activity WHERE day >= ? AND day <= ?{adm}",
                (d1.isoformat(), d2.isoformat(), *adm_args),
            ),
            "gold": await one(
                "SELECT COUNT(*) FROM gold_signals WHERE created_at >= ? AND created_at < ? AND status != 'CANCEL' AND paper = 0",
                (a, b),
            ),
        }
        cur = await db.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(sent), 0), COALESCE(SUM(failed), 0)
            FROM broadcast_log WHERE kind = 'gold' AND created_at >= ? AND created_at < ?
            """,
            (a, b),
        )
        s["bc"], s["delivered"], s["failed"] = [int(x) for x in await cur.fetchone()]
        cur = await db.execute(
            f"""
            SELECT day, COUNT(DISTINCT user_id) AS c FROM activity
            WHERE day >= ? AND day <= ?{adm}
            GROUP BY day ORDER BY c DESC, day DESC LIMIT 1
            """,
            (d1.isoformat(), d2.isoformat(), *adm_args),
        )
        best = await cur.fetchone()
        s["best_day"] = (best[0], int(best[1])) if best else None
    return s


async def stats_text(d1: date, d2: date, title: str) -> str:
    s = await usage_stats(d1, d2)
    lines = [
        f"📊 <b>{html.escape(title)}</b> ({html.escape(BOT_TZ_NAME)})",
        "",
        "👥 <b>Foydalanuvchilar</b>",
        f"• Jami: <b>{s['total']}</b>",
        f"• Yangi (shu davrda /start bosgan): <b>{s['new']}</b>",
        f"• Faol (xabar yoki tugma ishlatgan): <b>{s['active']}</b>",
        f"• Jami harakatlar: <b>{s['hits']}</b>",
    ]
    if d1 != d2 and s["best_day"]:
        day, n = s["best_day"]
        lines.append(f"• Eng faol kun: {day[8:10]}.{day[5:7]} ({n} odam)")
    lines += [
        "",
        "🔔 <b>Signal oluvchilar</b>",
        f"• Hozir obunachilar: <b>{s['subs']}</b>",
        f"• Obunani o‘chirgan (/stop): <b>{s['stopped']}</b>",
        f"• Botni bloklagan: <b>{s['blocked']}</b>",
        "",
        "🥇 <b>Gold signallar</b>",
    ]
    if s["gold"]:
        lines.append(f"• Berilgan: <b>{s['gold']}</b> ta")
        if s["bc"]:
            lines.append(
                f"• Yetkazildi: har biri o‘rtacha ~{s['delivered'] / s['bc']:.0f} odamga "
                f"(jami {s['delivered']} ta xabar, xato: {s['failed']})"
            )
    else:
        lines.append("• Bu davrda signal berilmagan.")
    lines += [
        "",
        "ℹ️ Telegram botni faqat /start bosgan yoki yozgan odamni ko‘rsatadi; "
        "botni ochmasdan ko‘rib ketganlarni hisoblab bo‘lmaydi. Statistikaga adminlar kirmaydi.",
    ]
    return "\n".join(lines)


def month_range(first: date) -> tuple[date, date]:
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first, min(nxt - timedelta(days=1), local_now().date())


async def notify_admins(text: str):
    for admin in ADMIN_IDS:
        try:
            await bot.send_message(admin, text[:4000], parse_mode="HTML")
        except Exception:
            log.exception("Adminga yuborilmadi: %s", admin)


@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    parts = (message.text or "").split()
    try:
        day = datetime.strptime(parts[1], "%Y-%m-%d").date() if len(parts) > 1 else local_now().date()
    except ValueError:
        await send_safe_html(message, "Foydalanish: <code>/stats</code> yoki <code>/stats 2026-12-16</code>")
        return
    await send_safe_html(message, await stats_text(day, day, f"Kunlik statistika — {day:%d.%m.%Y}"))


@dp.message(Command("monthstats"))
async def cmd_monthstats(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    parts = (message.text or "").split()
    try:
        first = (
            datetime.strptime(parts[1], "%Y-%m").date()
            if len(parts) > 1
            else local_now().date().replace(day=1)
        )
    except ValueError:
        await send_safe_html(message, "Foydalanish: <code>/monthstats</code> yoki <code>/monthstats 2026-12</code>")
        return
    if first > local_now().date():
        await send_safe_html(message, "Bu oy hali boshlanmagan.")
        return
    first, last = month_range(first)
    await send_safe_html(message, await stats_text(first, last, f"Oylik statistika — {first:%Y-%m}"))


# --------------------------------------------------------------------------
# Avtomatik signal dvigateli
# --------------------------------------------------------------------------
async def get_setting(key: str, default: str | None = None) -> str | None:
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row[0] if row else default


async def set_setting(key: str, value: str):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await db.commit()


async def signal_mode() -> str:
    v = await get_setting("mode")
    return v if v in ("live", "paper") else DEFAULT_MODE


async def send_event(sig: dict, text: str, kind: str):
    if sig.get("paper"):
        await notify_admins("🧪 <b>SINOV REJIMI</b> (obunachilarga yuborilmadi)\n" + text)
        return 0, 0
    return await broadcast(text, kind, int(sig.get("seq") or 0), chart_kb(sig))


async def dispatch(text: str, kind: str, seq: int = 0):
    if await signal_mode() == "live":
        return await broadcast(text, kind, seq)
    await notify_admins("🧪 <b>SINOV REJIMI</b> (obunachilarga yuborilmadi)\n" + text)
    return 0, 0


BARS: list[dict] = []
_bar_lock = asyncio.Lock()
_last_feed_warn = -1e9


async def load_bars():
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM bars ORDER BY ts DESC LIMIT 300")
        rows = [dict(r) for r in await cur.fetchall()]
    BARS[:] = list(reversed(rows))


async def store_bar(bar: dict):
    if BARS and BARS[-1]["ts"] == bar["ts"]:
        BARS[-1] = bar
    else:
        BARS.append(bar)
    del BARS[:-300]
    cutoff = (utc_now() - timedelta(days=BAR_DAYS)).strftime(TS_FMT)
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "INSERT OR REPLACE INTO bars (ts, o, h, l, c) VALUES (?, ?, ?, ?, ?)",
            (bar["ts"], bar["o"], bar["h"], bar["l"], bar["c"]),
        )
        await db.execute("DELETE FROM bars WHERE ts < ?", (cutoff,))
        await db.commit()


def _parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, TS_FMT).replace(tzinfo=timezone.utc)


def bars_ok(bars: list[dict]) -> bool:
    if len(bars) < 40:
        return False
    return (_parse_ts(bars[-1]["ts"]) - _parse_ts(bars[-40]["ts"])).total_seconds() <= 75 * 60


_poll_day = ""
_poll_count = 0
_poll_pause_until = 0.0
_last_delay_warn = -1e9


def good_friday(year: int):
    a, b, c = year % 19, year // 100, year % 100
    d = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    e = (32 + 2 * (b % 4) + 2 * (c // 4) - d - c % 4) % 7
    f = d + e - 7 * ((a + 11 * d + 22 * e) // 451) + 114
    return datetime(year, f // 31, f % 31 + 1).date() - timedelta(days=2)


def market_open(t: datetime) -> bool:
    """Oltin bozori (Nyu-York vaqti): yakshanba 18:00 dan juma 17:00 gacha, har kuni 17-18 tanaffus."""
    ny = t.astimezone(ZoneInfo("America/New_York"))
    wd, hm, md = ny.weekday(), ny.hour * 60 + ny.minute, (ny.month, ny.day)
    if wd == 5 or (wd == 4 and hm >= 17 * 60) or (wd == 6 and hm < 18 * 60) or 17 * 60 <= hm < 18 * 60:
        return False
    # Erta yopilish: Rojdestvo arafasi
    if md == (12, 24) and hm >= 13 * 60 + 45 and hm < 18 * 60:
        return False
    # 18:00 dan boshlangan sessiya ertangi kunga tegishli: bayram arafasi kechqurun bozor ochilmaydi
    day = (ny + timedelta(hours=6)).date()
    if (day.month, day.day) in ((12, 25), (1, 1)) or day == good_friday(day.year):
        return False
    # Rojdestvo shanbaga to‘g‘ri kelsa, juma kuni dam
    return not (day.month == 12 and day.day == 24 and day.weekday() == 4)


def bar_open(ts: str) -> bool:
    return market_open(_parse_ts(ts) - timedelta(minutes=1))


def feed_frozen(bars: list[dict]) -> bool:
    """Manba qotib qolgan: 30 daqiqada narx deyarli qimirlamagan."""
    last = bars[-30:]
    return len(last) == 30 and max(b["h"] for b in last) - min(b["l"] for b in last) < last[-1]["c"] * 0.0003


async def drop_closed_data():
    """Bozor yopiq paytda yozilgan soxta shamlar va o'sha paytda chiqqan avto-signallarni bekor qiladi."""
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("SELECT ts FROM bars")
        fake = [(ts,) for (ts,) in await cur.fetchall() if not bar_open(ts)]
        await db.executemany("DELETE FROM bars WHERE ts = ?", fake)
        cur = await db.execute(
            "SELECT id, created_at FROM gold_signals WHERE status != 'CANCEL' AND strategy != 'MANUAL'"
        )
        bad = [i for i, created in await cur.fetchall() if not market_open(_parse_ts(created))]
        for i in bad:
            await db.execute(
                "UPDATE gold_signals SET status = 'CANCEL', live = 0, result_pips = NULL, closed_at = ? WHERE id = ?",
                (utc_now().strftime(TS_FMT), i),
            )
        await db.commit()
    await load_bars()
    log.info("Bozor yopiq vaqt: %s ta sham o'chirildi, %s ta signal bekor qilindi", len(fake), len(bad))
    if bad:
        await notify_admins(
            "⚠️ Bozor yopiq paytda chiqqan signal bekor qilindi: " + ", ".join(f"#{i}" for i in bad)
            + ". Obunachilarga xabar yuborilmadi."
        )


def parse_twelve(data: dict, now: datetime) -> list[dict]:
    out = []
    for v in reversed(data.get("values") or []):
        try:
            open_t = datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            o, h, l, c = (float(v[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, ValueError, TypeError):
            continue
        close_t = open_t + timedelta(minutes=1)
        if close_t > now or not market_open(open_t):
            continue
        out.append({"ts": close_t.strftime(TS_FMT), "o": o, "h": h, "l": l, "c": c})
    return out


async def fetch_twelve(size: int) -> dict:
    params = {
        "symbol": PRICE_SYMBOL,
        "interval": "1min",
        "outputsize": size,
        "timezone": "UTC",
        "apikey": TWELVEDATA_API_KEY,
    }
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.get("https://api.twelvedata.com/time_series", params=params) as r:
            return await r.json(content_type=None)


async def fill_history(before: str) -> int:
    """Grafikdagi yetishmagan shamlarni to'ldiradi. Signal dvigateli ularni qayta ishlamaydi."""
    global _poll_count
    _poll_count += 1
    try:
        data = await fetch_twelve(4500)
        cutoff = (utc_now() - timedelta(days=3)).strftime(TS_FMT)
        rows = [
            (b["ts"], b["o"], b["h"], b["l"], b["c"])
            for b in parse_twelve(data, utc_now())
            if cutoff <= b["ts"] < before
        ]
        async with aiosqlite.connect(DB_NAME) as db:
            cur = await db.executemany("INSERT OR IGNORE INTO bars (ts, o, h, l, c) VALUES (?, ?, ?, ?, ?)", rows)
            await db.commit()
        await load_bars()
    except Exception:
        log.exception("Narx tarixini to'ldirishda xato")
        return 0
    log.info("Narx tarixi: %s ta yetishmagan sham qo'shildi", cur.rowcount)
    return cur.rowcount


async def fill_holes(bars: list[dict]):
    """Jonli oqim o‘tkazib yuborgan daqiqalarni qo‘shadi. Yozilgan sham o‘zgartirilmaydi."""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.executemany("INSERT OR IGNORE INTO bars (ts, o, h, l, c) VALUES (?, ?, ?, ?, ?)",
                             [(b["ts"], b["o"], b["h"], b["l"], b["c"]) for b in bars])
        await db.commit()


async def poll_once() -> int:
    global _poll_day, _poll_count, _poll_pause_until, _last_delay_warn
    now = utc_now()
    day = now.strftime("%Y-%m-%d")
    if day != _poll_day:
        _poll_day, _poll_count = day, 0
    if _poll_count >= 790 or time.monotonic() < _poll_pause_until:
        return 0
    _poll_count += 1
    try:
        data = await fetch_twelve(45 if len(BARS) < 40 else 3)
    except Exception:
        log.exception("Twelve Data so'rovi xato")
        return 0
    if data.get("status") == "error" or "values" not in data:
        msg = str(data.get("message", data))
        log.warning("Twelve Data xato: %s", msg)
        if data.get("code") == 429:
            _poll_pause_until = time.monotonic() + (3600 if "day" in msg.lower() else 65)
        return 0
    bars = parse_twelve(data, now)
    last_ts = BARS[-1]["ts"] if BARS else ""
    new = [b for b in bars if b["ts"] > last_ts]
    await fill_holes([b for b in bars if b["ts"] <= last_ts])
    if last_ts and new and (_parse_ts(new[0]["ts"]) - _parse_ts(last_ts)).total_seconds() > 90:
        await fill_history(new[0]["ts"])
    for i, bar in enumerate(new):
        await store_bar(bar)
        await process_bar(bar, engine=(i == len(new) - 1))
    if bars:
        lag = (now - _parse_ts(bars[-1]["ts"])).total_seconds()
        if lag > 300 and time.monotonic() - _last_delay_warn > 3600:
            _last_delay_warn = time.monotonic()
            await notify_admins(
                f"⚠️ Narx manbasi {lag / 60:.0f} daqiqa kechikib kelmoqda. Eskirgan narxda signal berilmaydi."
            )
    return len(new)


async def catch_up(last: str):
    """Bot narx olmagan vaqtdagi shamlarni ochiq signallarga qo'llaydi (yangi signal bermaydi)."""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM bars WHERE ts > ? ORDER BY ts", (last,))
        missed = [dict(r) for r in await cur.fetchall()]
    for bar in missed:
        await process_bar(bar, engine=False)


async def price_poll_loop():
    if not TWELVEDATA_API_KEY:
        _spawn(live_loop())
        return
    log.info("Narx manbai: Twelve Data (%s)", PRICE_SYMBOL)
    await drop_closed_data()
    last = BARS[-1]["ts"] if BARS else ""
    await fill_history("9999")
    if last:
        await catch_up(last)
    _spawn(live_loop())  # catch_up'dan keyin: jonli sham oraliqni yashirib qo'ymasin
    while True:
        try:
            now = utc_now()
            if market_open(now) and now.weekday() < 5 and TRADE_START_UTC <= now.hour < TRADE_END_UTC:
                await poll_once()
        except Exception:
            log.exception("Narx so'rovida xato")
        await asyncio.sleep(max(63 - utc_now().second, 1))


# Jonli narx (kalitsiz) — shamlarning asosiy manbasi: ko‘ringan sham yopilgach ham o‘zgarmaydi.
# Twelve Data faqat bu oqim uzilganda to‘ldiradi.
LIVE_URL = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD"
LIVE: dict = {}  # shakllanayotgan M1 sham: m (boshlanish), o, h, l, c, at


def parse_quote(data, now: datetime) -> float | None:
    """Bid va ask o'rtasi. 60 soniyadan eski narx olinmaydi."""
    try:
        q = data[0]
        if now.timestamp() - q["ts"] / 1000 > 60:
            return None
        p = q["spreadProfilePrices"][0]
        return round((p["bid"] + p["ask"]) / 2, 2)
    except (KeyError, IndexError, TypeError):
        return None


def twelve_hours(t: datetime) -> bool:
    return t.weekday() < 5 and TRADE_START_UTC <= t.hour < TRADE_END_UTC


def live_bar() -> dict | None:
    if not LIVE:
        return None
    close = LIVE["m"] + timedelta(minutes=1)
    return {"ts": close.strftime(TS_FMT), **{k: LIVE[k] for k in "ohlc"}}


async def live_tick(price: float, now: datetime):
    minute = now.replace(second=0, microsecond=0)
    if LIVE.get("m") == minute:
        LIVE.update(h=max(LIVE["h"], price), l=min(LIVE["l"], price), c=price)
        return
    done, start = live_bar(), LIVE.get("m")
    # o‘rtasidan boshlangan daqiqa (qayta ishga tushish, uzilish) to‘liq emas: yozilmaydi
    whole = LIVE.get("whole")
    fresh = start is not None and minute - start == timedelta(minutes=1)
    LIVE.update(m=minute, o=price, h=price, l=price, c=price, whole=fresh or now.second < 5)
    if done and whole and (not BARS or done["ts"] > BARS[-1]["ts"]):
        await store_bar(done)
        await process_bar(done, engine=twelve_hours(start))


async def live_loop():
    warned = -1e9
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
        while True:
            try:
                now = utc_now()
                if market_open(now):
                    async with session.get(LIVE_URL) as r:
                        price = parse_quote(await r.json(content_type=None), now)
                    if price:
                        await live_tick(price, utc_now())
                else:
                    LIVE.clear()
            except Exception as e:
                if time.monotonic() - warned > 600:
                    warned = time.monotonic()
                    log.warning("Jonli narx olinmadi: %r", e)
            await asyncio.sleep(1)


async def api_price(request):
    bar = live_bar()
    if not bar:
        return _api_json({"ok": False})
    return _api_json({"ok": True, "t": int(LIVE["m"].timestamp()), "time": fmt_local_dt(bar["ts"], with_date=False),
                      **{k: bar[k] for k in "ohlc"}})


def atr(bars: list[dict], n: int = 14) -> float | None:
    if len(bars) < n + 1:
        return None
    trs = []
    for i in range(len(bars) - n, len(bars)):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / n


def pick_sl_pips(dist_pips: float) -> int | None:
    for s in SL_STEPS:
        if dist_pips <= s:
            return s
    return None


def detect_signal(bars: list[dict]) -> dict | None:
    if len(bars) < 40:
        return None
    a = atr(bars)
    if not a or a <= 0:
        return None
    last = bars[-1]
    rng = last["h"] - last["l"]
    body = abs(last["c"] - last["o"])
    c = last["c"]

    ref = bars[-32:-2]
    sw_hi, sw_lo = max(b["h"] for b in ref), min(b["l"] for b in ref)
    two = bars[-2:]
    sweep_hi, sweep_lo = max(b["h"] for b in two), min(b["l"] for b in two)

    if sweep_hi - sw_hi >= PIP_SIZE and c < sw_hi and c < last["o"] and body >= 0.5 * a:
        s = pick_sl_pips((sweep_hi - c) / PIP_SIZE + 2)
        if s:
            return {
                "side": "SELL",
                "strategy": "SWEEP",
                "entry": c,
                "sl_pips": s,
                "reason": f"Narx yuqoridagi likvidlikni ({sw_hi:.2f}) yig‘ib, pastga qaytdi (stop-hunt).",
            }
    if sw_lo - sweep_lo >= PIP_SIZE and c > sw_lo and c > last["o"] and body >= 0.5 * a:
        s = pick_sl_pips((c - sweep_lo) / PIP_SIZE + 2)
        if s:
            return {
                "side": "BUY",
                "strategy": "SWEEP",
                "entry": c,
                "sl_pips": s,
                "reason": f"Narx pastdagi likvidlikni ({sw_lo:.2f}) yig‘ib, yuqoriga qaytdi (stop-hunt).",
            }

    if rng > 0 and rng >= 2 * a and body >= 0.7 * rng:
        ref10 = bars[-11:-1]
        mid = (last["h"] + last["l"]) / 2
        if c > max(b["h"] for b in ref10) and (last["h"] - c) <= 0.25 * rng:
            s = pick_sl_pips((c - mid) / PIP_SIZE + 1)
            if s:
                return {
                    "side": "BUY",
                    "strategy": "IMPULSE",
                    "entry": c,
                    "sl_pips": s,
                    "reason": "Kuchli yuqoriga impuls: narx oldingi High ni yirik sham bilan yorib o‘tdi.",
                }
        if c < min(b["l"] for b in ref10) and (c - last["l"]) <= 0.25 * rng:
            s = pick_sl_pips((mid - c) / PIP_SIZE + 1)
            if s:
                return {
                    "side": "SELL",
                    "strategy": "IMPULSE",
                    "entry": c,
                    "sl_pips": s,
                    "reason": "Kuchli pastga impuls: narx oldingi Low ni yirik sham bilan yorib o‘tdi.",
                }
    return None


_zone_cache: tuple = (None, (None, None))


async def zone_scan() -> tuple[dict | None, str | None]:
    """Natija oxirgi sham o‘zgarmaguncha keshda turadi."""
    global _zone_cache
    key = (DB_NAME, *BARS[-1].values()) if BARS else None
    if key and _zone_cache[0] == key:
        return _zone_cache[1]
    since = (utc_now() - timedelta(days=BAR_DAYS)).strftime(TS_FMT)
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM bars WHERE ts >= ? ORDER BY ts", (since,))
        rows = [dict(r) for r in await cur.fetchall()]
    _zone_cache = (key, zona.scan(rows, TRADE_START_UTC, TRADE_END_UTC))
    return _zone_cache[1]


async def publish_auto_signal(det: dict) -> dict | None:
    side, entry = det["side"], round(det["entry"], 2)
    sgn = 1 if side == "BUY" else -1
    if det["strategy"] == "ZONE":
        sl, tp1, tp2 = (round(det[k], 2) for k in ("sl", "tp1", "tp2"))
        tp3 = None
    else:
        sl = round(entry - sgn * det["sl_pips"] * PIP_SIZE, 2)
        tp1, tp2, tp3 = (round(entry + sgn * p * PIP_SIZE, 2) for p in TP_PIPS)
    err = validate_levels(side, entry, sl, tp1, tp2)
    if err:
        log.warning("Avto-signal darajalari noto'g'ri: %s", err)
        return None
    z = ZONE_PIPS * PIP_SIZE
    zone_lo, zone_hi = (round(entry - z, 2), entry) if side == "BUY" else (entry, round(entry + z, 2))
    if det["strategy"] == "ZONE":
        zone_lo, zone_hi = (round(v, 2) for v in det["zone"])
    paper = 1 if await signal_mode() == "paper" else 0
    seq = 0
    if det["strategy"] != "NEWS":
        seq = len([s for s in await count_today_auto() if s.get("strategy") != "NEWS"]) + 1
    sig, created = await create_gold_signal(
        side,
        entry,
        sl,
        tp1,
        tp2,
        "",
        tp3=tp3,
        zone_lo=zone_lo,
        zone_hi=zone_hi,
        strategy=det["strategy"],
        reason=det["reason"],
        live=1,
        paper=paper,
        seq=seq,
    )
    if created:
        # Eski signal (masalan TP1 olgan) endi kuzatilmaydi: yangi signaldan keyin uning xabari kelmaydi
        async with aiosqlite.connect(DB_NAME) as db:
            await db.execute("UPDATE gold_signals SET live = 0 WHERE live = 1 AND id != ?", (sig["id"],))
            await db.commit()
        await set_setting("prealert_sides", "")
        await send_event(sig, await render_gold_signal(sig), "gold")
    return sig if created else None


async def open_auto_signal() -> dict | None:
    for sig in await live_signals():
        if sig["status"] == "OPEN":
            return sig
    return None


async def maybe_dolivka(sig: dict, det: dict):
    """Ochiq signal TP olmagan va yana o‘sha tomonga moment bo‘lsa, bir marta dolivka xabari."""
    if sig.get("strategy") == "ZONE":
        return
    if det["side"] != sig["side"] or sig["status"] != "OPEN" or sig.get("dolivka") or sig.get("be_sent"):
        return
    if (utc_now() - _parse_ts(sig["created_at"])).total_seconds() < SIGNAL_COOLDOWN_MIN * 60:
        return
    price = det["entry"]
    if not min(sig["sl"], sig["tp1"]) < price < max(sig["sl"], sig["tp1"]):
        return
    await update_signal_fields(sig["id"], dolivka=1)
    await send_event(sig, render_dolivka(sig, price), "gold")


async def live_signals() -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM gold_signals WHERE live = 1 ORDER BY id ASC")
        return [dict(r) for r in await cur.fetchall()]


async def update_signal_fields(sig_id: int, **fields):
    cols = ", ".join(f"{k} = ?" for k in fields)
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(f"UPDATE gold_signals SET {cols} WHERE id = ?", (*fields.values(), sig_id))
        await db.commit()


async def track_one(sig: dict, bar: dict):
    h, l, c = bar["h"], bar["l"], bar["c"]
    buy = sig["side"] == "BUY"
    entry = sig["entry"]
    status = sig["status"]
    be_active = bool(sig.get("be_sent")) or status in ("TP1", "TP2")
    stop = entry if be_active else sig["sl"]

    if (l <= stop) if buy else (h >= stop):
        if status == "OPEN":
            new, changed = await set_gold_result(sig["id"], "BE" if sig.get("be_sent") else "SL")
            if changed:
                await send_event(new, render_result_update(new), "result")
        else:
            await update_signal_fields(sig["id"], live=0)
        return

    favorable_pips = ((h - entry) if buy else (entry - l)) / PIP_SIZE
    if status == "OPEN" and not sig.get("p50_sent") and favorable_pips >= MILESTONE_50_PIPS:
        await update_signal_fields(sig["id"], p50_sent=1)
        await send_event(sig, f"Signal #{sig['id']} ({sig['side']}): <b>+{MILESTONE_50_PIPS:.0f} pips ✅</b>", "be")

    def reached(level: float) -> bool:
        return (h >= level) if buy else (l <= level)

    target = None
    if sig.get("tp3") and reached(sig["tp3"]):
        target = "TP3"
    elif reached(sig["tp2"]):
        target = "TP2"
    elif reached(sig["tp1"]):
        target = "TP1"
    order = {"OPEN": 0, "TP1": 1, "TP2": 2, "TP3": 3}
    if target and order[target] > order.get(status, 0):
        new, changed = await set_gold_result(sig["id"], target, keep_live=(target != "TP3"))
        if changed:
            await send_event(new, render_result_update(new), "result")
        return

    age_min = (utc_now() - _parse_ts(sig["created_at"])).total_seconds() / 60
    zoned = sig.get("strategy") == "ZONE"
    if age_min >= (ZONE_MAX_MIN if zoned else SIGNAL_MAX_MIN):
        if status == "OPEN":
            pips = round(((c - entry) if buy else (entry - c)) / PIP_SIZE, 1)
            new, changed = await set_gold_result(sig["id"], "EXP", pips=pips)
            if changed:
                await send_event(new, render_result_update(new), "result")
        else:
            await update_signal_fields(sig["id"], live=0)
        return

    if status == "OPEN" and not sig.get("be_sent") and not zoned:
        extreme = h if buy else l
        prev = sig["mfe"] if sig.get("mfe") is not None else entry
        mfe = max(prev, extreme) if buy else min(prev, extreme)
        if mfe != sig.get("mfe"):
            await update_signal_fields(sig["id"], mfe=mfe)
        mfe_pips = abs(mfe - entry) / PIP_SIZE
        pull = ((mfe - c) if buy else (c - mfe)) / PIP_SIZE
        if mfe_pips >= BE_ARM_PIPS and pull >= BE_PULLBACK_PIPS:
            await update_signal_fields(sig["id"], be_sent=1)
            await send_event(sig, render_be_advice(sig, c), "be")


async def count_today_auto() -> list[dict]:
    rows = await gold_signals_for_day(local_now().date(), paper=None)
    return [r for r in rows if (r.get("strategy") or "MANUAL") != "MANUAL"]


async def news_blackout() -> bool:
    """Muhim USD yangiligidan oldin va keyin texnik kirish qilinmaydi."""
    events, _ = await get_calendar()
    now = utc_now()
    return any(
        e["cur"] == "USD" and e["impact"] == "high" and abs((e["when"] - now).total_seconds()) <= NEWS_BLACKOUT_MIN * 60
        for e in events
    )


async def can_enter() -> bool:
    """Hozir yangi texnik kirish mumkinmi (savdo soati, jonli narx, yangilik yo'q)."""
    now = utc_now()
    if now.weekday() >= 5 or not (TRADE_START_UTC <= now.hour < TRADE_END_UTC):
        return False
    if not bars_ok(BARS) or not market_open(utc_now()) or feed_frozen(BARS):
        return False
    if (now - _parse_ts(BARS[-1]["ts"])).total_seconds() > 180:
        return False
    return not await news_blackout()


async def shadow_step(bar: dict, engine: bool):
    """Yashirin sinov: jonli signallardan mustaqil, xatosi ularga ta'sir qilmaydi."""
    try:
        await shadow.track(bar)
        if engine:
            for text in await shadow.news_step(utc_now().replace(tzinfo=None)):
                await notify_admins(text)
        if engine and await can_enter():
            det = detect_signal(BARS)
            if det:
                await shadow.enter(det, BARS[-1]["ts"])
    except Exception:
        log.exception("Yashirin sinovda xato")
    try:
        await channels.track(DB_NAME, bar)
    except Exception:
        log.exception("Kanal kuzatuvida xato")


async def engine_step():
    now = utc_now()
    if not await can_enter():
        return
    if await open_auto_signal():
        return
    todays = await count_today_auto()
    if len(todays) >= MAX_SIGNALS_PER_DAY or sum(s["status"] == "SL" for s in todays) >= MAX_SL_PER_DAY:
        return
    if todays:
        last = max(_parse_ts(s["created_at"]) for s in todays)
        if (now - last).total_seconds() < SIGNAL_COOLDOWN_MIN * 60:
            return
    det, waiting = await zone_scan()
    if det:
        await publish_auto_signal(det)
        return
    if waiting:
        pre = {"side": waiting}
        sent = (await get_setting("prealert_sides", "") or "").split(",")
        if pre["side"] not in sent:
            await set_setting("prealert_sides", ",".join([*filter(None, sent), pre["side"]]))
            await dispatch(
                render_prealert(pre),
                "prealert",
                len([s for s in todays if s.get("strategy") != "NEWS"]) + 1,
            )


async def process_bar(bar: dict, engine: bool = True):
    async with _bar_lock:
        try:
            for sig in await live_signals():
                await track_one(sig, bar)
            if engine:
                await engine_step()
        except Exception:
            log.exception("Bar qayta ishlashda xato")
        await shadow_step(bar, engine)


async def send_news_signal(code: str, when_utc: datetime):
    hist = await get_signal(code)
    mins = max(round((when_utc - utc_now()).total_seconds() / 60), 1)
    when_l = when_utc.astimezone(LOCAL_TZ).strftime("%H:%M")
    head = (
        f"{_time_line()}\n"
        f"⏰ <b>{mins}</b> daqiqadan keyin <b>{html.escape(news_label(code))}</b> ({when_l})\n"
        "📰 <b>News signal</b>\n\n"
    )
    await dispatch(head + hist["text"], "news")

    fresh = bars_ok(BARS) and (utc_now() - _parse_ts(BARS[-1]["ts"])).total_seconds() < 300
    if hist["bias"] in ("BUY", "SELL") and fresh:
        current = await open_auto_signal()
        if current:
            await maybe_dolivka(current, {"side": hist["bias"], "entry": BARS[-1]["c"]})
            return
        if len(await count_today_auto()) >= MAX_SIGNALS_PER_DAY:
            return
        await publish_auto_signal(
            {
                "side": hist["bias"],
                "strategy": "NEWS",
                "entry": BARS[-1]["c"],
                "sl_pips": SL_STEPS[-1],
                "reason": f"{news_label(code)}: tarixiy ustunlik. Yangilik paytida spred kengayadi, shuning uchun SL {SL_STEPS[-1]} pip.",
            }
        )


async def news_reminders():
    """Har bir muhim USD voqeasi (FOMC bayonnomasi ham) oldidan bir marta eslatma."""
    events, _ = await get_calendar()
    now = utc_now()
    due: dict = {}
    for e in events:
        if e["cur"] == "USD" and e["impact"] == "high" and 0 < (e["when"] - now).total_seconds() <= NEWS_REMIND_MIN * 60:
            due.setdefault(e["when"], []).append(e["title"])
    if not due:
        return
    sent = (await get_setting("news_reminded") or "").split(",")
    for when, titles in due.items():
        key = str(int(when.timestamp()))
        if key in sent:
            continue
        sent.append(key)
        await set_setting("news_reminded", ",".join(sent[-40:]))
        left = max(1, round((when - now).total_seconds() / 60))
        await dispatch(
            f"⏰ <b>{left} daqiqadan keyin muhim yangilik</b> · {when.astimezone(LOCAL_TZ):%H:%M}\n"
            + "\n".join(f"🔴 {html.escape(x)}" for x in titles)
            + "\n\nNarx keskin sakrashi mumkin. Ochiq savdoda SL turganini tekshiring yoki yangilikdan oldin yoping.",
            "news",
        )


async def news_tick() -> list[int]:
    now = utc_now()
    horizon = (now + timedelta(minutes=NEWS_LEAD_MIN)).strftime(TS_FMT)
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM news_schedule WHERE sent = 0 AND when_utc <= ? ORDER BY when_utc ASC", (horizon,)
        )
        rows = [dict(r) for r in await cur.fetchall()]
        for r in rows:
            await db.execute("UPDATE news_schedule SET sent = 1 WHERE id = ?", (r["id"],))
        await db.commit()
    done = []
    for r in rows:
        when = _parse_ts(r["when_utc"])
        if when > now:
            await send_news_signal(r["code"], when)
            done.append(r["id"])
    return done


async def feed_watchdog():
    global _last_feed_warn
    now = utc_now()
    if now.weekday() >= 5 or not (TRADE_START_UTC <= now.hour < TRADE_END_UTC):
        return
    age = None if not BARS else (now - _parse_ts(BARS[-1]["ts"])).total_seconds()
    if (age is None or age > 600) and time.monotonic() - _last_feed_warn > 3600:
        _last_feed_warn = time.monotonic()
        await notify_admins(
            "⚠️ Narx kelmayapti (TradingView yoki Twelve Data), avto-signallar to‘xtab qoldi. Narx manbasini tekshiring."
        )


async def news_loop():
    while True:
        try:
            await get_calendar()
            await news_tick()
            await news_reminders()
            await record_past_news()
            await record_reactions()
            await subs_tick()
            await feed_watchdog()
        except Exception:
            log.exception("News/watchdog xatosi")
        await asyncio.sleep(15)


# Admin buyruqlari
async def add_channels(message: Message, links: list[str]):
    """Havolalarni kuzatuvga qo'shadi va har biriga aniq javob beradi."""
    await send_safe_html(message, "⏳ Havola qabul qilindi, kanalni o‘qiyapman...")
    for raw in links[:10]:
        name = channels.channel_name(raw)
        if not name:
            text = f"{html.escape(raw)}: bu ochiq kanal havolasi emas. Yopiq (t.me/+...) kanallar o‘qilmaydi."
        else:
            try:
                text = await channels.add(DB_NAME, name, utc_now().replace(tzinfo=None))
            except Exception:
                log.exception("Kanal qo‘shilmadi")
                text = f"@{name}: o‘qib bo‘lmadi, keyinroq urinib ko‘ring."
        await send_safe_html(message, text)


async def channel_links_filter(message: Message) -> bool:
    """Faqat t.me havolalaridan iborat xabar, admin yoki ruxsati bor odamdan."""
    words = (message.text or "").split()
    if not words or not all(re.match(r"(?i)(https?://)?(t|telegram)\.me/", w) for w in words):
        return False
    return is_admin(message) or bool(message.from_user and await channels.allowed(DB_NAME, message.from_user.id))


@dp.message(channel_links_filter)
async def channel_links(message: Message):
    await add_channels(message, message.text.split())


@dp.message(Command("kanal"))
async def cmd_kanal(message: Message):
    admin = is_admin(message)
    if not admin and not (message.from_user and await channels.allowed(DB_NAME, message.from_user.id)):
        await send_safe_html(message, "Bu bo‘lim yopiq.")
        return
    args = (message.text or "").split()[1:]
    period = {"hafta": 7, "oy": 30}.get(args[0].lower()) if args else None
    if not args or period:
        await send_safe_html(message, await channels.report(DB_NAME, period, utc_now().replace(tzinfo=None)))
        return
    removing = args[0].lower() in ("ochir", "o‘chir", "o'chir") and len(args) > 1
    if removing and not admin:
        await send_safe_html(message, "Kanalni faqat admin o‘chira oladi.")
        return
    if not removing:
        await add_channels(message, args)
        return
    for raw in args[1:11]:
        name = channels.channel_name(raw)
        await send_safe_html(message, await channels.remove(DB_NAME, name) if name else f"{html.escape(raw)}: tushunmadim.")


async def access_text() -> str:
    rows = await channels.access_list(DB_NAME)
    names = "\n".join(f"• {html.escape(r['label'])} (<code>{r['user_id']}</code>)" for r in rows) or "Hozircha hech kim."
    return (f"🔐 <b>Kanal tekshirgichga ruxsati borlar</b>\n{names}\n\nBerish: <code>/ruxsat @nik</code> yoki <code>/ruxsat ID</code>\n"
            "Olib tashlash: <code>/ruxsat ochir @nik</code>")


@dp.message(Command("ruxsat"))
async def cmd_ruxsat(message: Message):
    """Kanal tekshirgichga ruxsat: faqat admin beradi va tugma bilan tasdiqlaydi."""
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    args = (message.text or "").split()[1:]
    if not args:
        await send_safe_html(message, await access_text())
        return
    removing = args[0].lower() in ("ochir", "o‘chir", "o'chir") and len(args) > 1
    found = await channels.find_user(DB_NAME, args[1] if removing else args[0])
    if not found:
        await send_safe_html(message, "Bu nik topilmadi. U odam botga /start yozsin, keyin qayta urinib ko‘ring. Yoki ID raqamini yozing.")
        return
    uid, label = found
    if removing:
        ok = await channels.revoke(DB_NAME, uid)
        await send_safe_html(message, f"{html.escape(label)}: ruxsat olib tashlandi." if ok else "Unda ruxsat yo‘q edi.")
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"kr:ok:{uid}"),
            InlineKeyboardButton(text="✖️ Bekor", callback_data="kr:no:0"),
        ]]
    )
    await send_safe_html(message, f"{html.escape(label)} (<code>{uid}</code>) ga Kanal tekshirgich ochilsinmi?", reply_markup=kb)


@dp.callback_query(F.data.startswith("kr:"))
async def ruxsat_cb(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Faqat admin", show_alert=True)
        return
    await callback.answer()
    _, action, raw = callback.data.split(":")
    text = "Bekor qilindi."
    if action == "ok":
        uid, label = await channels.find_user(DB_NAME, raw)
        await channels.grant(DB_NAME, uid, label, utc_now().replace(tzinfo=None))
        text = f"✅ {html.escape(label)} ga ruxsat berildi."
        try:
            await bot.send_message(uid, "✅ Sizga Kanal tekshirgich ochildi. Buyruq: /kanal")
        except Exception:
            text += " Unga xabar yuborilmadi: u botga /start yozmagan bo‘lishi mumkin."
    if callback.message:
        await callback.message.edit_text(text, parse_mode="HTML")


@dp.message(Command("sinov"))
async def cmd_sinov(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    await send_safe_html(message, await shadow.report())


@dp.message(Command("mode"))
async def cmd_mode(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    parts = (message.text or "").split()
    if len(parts) > 1:
        v = parts[1].lower()
        if v not in ("live", "paper"):
            await send_safe_html(message, "Foydalanish: <code>/mode live</code> yoki <code>/mode paper</code>")
            return
        await set_setting("mode", v)
    if await signal_mode() == "live":
        txt = "🟢 <b>JONLI rejim</b>: avtomatik signallar obunachilarga yuboriladi."
    else:
        txt = (
            "🧪 <b>SINOV rejimi</b>: avtomatik signallar faqat sizga keladi, natijalar hisoblanadi "
            "(/paperreport). Obunachilarga yuborilmaydi."
        )
    await send_safe_html(message, txt + "\nO‘zgartirish: /mode live yoki /mode paper")


@dp.message(Command("paperreport"))
async def cmd_paperreport(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    parts = (message.text or "").split()
    try:
        day = datetime.strptime(parts[1], "%Y-%m-%d").date() if len(parts) > 1 else local_now().date()
    except ValueError:
        await send_safe_html(message, "Foydalanish: <code>/paperreport 2026-12-16</code>")
        return
    await send_safe_html(message, await gold_report_text(day, scope="paper"))


@dp.message(Command("addnews"))
async def cmd_addnews(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    parts = (message.text or "").split()
    usage = (
        "Foydalanish: <code>/addnews CPI 2026-12-17 16:30</code>\n"
        f"(kod, sana, soat — {html.escape(BOT_TZ_NAME)} vaqti bilan). Kodlar: " + ", ".join(sorted(VALID_CODES))
    )
    if len(parts) < 4 or parts[1].upper() not in VALID_CODES:
        await send_safe_html(message, usage)
        return
    try:
        when = datetime.strptime(f"{parts[2]} {parts[3]}", "%Y-%m-%d %H:%M").replace(tzinfo=LOCAL_TZ)
    except ValueError:
        await send_safe_html(message, usage)
        return
    when_utc = when.astimezone(timezone.utc)
    if when_utc <= utc_now():
        await send_safe_html(message, "⚠️ Bu vaqt o‘tib ketgan.")
        return
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "INSERT INTO news_schedule (code, when_utc, created_at) VALUES (?, ?, ?)",
            (parts[1].upper(), when_utc.strftime(TS_FMT), utc_now().strftime(TS_FMT)),
        )
        await db.commit()
    await send_safe_html(
        message,
        f"✅ #{cur.lastrowid}: {html.escape(parts[1].upper())} {parts[2]} {parts[3]}. "
        f"News signal {NEWS_LEAD_MIN} daqiqa oldin yuboriladi.",
    )


@dp.message(Command("news"))
async def cmd_news(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM news_schedule WHERE sent = 0 AND when_utc > ? ORDER BY when_utc ASC LIMIT 15",
            (utc_now().strftime(TS_FMT),),
        )
        rows = [dict(r) for r in await cur.fetchall()]
    if not rows:
        await send_safe_html(message, "Rejalashtirilgan yangilik yo‘q. Qo‘shish: /addnews CPI 2026-12-17 16:30")
        return
    lines = ["📰 <b>Rejalashtirilgan yangiliklar</b>"]
    for r in rows:
        t = _parse_ts(r["when_utc"]).astimezone(LOCAL_TZ).strftime("%d.%m.%Y %H:%M")
        lines.append(f"#{r['id']} {html.escape(r['code'])} — {t}")
    lines.append("\nO‘chirish: /delnews ID")
    await send_safe_html(message, "\n".join(lines))


@dp.message(Command("delnews"))
async def cmd_delnews(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await send_safe_html(message, "Foydalanish: <code>/delnews 3</code>")
        return
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("DELETE FROM news_schedule WHERE id = ? AND sent = 0", (int(parts[1]),))
        await db.commit()
    await send_safe_html(message, "🗑 O‘chirildi." if cur.rowcount else "Bunday rejalashtirilgan yangilik topilmadi.")


@dp.message(Command("status"))
async def cmd_status(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    mode = await signal_mode()
    if BARS:
        age = int((utc_now() - _parse_ts(BARS[-1]["ts"])).total_seconds() // 60)
        feed = f"oxirgi sham {age} daqiqa oldin, jami {len(BARS)} ta ({'tayyor' if bars_ok(BARS) else 'hali yetarli emas'})"
    else:
        feed = "narx kelmagan"
    todays = await count_today_auto()
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM news_schedule WHERE sent = 0 AND when_utc > ?",
            (utc_now().strftime(TS_FMT),),
        )
        upcoming = int((await cur.fetchone())[0])
    await send_safe_html(
        message,
        "🔧 <b>Bot holati</b>\n"
        f"• Rejim: <b>{'JONLI' if mode == 'live' else 'SINOV'}</b>\n"
        f"• Narx manbai: {'Twelve Data' if TWELVEDATA_API_KEY else 'TradingView webhook'}\n"
        f"• Narx oqimi: {feed}\n"
        f"• Bugungi avto-signallar: {len(todays)}/{MAX_SIGNALS_PER_DAY}\n"
        f"• Rejalashtirilgan yangiliklar: {upcoming}\n"
        f"• Mini ilova: {WEBAPP_URL or 'yo‘q (PUBLIC_URL qo‘shing)'}\n" + await engine_diagnosis(),
    )


# --------------------------------------------------------------------------
# Haftalik / kunlik news kalendari
# --------------------------------------------------------------------------
CAL_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CAL_TTL = 3600
CAL_RETRY = 600
_cal: dict = {"events": [], "updated": None, "mono": 0.0, "next_try": 0.0}
_cal_lock = asyncio.Lock()
IMPACT_ICON = {"high": "🔴", "medium": "🟠", "low": "🟡"}
WEEKDAYS_UZ = ("Dushanba", "Seshanba", "Chorshanba", "Payshanba", "Juma", "Shanba", "Yakshanba")
MONTHS_UZ = (
    "yanvar", "fevral", "mart", "aprel", "may", "iyun",
    "iyul", "avgust", "sentabr", "oktabr", "noyabr", "dekabr",
)
CAL_MENU_TEXT = (
    "🗓 <b>Haftalik newslar</b>\n\n"
    "Oltinga eng kuchli ta’sir qiladigan iqtisodiy yangiliklar kalendari.\n"
    "Qaysi davrni ko‘rmoqchisiz?\n\n"
    "🔴 juda muhim · 🟠 muhim · 🥇 bot shu yangilik oldidan signal beradi"
)


def fmt_day(d: date) -> str:
    return f"{WEEKDAYS_UZ[d.weekday()]}, {d.day} {MONTHS_UZ[d.month - 1]}"


def _parse_dt(s: str) -> datetime:
    s = s.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_calendar(raw) -> list[dict]:
    out: list[dict] = []
    if not isinstance(raw, list):
        return out
    for e in raw:
        try:
            out.append(
                {
                    "title": str(e["title"]).strip(),
                    "cur": str(e.get("country", "")).strip().upper(),
                    "when": _parse_dt(str(e["date"])).astimezone(timezone.utc),
                    "impact": str(e.get("impact", "")).strip().lower(),
                    "forecast": str(e.get("forecast") or "").strip(),
                    "previous": str(e.get("previous") or "").strip(),
                    "actual": str(e.get("actual") or "").strip(),
                }
            )
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    out.sort(key=lambda x: x["when"])
    return out


def news_code_for(title: str, cur: str) -> str | None:
    if cur != "USD":
        return None
    t = title.lower()
    if "core cpi" in t:
        return "CORE_CPI"
    if "cpi" in t:
        return "CPI"
    if "non-farm" in t:
        return "NFP"
    if "federal funds rate" in t or "fomc statement" in t:
        return "FOMC"
    if "ppi" in t and "core" not in t:
        return "PPI"
    if "gdp" in t and "q/q" in t and "price" not in t:
        return "GDP"
    return None


async def fetch_calendar_raw():
    headers = {"User-Agent": "Mozilla/5.0 (compatible; XAUUSDBot/1.0)"}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), headers=headers) as s:
        async with s.get(CAL_URL) as r:
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status}")
            return await r.json(content_type=None)


async def sync_news_schedule(events: list[dict]) -> int:
    now = utc_now()
    now_s = now.strftime(TS_FMT)
    want = {}
    for e in events:
        code = news_code_for(e["title"], e["cur"])
        if code and e["impact"] == "high" and e["when"] > now:
            want[(code, e["when"].strftime(TS_FMT))] = e
    added = 0
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT id, code, when_utc, auto, sent FROM news_schedule WHERE when_utc > ?", (now_s,)
        )
        rows = await cur.fetchall()
        have = {(r[1], r[2]) for r in rows}
        for r in rows:
            if r[3] == 1 and r[4] == 0 and (r[1], r[2]) not in want:
                await db.execute("DELETE FROM news_schedule WHERE id = ?", (r[0],))
        for code, when_s in want:
            if (code, when_s) not in have:
                await db.execute(
                    "INSERT INTO news_schedule (code, when_utc, created_at, auto) VALUES (?, ?, ?, 1)",
                    (code, when_s, now_s),
                )
                added += 1
        await db.commit()
    return added


async def get_calendar() -> tuple[list[dict], datetime | None]:
    async with _cal_lock:
        now = time.monotonic()
        fresh = _cal["updated"] is not None and now - _cal["mono"] < CAL_TTL
        if not fresh and now >= _cal["next_try"]:
            try:
                raw = await fetch_calendar_raw()
                events = parse_calendar(raw)
                if not events:
                    raise ValueError("kalendar bo'sh")
                _cal.update(events=events, updated=utc_now(), mono=now)
                await set_setting("cal_json", json.dumps(raw))
                await sync_news_schedule(events)
            except Exception as e:
                log.warning("Kalendarni yuklab bo'lmadi: %s", e)
                _cal["next_try"] = now + CAL_RETRY
        if not _cal["events"]:
            saved = await get_setting("cal_json")
            if saved:
                try:
                    _cal["events"] = parse_calendar(json.loads(saved))
                except Exception:
                    pass
        return _cal["events"], _cal["updated"]


def event_lines(e: dict) -> list[str]:
    t = e["when"].astimezone(LOCAL_TZ).strftime("%H:%M")
    star = " 🥇" if news_code_for(e["title"], e["cur"]) else ""
    lines = [
        f"{IMPACT_ICON.get(e['impact'], '⚪')} <b>{t}</b> · {html.escape(e['cur'])} · {html.escape(e['title'])}{star}"
    ]
    parts = []
    if e["actual"]:
        parts.append(f"Natija: <b>{html.escape(e['actual'])}</b>")
    if e["forecast"]:
        parts.append(f"Prognoz: {html.escape(e['forecast'])}")
    if e["previous"]:
        parts.append(f"Oldingi: {html.escape(e['previous'])}")
    if parts:
        lines.append("   ┗ " + " · ".join(parts))
    return lines


def fit_lines(lines: list[str], limit: int) -> str:
    out, size = [], 0
    for i, ln in enumerate(lines):
        if size + len(ln) + 1 > limit:
            out.append(f"… yana {len(lines) - i} qator. Qolganini kunlik ko‘rinishda ko‘ring.")
            break
        out.append(ln)
        size += len(ln) + 1
    return "\n".join(out)


async def calendar_text(mode: str, offset: int, flt: str) -> str:
    events, updated = await get_calendar()
    day = local_now().date() + timedelta(days=offset)
    title = f"📆 <b>Kunlik newslar — {fmt_day(day)}</b>" if mode == "d" else "🗓 <b>Haftalik newslar</b>"
    scope = "faqat USD (oltin uchun)" if flt == "usd" else "barcha valyutalar"
    head = [title, f"<i>{html.escape(BOT_TZ_NAME)} vaqti · {scope} · faqat 🔴 🟠 muhimlari</i>", ""]
    if not events:
        return "\n".join(head + ["⚠️ Kalendar hozir yuklanmadi. Birozdan keyin qayta urinib ko‘ring."])

    evs = [e for e in events if e["impact"] in ("high", "medium") and (flt == "all" or e["cur"] == "USD")]
    if mode == "d":
        evs = [e for e in evs if e["when"].astimezone(LOCAL_TZ).date() == day]
    body: list[str] = []
    if not evs:
        body.append("Bu davrda muhim yangilik yo‘q.")
        if flt == "usd":
            body.append("Boshqa valyutalarni ko‘rish uchun “🌍 Hamma valyutalar” tugmasini bosing.")
        if mode == "d":
            days = [e["when"].astimezone(LOCAL_TZ).date() for e in events]
            if not (min(days) <= day <= max(days)):
                body.append("Kalendar faqat joriy haftani qamrab oladi.")
    cur_day = None
    for e in evs:
        d = e["when"].astimezone(LOCAL_TZ).date()
        if mode == "w" and d != cur_day:
            if cur_day is not None:
                body.append("")
            body.append(f"📆 <b>{fmt_day(d)}</b>")
            cur_day = d
        body += event_lines(e)

    foot = ["", f"🥇 — bot shu yangilikdan {NEWS_LEAD_MIN} daqiqa oldin news signal beradi"]
    foot.append(
        "Manba: Forex Factory"
        + (f" · yangilangan {updated.astimezone(LOCAL_TZ).strftime('%H:%M')}" if updated else "")
    )
    return fit_lines(head + body, 3800 - sum(len(x) + 1 for x in foot)) + "\n" + "\n".join(foot)


def cal_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📆 Kunlik (bugun)", callback_data="cal:d:0:usd"),
                InlineKeyboardButton(text="🗓 Haftalik", callback_data="cal:w:usd"),
            ],
            [InlineKeyboardButton(text="📜 Natijalar tarixi va AI taxmin", callback_data="nw:menu")],
        ]
    )


def cal_kb(mode: str, offset: int, flt: str) -> InlineKeyboardMarkup:
    other = "all" if flt == "usd" else "usd"
    flt_text = "🌍 Hamma valyutalar" if flt == "usd" else "🇺🇸 Faqat USD"

    def b(text: str, data: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=data)

    if mode == "d":
        rows = [
            [b("⬅️ Oldingi kun", f"cal:d:{offset - 1}:{flt}"), b("Keyingi kun ➡️", f"cal:d:{offset + 1}:{flt}")],
            [b("🗓 Haftalik", f"cal:w:{flt}"), b(flt_text, f"cal:d:{offset}:{other}")],
            [b("🖼 Rasm sifatida", f"cal:img:d:{offset}:{flt}")],
        ]
    else:
        rows = [
            [b("📆 Kunlik (bugun)", f"cal:d:0:{flt}"), b(flt_text, f"cal:w:{other}")],
            [b("🖼 Rasm sifatida", f"cal:img:w:{flt}")],
        ]
    rows.append([b("⬅️ Orqaga", "cal:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data.startswith("cal:"))
async def cal_cb(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    parts = callback.data.split(":")
    if parts[1] == "menu":
        await edit_or_send(callback.message, CAL_MENU_TEXT, cal_menu_kb())
        return
    if parts[1] == "img":
        try:
            if parts[2] == "d":
                mode, off, flt = "d", int(parts[3]), parts[4]
            elif parts[2] == "w":
                mode, off, flt = "w", 0, parts[3]
            else:
                return
        except (IndexError, ValueError):
            return
        if flt in ("usd", "all") and -7 <= off <= 7:
            await send_calendar_image(callback.message, callback.from_user.id, mode, off, flt)
        return
    try:
        if parts[1] == "d":
            mode, off, flt = "d", int(parts[2]), parts[3]
        elif parts[1] == "w":
            mode, off, flt = "w", 0, parts[2]
        else:
            return
    except (IndexError, ValueError):
        return
    if flt not in ("usd", "all") or not -7 <= off <= 7:
        return
    await edit_or_send(callback.message, await calendar_text(mode, off, flt), cal_kb(mode, off, flt))


# --------------------------------------------------------------------------
# Rasm, PDF va tarixni avtomatik yozish
# --------------------------------------------------------------------------
REACTION_MIN = int(os.getenv("REACTION_MIN", "15"))
IMPACT_COLOR = {"high": "#e0453a", "medium": "#f0932b", "low": "#f1c40f"}
CAL_IMG_MAX = 90
_render_lock = asyncio.Lock()
_last_render: dict[int, float] = {}


def plain_label(code: str) -> str:
    return "Boshqa" if code == "OTHER" else news_label(code).split(" ", 1)[-1]


def render_cooldown(user_id: int, seconds: int = 8) -> int:
    now = time.monotonic()
    last = _last_render.get(user_id, -1e9)
    if now - last < seconds:
        return int(seconds - (now - last)) + 1
    _last_render[user_id] = now
    return 0


def _table_figure(title, subtitle, columns, rows, footer, width=1100, row_h=32, min_height=0):
    from matplotlib.figure import Figure
    from matplotlib.patches import Rectangle

    top, head_h, foot_h, sec_h = 104, 34, 18 + 16 * len(footer), 30
    height = max(
        top + head_h + sum(sec_h if r["kind"] == "section" else row_h for r in rows) + foot_h,
        min_height,
    )
    fig = Figure(figsize=(width / 100, height / 100), dpi=100)
    fig.patch.set_facecolor("#ffffff")
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, width)
    ax.set_ylim(height, 0)
    ax.axis("off")
    ax.add_patch(Rectangle((0, 0), width, 64, color="#1f2a44"))
    ax.text(24, 33, title, va="center", ha="left", fontsize=17, fontweight="bold", color="#ffffff")
    ax.text(24, 84, subtitle, va="center", ha="left", fontsize=9.5, color="#5b6575")
    ax.add_patch(Rectangle((0, top), width, head_h, color="#2f4066"))
    for h, x, align, _ in columns:
        ax.text(
            x,
            top + head_h / 2,
            "" if h == "Muhimlik" else h,
            va="center",
            ha=align,
            fontsize=9.5,
            fontweight="bold",
            color="#ffffff",
        )
    y = top + head_h
    shade = False
    for r in rows:
        if r["kind"] == "section":
            ax.add_patch(Rectangle((0, y), width, sec_h, color="#dfe7f5"))
            ax.text(
                24,
                y + sec_h / 2,
                r["text"],
                va="center",
                ha="left",
                fontsize=10.5,
                fontweight="bold",
                color="#1f2a44",
            )
            y += sec_h
            shade = False
            continue
        if shade:
            ax.add_patch(Rectangle((0, y), width, row_h, color="#f4f6fa"))
        shade = not shade
        for ci, (h, x, align, maxc) in enumerate(columns):
            if h == "Muhimlik":
                if r.get("color"):
                    ax.add_patch(Rectangle((x - 9, y + row_h / 2 - 7), 18, 14, color=r["color"]))
                continue
            txt = str(r["cells"][ci])
            if maxc and len(txt) > maxc:
                txt = txt[: maxc - 1] + "…"
            ax.text(x, y + row_h / 2, txt, va="center", ha=align, fontsize=9.5, color="#1b2433")
        y += row_h
    for i, line in enumerate(footer):
        ax.text(24, height - foot_h + 16 + 16 * i, line, va="center", ha="left", fontsize=8.5, color="#5b6575")
    return fig


def _png_bytes(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100)
    return buf.getvalue()


def _select_events(events: list[dict], mode: str, day: date, flt: str) -> list[dict]:
    evs = [e for e in events if e["impact"] in ("high", "medium") and (flt == "all" or e["cur"] == "USD")]
    if mode == "d":
        evs = [e for e in evs if e["when"].astimezone(LOCAL_TZ).date() == day]
    return evs


def render_calendar_png(events: list[dict], mode: str, day: date, flt: str, updated: datetime | None) -> bytes:
    evs = _select_events(events, mode, day, flt)
    rows: list[dict] = []
    cur_day = None
    for e in evs[:CAL_IMG_MAX]:
        d = e["when"].astimezone(LOCAL_TZ).date()
        if mode == "w" and d != cur_day:
            rows.append({"kind": "section", "text": fmt_day(d)})
            cur_day = d
        star = "  ★" if news_code_for(e["title"], e["cur"]) else ""
        rows.append(
            {
                "kind": "row",
                "color": IMPACT_COLOR.get(e["impact"]),
                "cells": [
                    e["when"].astimezone(LOCAL_TZ).strftime("%H:%M"),
                    e["cur"],
                    "",
                    e["title"] + star,
                    e["actual"] or "–",
                    e["forecast"] or "–",
                    e["previous"] or "–",
                ],
            }
        )
    if len(evs) > CAL_IMG_MAX:
        rows.append(
            {"kind": "section", "text": f"… yana {len(evs) - CAL_IMG_MAX} ta yangilik (kunlik ko‘rinishda ko‘ring)"}
        )
    if not evs:
        rows.append({"kind": "section", "text": "Bu davrda muhim yangilik yo‘q"})
    columns = [
        ("Vaqt", 28, "left", 8),
        ("Valyuta", 110, "left", 8),
        ("Muhimlik", 214, "center", 0),
        ("Yangilik", 262, "left", 56),
        ("Natija", 850, "right", 10),
        ("Prognoz", 955, "right", 10),
        ("Oldingi", 1068, "right", 10),
    ]
    title = f"Kunlik newslar — {fmt_day(day)}" if mode == "d" else "Haftalik newslar"
    scope = "faqat USD (oltin uchun)" if flt == "usd" else "barcha valyutalar"
    footer = [
        f"Qizil — juda muhim, to‘q sariq — muhim. ★ — bot shu yangilikdan {NEWS_LEAD_MIN} daqiqa oldin news signal beradi.",
        "Manba: Forex Factory"
        + (f" · yangilangan {updated.astimezone(LOCAL_TZ).strftime('%H:%M')}" if updated else ""),
    ]
    fig = _table_figure(title, f"{BOT_TZ_NAME} vaqti · {scope}", columns, rows, footer)
    return _png_bytes(fig)


async def send_calendar_image(message: Message, user_id: int, mode: str, off: int, flt: str):
    wait_s = render_cooldown(user_id)
    if wait_s:
        await message.answer(f"⏳ Iltimos, {wait_s} soniyadan keyin qayta urinib ko‘ring.")
        return
    events, updated = await get_calendar()
    if not events:
        await message.answer("⚠️ Kalendar hozir yuklanmadi. Birozdan keyin qayta urinib ko‘ring.")
        return
    day = local_now().date() + timedelta(days=off)
    try:
        async with _render_lock:
            png = await asyncio.to_thread(render_calendar_png, events, mode, day, flt, updated)
    except ImportError:
        await message.answer("⚠️ Rasm yaratish uchun matplotlib o‘rnatilmagan (requirements.txt ni yangilang).")
        return
    except Exception:
        log.exception("Kalendar rasmi yaratilmadi")
        await message.answer("⚠️ Rasm yaratib bo‘lmadi. Matnli ko‘rinishdan foydalaning.")
        return
    cap = "🗓 Haftalik newslar" if mode == "w" else f"📆 Kunlik newslar — {fmt_day(day)}"
    await message.answer_photo(BufferedInputFile(png, filename="newslar.png"), caption=f"{cap} · {BOT_TZ_NAME} vaqti")


async def history_rows_since(code: str, days: int) -> list[dict]:
    since = (local_now().date() - timedelta(days=days)).isoformat()
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        sql = "SELECT * FROM cpi_events WHERE news_code = ? AND event_date >= ? ORDER BY event_date DESC LIMIT 500"
        rows = await (await db.execute(sql, (code, since))).fetchall()
        # Core CPI CPI bilan bir daqiqada chiqadi: narx harakati bir xil
        if not rows and code == "CORE_CPI":
            rows = await (await db.execute(sql, ("CPI", since))).fetchall()
        return [dict(r) for r in rows]


def history_codes(code: str) -> list[str]:
    if code != "all":
        return [code]
    return [c for c, _ in NEWS_TYPES if c != "CORE_CPI"] + ["OTHER"]


def row_levels(r: dict) -> tuple[float, float]:
    sgn = 1 if r["direction"] == "▲" else -1
    peak = r["price"] + sgn * r["move_pts"] * PIP_SIZE
    back = peak - sgn * r["otkat_pts"] * PIP_SIZE
    return peak, back


def _history_pages(groups: list[tuple[str, str, list[dict]]], period: str, generated: str) -> list:
    W = 827
    sub = f"Davr: oxirgi {period} · tayyorlandi: {generated} ({BOT_TZ_NAME})"
    footer = [
        f"Real yozuvlar asosida. 1 pip = {PIP_SIZE:g} narx. Harakat: Boshlang‘ich narx -> Cho‘qqi -> Otkat (qaytish nuqtasi).",
        f"Avtomatik yozuvlarda hisob yangilikdan keyingi {REACTION_MIN} daqiqa bo‘yicha. Bu moliyaviy maslahat emas.",
    ]
    title = "XAU/USD — yangiliklardan keyin narx harakati"

    def pct(r):
        return f"{r['otkat_pts'] / r['move_pts'] * 100:.0f}%" if r["move_pts"] > 0 else "–"

    sum_cols = [
        ("Yangilik", 28, "left", 30),
        ("Soni", 380, "right", 6),
        ("Yurish (pip)", 500, "right", 10),
        ("Otkat (pip)", 620, "right", 10),
        ("Otkat %", 715, "right", 8),
        ("▲ / ▼", 800, "right", 10),
    ]
    sum_rows = []
    for code, label, rows in groups:
        n = len(rows)
        am = sum(r["move_pts"] for r in rows) / n
        ao = sum(r["otkat_pts"] for r in rows) / n
        up = sum(1 for r in rows if r["direction"] == "▲")
        sum_rows.append(
            {
                "kind": "row",
                "cells": [
                    label,
                    n,
                    f"{am:.0f}",
                    f"{ao:.0f}",
                    f"{ao / am * 100:.0f}%" if am else "–",
                    f"{up} / {n - up}",
                ],
            }
        )
    every = [r for _, _, rows in groups for r in rows]
    buys = sum(1 for r in every if r["direction"] == "▲")
    since = min(r["event_date"] for r in every)
    sum_rows.append({"kind": "section", "text": f"Jami {len(every)} ta yangilik ({since} dan beri)"})
    sum_rows.append(
        {"kind": "section", "text": f"BUY (narx ko‘tarildi): {buys} ta   ·   SELL (narx tushdi): {len(every) - buys} ta"}
    )
    pages = [_table_figure(title, sub, sum_cols, sum_rows, footer, width=W, row_h=30, min_height=1169)]

    det_cols = [
        ("Sana", 24, "left", 11),
        ("Kod", 100, "left", 9),
        ("Kirish", 190, "right", 8),
        ("Yo‘n", 230, "center", 4),
        ("Cho‘qqi", 305, "right", 8),
        ("Yurish", 380, "right", 7),
        ("Otkatga", 465, "right", 8),
        ("Otkat", 540, "right", 7),
        ("Otkat %", 615, "right", 7),
        ("Hisobot", 805, "right", 26),
    ]
    flat: list[dict] = []
    for code, label, rows in groups:
        flat.append({"kind": "section", "text": f"{label} — {len(rows)} ta yozuv"})
        for r in rows:
            peak, back = row_levels(r)
            rep_txt = f"{r['price']:.2f}->{peak:.2f} (otkat {peak:.2f}->{back:.2f})"
            flat.append(
                {
                    "kind": "row",
                    "cells": [
                        r["event_date"],
                        code,
                        f"{r['price']:.2f}",
                        r["direction"],
                        f"{peak:.2f}",
                        f"{r['move_pts']:.0f}",
                        f"{back:.2f}",
                        f"{r['otkat_pts']:.0f}",
                        pct(r),
                        rep_txt,
                    ],
                }
            )
    cap = 31
    chunks, cur = [], []
    for item in flat:
        if len(cur) >= cap:
            if cur and cur[-1]["kind"] == "section":
                item_back = cur.pop()
                chunks.append(cur)
                cur = [item_back]
            else:
                chunks.append(cur)
                cur = []
        cur.append(item)
    if cur:
        chunks.append(cur)
    for ch in chunks:
        pages.append(_table_figure(title, sub, det_cols, ch, footer, width=W, row_h=30, min_height=1169))
    return pages


def render_history_pdf(groups: list[tuple[str, str, list[dict]]], period: str, generated: str) -> bytes:
    from matplotlib.backends.backend_pdf import PdfPages

    pages = _history_pages(groups, period, generated)
    buf = io.BytesIO()
    with PdfPages(buf, metadata={"Title": "XAU/USD yangiliklar tarixi"}) as pdf:
        for fig in pages:
            pdf.savefig(fig)
    return buf.getvalue()


@dp.callback_query(F.data.startswith("pdf:"))
async def pdf_cb(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    try:
        _, code, yrs = callback.data.split(":")
    except ValueError:
        return
    if (code != "all" and code not in VALID_CODES) or yrs not in ("1", "5"):
        return
    wait_s = render_cooldown(callback.from_user.id)
    if wait_s:
        await callback.message.answer(f"⏳ Iltimos, {wait_s} soniyadan keyin qayta urinib ko‘ring.")
        return
    groups = []
    for c in history_codes(code):
        rows = await history_rows_since(c, 365 * int(yrs))
        if rows:
            groups.append((c, plain_label(c), rows))
    if not groups:
        await send_safe_html(
            callback.message,
            "📄 <b>PDF tarix</b>\n\n"
            f"Oxirgi {yrs} yil uchun hozircha real yozuv yo‘q. Bot har bir muhim USD yangiligidan keyin narx "
            "harakatini (yurish va otkat, pip) avtomatik yozib boradi, shuning uchun tarix yangiliklar o‘tgan sari to‘lib boradi.\n"
            "Raqamlar to‘qib chiqarilmaydi: faqat haqiqiy yozuvlar PDF ga kiradi.",
            reply_markup=news_back_kb(code if code != "all" else "CPI"),
        )
        return
    note = await callback.message.answer("⏳ PDF tayyorlanmoqda...")
    try:
        async with _render_lock:
            pdf = await asyncio.to_thread(
                render_history_pdf, groups, f"{yrs} yil", local_now().strftime("%d.%m.%Y %H:%M")
            )
        total = sum(len(r) for _, _, r in groups)
        name = f"yangiliklar_tarixi_{code.lower()}_{yrs}yil.pdf"
        await callback.message.answer_document(
            BufferedInputFile(pdf, filename=name),
            caption=f"📄 Yangiliklar tarixi · {yrs} yil · {total} ta real yozuv",
        )
    except ImportError:
        await callback.message.answer("⚠️ PDF yaratish uchun matplotlib o‘rnatilmagan (requirements.txt ni yangilang).")
    except Exception:
        log.exception("PDF yaratilmadi")
        await callback.message.answer("⚠️ PDF yaratib bo‘lmadi, birozdan keyin qayta urinib ko‘ring.")
    finally:
        try:
            await note.delete()
        except Exception:
            pass


async def compute_reaction(when: datetime) -> dict | None:
    a = (when - timedelta(minutes=3)).strftime(TS_FMT)
    b = (when + timedelta(minutes=REACTION_MIN)).strftime(TS_FMT)
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM bars WHERE ts >= ? AND ts <= ? ORDER BY ts ASC", (a, b))
        bars = [dict(r) for r in await cur.fetchall()]
    # Avtomatik yozuv faqat to‘liq narx bilan: e'longacha oxirgi sham va keyingi barcha daqiqalar
    w = when.strftime(TS_FMT)
    if sum(x["ts"] > w for x in bars) < REACTION_MIN or all(x["ts"] != w for x in bars):
        return None
    r = reaction_of(bars, when)
    return r if r and r["move"] > 0 else None


def reaction_of(bars: list[dict], when: datetime) -> dict | None:
    w = when.strftime(TS_FMT)
    before = [x for x in bars if x["ts"] <= w]
    after = [x for x in bars if x["ts"] > w]
    if not before or len(after) < max(REACTION_MIN - 3, 5):
        return None
    ref = before[-1]["c"]
    hi, lo = max(x["h"] for x in after), min(x["l"] for x in after)
    up, dn = hi - ref, ref - lo
    direction, extreme, move = ("▲", hi, up) if up >= dn else ("▼", lo, dn)
    return {
        "price": ref,
        "direction": direction,
        "move": move / PIP_SIZE,
        "otkat": abs(extreme - after[-1]["c"]) / PIP_SIZE,
    }


async def record_past_news() -> int:
    """Kalendardagi o‘tgan har bir muhim USD yangiligini tarixga o‘zi yozadi.

    CPI/NFP kabi turlarga kirmaganlari (FOMC bayonnomasi va h.k.) "OTHER" bo‘lib yoziladi.
    Narx shamlari BAR_DAYS kun saqlanadi, shuning uchun bot o‘chib turgan paytdagilar ham tiklanadi.
    """
    events, _ = await get_calendar()
    now = utc_now()
    slots: dict = {}
    for e in events:
        if e["cur"] == "USD" and e["impact"] == "high" and e["when"] + timedelta(minutes=REACTION_MIN + 1) <= now:
            slots.setdefault(e["when"], []).append(e)
    saved = 0
    for when, group in sorted(slots.items()):
        codes = sorted({c for e in group if (c := news_code_for(e["title"], e["cur"]))}) or ["OTHER"]
        title = " + ".join(e["title"] for e in group)[:200]
        day = when.astimezone(LOCAL_TZ).date()
        r, added = None, False
        for code in codes:
            async with aiosqlite.connect(DB_NAME) as db:
                cur = await db.execute(
                    "SELECT 1 FROM cpi_events WHERE news_code = ? AND event_date = ?", (code, day.isoformat())
                )
                if await cur.fetchone():
                    continue  # mavjud yozuv hech qachon o‘zgartirilmaydi
            r = r or await compute_reaction(when)
            if not r:
                continue
            await add_event(
                code, day.isoformat(), day.year, round(r["price"], 2), r["direction"],
                round(r["move"], 1), round(r["otkat"], 1), title if code == "OTHER" else "avto", keep_old=True,
            )
            saved += 1
            added = True
        if added:
            await notify_admins(
                f"📊 Tarixga yozildi: <b>{html.escape(title)}</b> ({day:%d.%m})\n"
                f"Oltin {REACTION_MIN} daqiqada {r['direction']} <b>{r['move']:.0f} pips</b> yurdi, otkat {r['otkat']:.0f} pips."
            )
    return saved


async def record_reactions() -> int:
    now = utc_now()
    ready = (now - timedelta(minutes=REACTION_MIN + 1)).strftime(TS_FMT)
    oldest = (now - timedelta(hours=24)).strftime(TS_FMT)
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT id, code, when_utc FROM news_schedule WHERE recorded = 0 AND when_utc <= ? AND when_utc > ?",
            (ready, oldest),
        )
        rows = await cur.fetchall()
    saved = 0
    for sid, code, when_s in rows:
        when = _parse_ts(when_s)
        r = await compute_reaction(when)
        state = 2
        if r:
            ld = when.astimezone(LOCAL_TZ).date()
            await add_event(
                code,
                ld.isoformat(),
                ld.year,
                round(r["price"], 2),
                r["direction"],
                round(r["move"], 1),
                round(r["otkat"], 1),
                "auto",
                keep_old=True,
            )
            state, saved = 1, saved + 1
        async with aiosqlite.connect(DB_NAME) as db:
            await db.execute("UPDATE news_schedule SET recorded = ? WHERE id = ?", (state, sid))
            await db.commit()
    return saved


# --------------------------------------------------------------------------
# O'tgan yillar tarixi: rasmiy e'lon sanalari + o'sha daqiqalardagi haqiqiy narx
# --------------------------------------------------------------------------
FRED_API_KEY = os.getenv("FRED_API_KEY", "").strip()
FRED_RELEASES = {"CPI": 10, "NFP": 50, "PPI": 46, "GDP": 53}
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BACKFILL_YEARS = 5
FRED_CALENDAR_URL = "https://fred.stlouisfed.org/releases/calendar"


def parse_fred_dates(page: str) -> list[str]:
    found = re.findall(r"(?:Monday|Tuesday|Wednesday|Thursday|Friday) ([A-Z][a-z]+ \d{2}, \d{4})", page)
    return [datetime.strptime(d, "%B %d, %Y").strftime("%Y-%m-%d") for d in found]


# Eski yillar: ALFRED ochiq sahifasidagi "vintage" (e'lon qilingan) sanalar, kalitsiz
ALFRED_URL = "https://alfred.stlouisfed.org/series/downloaddata"
ALFRED_SERIES = {"CPI": "CPIAUCSL", "NFP": "PAYEMS", "PPI": "PPIFIS", "GDP": "GDP"}


def parse_vintages(page: str, first: str, last: str) -> list[str]:
    """[first, last) oralig'idagi ish kunlari."""
    days = set(re.findall(r'value="(\d{4}-\d{2}-\d{2})"', page))
    return sorted(d for d in days if first <= d < last and datetime.strptime(d, "%Y-%m-%d").weekday() < 5)


def one_per_release(days: list[str]) -> list[str]:
    """Bir hafta ichida ikki sana bo'lsa (yillik qayta hisob, keyin e'lon), keyingisi qoladi."""
    days = sorted(set(days))
    d = [datetime.strptime(x, "%Y-%m-%d") for x in days]
    return [x for i, x in enumerate(days) if i + 1 == len(days) or (d[i + 1] - d[i]).days > 7]


def _release_time(day: str, code: str) -> datetime:
    hour, minute = (14, 0) if code == "FOMC" else (8, 30)
    d = datetime.strptime(day, "%Y-%m-%d")
    return d.replace(hour=hour, minute=minute, tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)


async def release_times() -> list[tuple[str, datetime]]:
    now = utc_now()
    first = now - timedelta(days=365 * BACKFILL_YEARS)
    out = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        try:
            async with session.get(FOMC_URL) as r:
                page = await r.text()
            for d in sorted(set(re.findall(r"monetary(\d{8})a1\.htm", page))):
                out.append(("FOMC", _release_time(f"{d[:4]}-{d[4:6]}-{d[6:]}", "FOMC")))
        except Exception:
            log.exception("FOMC sanalari olinmadi")
        for code, rid in FRED_RELEASES.items():
            try:
                if FRED_API_KEY:
                    params = {
                        "release_id": rid,
                        "api_key": FRED_API_KEY,
                        "file_type": "json",
                        "realtime_start": first.strftime("%Y-%m-%d"),
                        "realtime_end": "9999-12-31",
                        "limit": 10000,
                    }
                    async with session.get("https://api.stlouisfed.org/fred/release/dates", params=params) as r:
                        days = [x["date"] for x in (await r.json(content_type=None))["release_dates"]]
                else:
                    # Kalitsiz ochiq taqvim: FRED uni faqat 2025-yildan beri ko'rsatadi
                    params = {"rid": rid, "vs": first.strftime("%Y-%m-%d"), "ve": now.strftime("%Y-%m-%d")}
                    async with session.get(FRED_CALENDAR_URL, params=params) as r:
                        days = parse_fred_dates(await r.text())
                    async with session.get(ALFRED_URL, params={"seid": ALFRED_SERIES[code]}) as r:
                        days += parse_vintages(await r.text(), first.strftime("%Y-%m-%d"), "2025-01-01")
                days = one_per_release(days)
            except Exception as e:
                log.warning("FRED %s sanalari olinmadi: %s", code, type(e).__name__)
                continue
            if not days:
                log.warning("FRED %s taqvimida sana topilmadi", code)
            out += [(code, _release_time(d, code)) for d in days]
    done_before = now - timedelta(minutes=REACTION_MIN + 5)
    return sorted([x for x in out if first <= x[1] <= done_before], key=lambda x: x[1], reverse=True)


async def backfill_event(code: str, when: datetime) -> str:
    """Bitta e'lon: 'ok', 'empty' (manbada narx yo'q) yoki 'retry' (limit/xato)."""
    fmt = "%Y-%m-%d %H:%M:%S"
    params = {
        "symbol": PRICE_SYMBOL,
        "interval": "1min",
        "start_date": (when - timedelta(minutes=5)).strftime(fmt),
        "end_date": (when + timedelta(minutes=REACTION_MIN + 2)).strftime(fmt),
        "timezone": "UTC",
        "apikey": TWELVEDATA_API_KEY,
    }
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get("https://api.twelvedata.com/time_series", params=params) as r:
                data = await r.json(content_type=None)
    except Exception as e:
        log.warning("Tarix so'rovi xato: %s", type(e).__name__)
        return "retry"
    if "values" not in data:
        if data.get("code") in (400, 404) and "no data" in str(data.get("message", "")).lower():
            return "empty"
        log.warning("Tarix: Twelve Data javobi: %s", str(data.get("message", data))[:200])
        return "retry"
    result = reaction_of(parse_twelve(data, utc_now()), when)
    if not result or result["move"] <= 0:
        return "empty"
    day = when.astimezone(LOCAL_TZ).date()
    await add_event(
        code, day.isoformat(), day.year, round(result["price"], 2), result["direction"],
        round(result["move"], 1), round(result["otkat"], 1), "avto-tarix",
    )
    return "ok"


async def backfill_once(pause: float = 10.0) -> dict:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS backfill_done (code TEXT, at TEXT, state TEXT, PRIMARY KEY (code, at))")
        # 2025-08-22 stavka qarori emas edi (Fed strategiya bayonoti)
        await db.execute("DELETE FROM cpi_events WHERE news_code = 'FOMC' AND event_date = '2025-08-22' AND extra_info = 'avto-tarix'")
        await db.commit()
        done = set(await (await db.execute("SELECT code, at FROM backfill_done")).fetchall())
    todo = [(c, w) for c, w in await release_times() if (c, w.strftime(TS_FMT)) not in done]
    count, fails = {"ok": 0, "empty": 0}, 0
    for code, when in todo:
        if not backfill_day():
            break
        day = when.astimezone(LOCAL_TZ).date().isoformat()
        async with aiosqlite.connect(DB_NAME) as db:
            cur = await db.execute("SELECT 1 FROM cpi_events WHERE news_code = ? AND event_date = ?", (code, day))
            if await cur.fetchone():
                continue
        state = await backfill_event(code, when)
        if state == "retry":
            fails += 1
            if fails >= 3:
                break
        else:
            fails = 0
            count[state] += 1
            async with aiosqlite.connect(DB_NAME) as db:
                await db.execute("INSERT OR REPLACE INTO backfill_done VALUES (?, ?, ?)", (code, when.strftime(TS_FMT), state))
                await db.commit()
        await asyncio.sleep(pause)
    if todo:
        log.info("Tarix to'ldirish: %s ta navbatda edi, %s ta yozildi, %s tasida narx yo'q", len(todo), count["ok"], count["empty"])
    return count


def backfill_day() -> bool:
    """Faqat bozor kun bo'yi yopiq kunlarda: ish kunlari narx limiti jonli signalga kerak."""
    now = utc_now()
    return now.weekday() >= 5 or not market_open(now.replace(hour=12))


async def backfill_loop():
    if not TWELVEDATA_API_KEY:
        return
    while True:
        try:
            if backfill_day():
                count = await backfill_once()
                if count["ok"]:
                    await notify_admins(f"📊 Tarixga {count['ok']} ta haqiqiy yangilik yozuvi qo‘shildi.")
        except Exception:
            log.exception("Tarix to'ldirishda xato")
        await asyncio.sleep(3 * 3600)


async def engine_diagnosis() -> str:
    now = utc_now()
    notes = []
    if now.weekday() >= 5:
        notes.append("Hozir dam olish kuni: oltin bozori yopiq, avto-signal dushanba 07:00 UTC dan boshlanadi.")
    elif not (TRADE_START_UTC <= now.hour < TRADE_END_UTC):
        notes.append(f"Hozir savdo soati emas ({TRADE_START_UTC:02d}:00–{TRADE_END_UTC:02d}:00 UTC).")
    if not TWELVEDATA_API_KEY and not BARS:
        notes.append("Narx manbai yo‘q: Railway Variables'ga TWELVEDATA_API_KEY qo‘shing.")
    elif BARS and not bars_ok(BARS):
        notes.append("Narx shamlari hali yetarli emas (kamida 40 ta kerak).")
    if await signal_mode() == "paper":
        notes.append("Sinov rejimi: signallar faqat sizga keladi, obunachilarga emas (/mode live).")
    if await news_blackout():
        notes.append(f"Muhim USD yangiligi yaqin: ±{NEWS_BLACKOUT_MIN} daqiqa texnik signal berilmaydi.")
    if sum(x["status"] == "SL" for x in await count_today_auto()) >= MAX_SL_PER_DAY:
        notes.append(f"Bugun {MAX_SL_PER_DAY} ta SL bo‘ldi: ertagacha texnik signal to‘xtatildi.")
    if not notes:
        return "• Engine tayyor: signal shartlari kutilmoqda."
    return "• Nega signal yo‘q?\n" + "\n".join("   – " + n for n in notes)


# --------------------------------------------------------------------------
# Obuna (Start / Pro / VIP) va Referal
# --------------------------------------------------------------------------
_last_subs_tick = -1e9
REFERRAL_GOAL = 5
REFERRAL_BONUS_PLAN = 1


async def paywall_on() -> bool:
    return (await get_setting("paywall")) == "on"


async def plan_price(n: int) -> str:
    return (await get_setting(f"price_{n}")) or PLANS[n][2]


async def active_sub_plans() -> dict[int, int]:
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT user_id, plan FROM subscriptions WHERE expires_at > ?", (utc_now().strftime(TS_FMT),)
        )
        return {int(r[0]): int(r[1]) for r in await cur.fetchall()}


async def get_sub(uid: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM subscriptions WHERE user_id = ?", (uid,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def is_subscribed(uid: int) -> bool:
    return uid in await active_sub_plans()


async def can_see_signals(uid: int) -> bool:
    return (not await paywall_on()) or uid in ADMIN_IDS or await is_subscribed(uid)


async def broadcast_all_on() -> bool:
    val = await get_setting("broadcast_all", "on")
    return (val or "on").strip().lower() != "off"


async def get_recipients(kind: str, seq: int = 0) -> list[int]:
    subs = await get_subscribers()
    if await broadcast_all_on():
        return subs
    if kind not in PAID_KINDS or not await paywall_on():
        return subs
    plans = await active_sub_plans()
    out = []
    for uid in subs:
        if uid in ADMIN_IDS or plans.get(uid) in PLANS:
            out.append(uid)
    return out


async def activate_sub(uid: int, plan: int) -> datetime:
    now = utc_now()
    base = now
    existing = await get_sub(uid)
    if existing and _parse_ts(existing["expires_at"]) > now:
        base = _parse_ts(existing["expires_at"])
    new_exp = base + timedelta(days=PLANS[plan][1])
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT INTO subscriptions (user_id, plan, expires_at, remind) VALUES (?, ?, ?, 0)
            ON CONFLICT(user_id) DO UPDATE SET plan = excluded.plan, expires_at = excluded.expires_at, remind = 0
            """,
            (uid, plan, new_exp.strftime(TS_FMT)),
        )
        await db.commit()
    return new_exp


async def register_referral(referred_id: int, referrer_id: int) -> bool:
    if referrer_id <= 0 or referred_id == referrer_id:
        return False
    now_s = utc_now().strftime(TS_FMT)
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id, subscribed, created_at) VALUES (?, 1, ?)",
            (referrer_id, now_s[:16]),
        )
        cur = await db.execute("SELECT 1 FROM referrals WHERE referred_id = ?", (referred_id,))
        if await cur.fetchone():
            return False
        await db.execute(
            "INSERT INTO referrals (referred_id, referrer_id, verified, reward_claimed, created_at) VALUES (?, ?, 1, 0, ?)",
            (referred_id, referrer_id, now_s),
        )
        await db.commit()
    await maybe_grant_referral_bonus(referrer_id)
    return True


async def maybe_grant_referral_bonus(referrer_id: int) -> int:
    granted = 0
    while True:
        async with aiosqlite.connect(DB_NAME) as db:
            cur = await db.execute(
                "SELECT COUNT(*) FROM referrals WHERE referrer_id = ? AND verified = 1 AND reward_claimed = 0",
                (referrer_id,),
            )
            cnt = int((await cur.fetchone())[0] or 0)
            if cnt < REFERRAL_GOAL:
                break
            await db.execute(
                """
                UPDATE referrals SET reward_claimed = 1
                WHERE referred_id IN (
                    SELECT referred_id FROM referrals
                    WHERE referrer_id = ? AND verified = 1 AND reward_claimed = 0
                    ORDER BY created_at ASC LIMIT ?
                )
                """,
                (referrer_id, REFERRAL_GOAL),
            )
            await db.commit()
        exp = await activate_sub(referrer_id, REFERRAL_BONUS_PLAN)
        granted += 1
        try:
            await bot.send_message(
                referrer_id,
                f"🎉 {REFERRAL_GOAL} ta do‘stingiz tasdiqlandi! Sizga bonus <b>+1 oy Start</b> obunasi berildi ({_fmt_exp(exp.strftime(TS_FMT))} gacha).",
                parse_mode="HTML",
            )
        except Exception:
            pass
    return granted


async def referral_stats(uid: int) -> dict:
    uname = await get_bot_username()
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM referrals WHERE referrer_id = ? AND verified = 1 AND reward_claimed = 0",
            (uid,),
        )
        pending = int((await cur.fetchone())[0] or 0)
        cur = await db.execute(
            "SELECT COUNT(*) FROM referrals WHERE referrer_id = ? AND reward_claimed = 1",
            (uid,),
        )
        claimed_rows = int((await cur.fetchone())[0] or 0)
    return {
        "link": f"https://t.me/{uname}?start=ref_{uid}",
        "verified": pending,
        "goal": REFERRAL_GOAL,
        "left": max(REFERRAL_GOAL - pending, 0),
        "bonuses": claimed_rows // REFERRAL_GOAL,
    }


async def referral_text(uid: int) -> str:
    r = await referral_stats(uid)
    return (
        "👥 <b>Referal dasturi</b>\n\n"
        f"• Har <b>{r['goal']} ta</b> tasdiqlangan do‘st = <b>+1 oy Start</b> obuna\n"
        f"• Joriy navbatda: <b>{r['verified']} / {r['goal']}</b> (qoldi: {r['left']} ta)\n"
        f"• Olingan bonus: <b>{r['bonuses']} oy</b>\n\n"
        f"🔗 Havolangiz:\n<code>{html.escape(r['link'])}</code>"
    )


def referral_kb(uid: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="💎 Obuna menyusi", callback_data="ref:plans")],
    ]
    if WEBAPP_URL:
        rows.append(
            [InlineKeyboardButton(text="🌐 Mini ilovada ochish", web_app=WebAppInfo(url=WEBAPP_URL + "?tab=referral"))]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _fmt_exp(ts: str) -> str:
    return _parse_ts(ts).astimezone(LOCAL_TZ).strftime("%d.%m.%Y %H:%M")


async def sub_status_line(uid: int) -> str:
    sub = await get_sub(uid)
    if sub and _parse_ts(sub["expires_at"]) > utc_now():
        return f"✅ Obunangiz faol: <b>{PLANS[sub['plan']][0]}</b>, {_fmt_exp(sub['expires_at'])} gacha."
    if sub:
        return f"⌛ Obuna muddati tugagan ({_fmt_exp(sub['expires_at'])})."
    return "Hozircha obunangiz yo‘q."


async def plans_text(uid: int) -> str:
    lines = [
        "💎 <b>Signal obunasi</b>",
        "",
        "Obunachilar shu bot ichida avtomatik signallarni (kirish zonasi, SL, TP), kirishdan oldingi ogohlantirishni, "
        "news signalni va natija xabarlarini (TP olindi, bez ubitka, SL) oladi.",
        "",
    ]
    for n, (name, days, _price, cap) in PLANS.items():
        lines.append(
            f"{PLAN_ICON[n]} <b>{name}</b> — {days // 30} oy — {html.escape(await plan_price(n))} · kuniga {cap} tagacha signal"
        )
    lines += ["", "📰 News signallar hamma tarifda bor.", "", await sub_status_line(uid)]
    if not await paywall_on():
        lines.append("ℹ️ Hozircha signallar hamma uchun ochiq.")
    if WEBAPP_URL:
        lines.append("🌐 Qulayroq: mini ilovani oching (tariflar, to‘lov, tarix).")
    return "\n".join(lines)


def plans_kb() -> InlineKeyboardMarkup:
    rows = []
    if WEBAPP_URL:
        rows.append([InlineKeyboardButton(text="🌐 Mini ilovada ochish", web_app=WebAppInfo(url=WEBAPP_URL + "?tab=plans"))])
    rows.append([InlineKeyboardButton(text=f"{PLAN_ICON[n]} {PLANS[n][0]}", callback_data=f"sub:buy:{n}") for n in PLANS])
    rows.append([InlineKeyboardButton(text=REF_LABEL, callback_data="ref:open")])
    rows.append([InlineKeyboardButton(text=SUPPORT_LABEL, url=f"https://t.me/{ADMIN_USERNAME}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def pay_kb(pid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"pay:ok:{pid}"),
                InlineKeyboardButton(text="❌ Rad etish", callback_data=f"pay:no:{pid}"),
            ]
        ]
    )


@dp.message(F.text.in_([SUB_LABEL, "Obuna"]))
async def sub_menu(message: Message):
    await send_safe_html(message, await plans_text(message.from_user.id), reply_markup=plans_kb())


@dp.message(F.text.in_([REF_LABEL, "Referal"]))
@dp.message(Command("ref"))
async def cmd_ref(message: Message):
    uid = message.from_user.id
    await send_safe_html(message, await referral_text(uid), reply_markup=referral_kb(uid))


@dp.callback_query(F.data.startswith("ref:"))
async def ref_cb(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    act = callback.data.split(":", 1)[1]
    uid = callback.from_user.id
    if act == "open":
        await edit_or_send(callback.message, await referral_text(uid), referral_kb(uid))
    elif act == "plans":
        await edit_or_send(callback.message, await plans_text(uid), plans_kb())


@dp.message(Command("mysub"))
async def cmd_mysub(message: Message):
    await send_safe_html(message, await sub_status_line(message.from_user.id), reply_markup=plans_kb())


@dp.callback_query(F.data.startswith("sub:buy:"))
async def sub_buy(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    try:
        n = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        return
    if n not in PLANS:
        return
    uid = callback.from_user.id
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM payments WHERE user_id = ? AND status = 'wait'", (uid,))
        await db.execute(
            "INSERT INTO payments (user_id, plan, status, created_at) VALUES (?, ?, 'wait', ?)",
            (uid, n, utc_now().strftime(TS_FMT)),
        )
        await db.commit()
    info = await pay_info_text()
    name, days, _p, cap = PLANS[n]
    await send_safe_html(
        callback.message,
        f"{PLAN_ICON[n]} <b>{name}</b> — {days // 30} oy — {html.escape(await plan_price(n))}\n\n"
        f"💳 <b>To‘lov:</b>\n{html.escape(info)}\n\n"
        "To‘lovdan keyin <b>chek skrinshotini</b> shu yerga rasm qilib yuboring. Admin tasdiqlagach obuna faollashadi.",
    )


@dp.message(F.photo)
async def payment_photo(message: Message):
    uid = message.from_user.id
    # Adminga murojaat rasmi va adminning rasmli javobi support_handlers'ga o‘tsin
    # admin to'lov qilmaydi: uning yuborgan rasmi (masalan, kanal signali) chek emas
    if is_support_waiting(uid) or uid in ADMIN_IDS:
        raise SkipHandler
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM payments WHERE user_id = ? AND status = 'wait' ORDER BY id DESC LIMIT 1", (uid,)
        )
        pay = await cur.fetchone()
        if pay:
            file_id = message.photo[-1].file_id
            await db.execute("UPDATE payments SET status = 'review', file_id = ? WHERE id = ?", (file_id, pay["id"]))
            await db.commit()
    if not pay:
        await send_safe_html(message, "Rasm olindi, lekin to‘lov tanlanmagan. Avval 💎 Obuna bo‘limidan tarifni tanlang.")
        return
    if not ADMIN_IDS:
        await send_safe_html(message, "⚠️ Admin sozlanmagan, to‘lovni tekshirib bo‘lmaydi.")
        return
    name, days, _p, _c = PLANS[pay["plan"]]
    who = getattr(message.from_user, "full_name", "") or str(uid)
    uname = getattr(message.from_user, "username", None)
    caption = (
        f"💳 <b>To‘lov cheki #{pay['id']}</b>\n"
        f"Foydalanuvchi: {html.escape(who)}{(' @' + html.escape(uname)) if uname else ''} (ID <code>{uid}</code>)\n"
        f"Tarif: <b>{name}</b> ({days // 30} oy) — {html.escape(await plan_price(pay['plan']))}"
    )
    for admin in ADMIN_IDS:
        try:
            await bot.send_photo(admin, file_id, caption=caption, parse_mode="HTML", reply_markup=pay_kb(pay["id"]))
        except Exception:
            log.exception("Chek adminga yuborilmadi: %s", admin)
    await send_safe_html(message, "✅ Chek qabul qilindi. Admin tekshirgach obunangiz faollashadi, sizga xabar keladi.")


@dp.callback_query(F.data.startswith("pay:"))
async def pay_decision(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Faqat admin.", show_alert=True)
        return
    await callback.answer()
    try:
        _, action, pid = callback.data.split(":")
        pid = int(pid)
    except ValueError:
        return
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM payments WHERE id = ?", (pid,))
        pay = await cur.fetchone()
    if not pay or pay["status"] != "review":
        if callback.message:
            await callback.message.answer("Bu to‘lov allaqachon ko‘rib chiqilgan yoki topilmadi.")
        return
    uid, plan = pay["user_id"], pay["plan"]
    if action == "ok":
        exp = await activate_sub(uid, plan)
        status, note, user_msg = (
            "ok",
            f"✅ #{pid} tasdiqlandi, {_fmt_exp(exp.strftime(TS_FMT))} gacha.",
            f"✅ To‘lov tasdiqlandi! <b>{PLANS[plan][0]}</b> obunangiz {_fmt_exp(exp.strftime(TS_FMT))} gacha faol. "
            "Signallar avtomatik keladi.",
        )
    else:
        status, note, user_msg = (
            "no",
            f"❌ #{pid} rad etildi.",
            "❌ To‘lov tasdiqlanmadi. Chek aniq ko‘rinishini tekshirib, qayta yuboring yoki admin bilan bog‘laning.",
        )
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE payments SET status = ? WHERE id = ?", (status, pid))
        await db.commit()
    try:
        await bot.send_message(uid, user_msg, parse_mode="HTML")
    except Exception:
        note += " (foydalanuvchiga xabar yuborilmadi)"
    if callback.message:
        await callback.message.answer(note)


async def subs_tick():
    global _last_subs_tick
    if time.monotonic() - _last_subs_tick < 3600:
        return
    _last_subs_tick = time.monotonic()
    now = utc_now()
    now_s, soon = now.strftime(TS_FMT), (now + timedelta(days=3)).strftime(TS_FMT)
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("SELECT user_id, expires_at, remind FROM subscriptions")
        rows = await cur.fetchall()
    for uid, exp, remind in rows:
        msg, new = None, remind
        if exp <= now_s and remind < 2:
            msg, new = "⌛ Obuna muddatingiz tugadi. Davom ettirish uchun 💎 Obuna bo‘limiga kiring.", 2
        elif now_s < exp <= soon and remind < 1:
            msg, new = (
                f"⏰ Obunangiz {_fmt_exp(exp)} da tugaydi. Uzluksiz signal olish uchun 💎 Obuna bo‘limidan yangilang.",
                1,
            )
        if msg:
            try:
                await bot.send_message(uid, msg)
            except Exception:
                pass
            async with aiosqlite.connect(DB_NAME) as db:
                await db.execute("UPDATE subscriptions SET remind = ? WHERE user_id = ?", (new, uid))
                await db.commit()


async def _admin_only(message: Message) -> bool:
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return False
    return True


@dp.message(Command("setprice"))
async def cmd_setprice(message: Message):
    if not await _admin_only(message):
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit() or int(parts[1]) not in PLANS:
        await send_safe_html(message, "Foydalanish: <code>/setprice 1 $14</code> (1=Start, 2=Pro, 3=VIP)")
        return
    await set_setting(f"price_{parts[1]}", parts[2].strip()[:40])
    await send_safe_html(message, f"✅ {PLANS[int(parts[1])][0]} narxi: {html.escape(parts[2].strip()[:40])}")


@dp.message(Command("setpay"))
async def cmd_setpay(message: Message):
    if not await _admin_only(message):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await send_safe_html(message, "Foydalanish: <code>/setpay Karta: 8600 ... Ism Familiya</code>")
        return
    await set_setting("pay_info", parts[1].strip()[:500])
    await send_safe_html(message, "✅ To‘lov rekvizitlari saqlandi.")


@dp.message(Command("paywall"))
async def cmd_paywall(message: Message):
    if not await _admin_only(message):
        return
    parts = (message.text or "").split()
    if len(parts) > 1:
        if parts[1].lower() not in ("on", "off"):
            await send_safe_html(message, "Foydalanish: <code>/paywall on</code> yoki <code>/paywall off</code>")
            return
        await set_setting("paywall", parts[1].lower())
    on = await paywall_on()
    await send_safe_html(
        message,
        "🔒 <b>Obuna majburiy</b>: signallar faqat faol obunachilarga boradi."
        if on
        else "🔓 <b>Obuna majburiy emas</b>: signallar hamma obunachiga boradi.",
    )


@dp.message(Command("grant"))
async def cmd_grant(message: Message):
    if not await _admin_only(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit() or int(parts[2]) not in PLANS:
        await send_safe_html(message, "Foydalanish: <code>/grant 123456789 2</code> (ID, tarif: 1=Start, 2=Pro, 3=VIP)")
        return
    uid, plan = int(parts[1]), int(parts[2])
    exp = await activate_sub(uid, plan)
    try:
        await bot.send_message(
            uid, f"✅ Sizga <b>{PLANS[plan][0]}</b> obunasi berildi: {_fmt_exp(exp.strftime(TS_FMT))} gacha.", parse_mode="HTML"
        )
    except Exception:
        pass
    await send_safe_html(message, f"✅ {uid}: {PLANS[plan][0]}, {_fmt_exp(exp.strftime(TS_FMT))} gacha.")


@dp.message(Command("revoke"))
async def cmd_revoke(message: Message):
    if not await _admin_only(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await send_safe_html(message, "Foydalanish: <code>/revoke 123456789</code>")
        return
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("DELETE FROM subscriptions WHERE user_id = ?", (int(parts[1]),))
        await db.commit()
    await send_safe_html(message, "🗑 Obuna bekor qilindi." if cur.rowcount else "Bu foydalanuvchining obunasi yo‘q.")


@dp.message(Command("subs"))
async def cmd_subs(message: Message):
    if not await _admin_only(message):
        return
    plans = await active_sub_plans()
    soon = (utc_now() + timedelta(days=7)).strftime(TS_FMT)
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE expires_at > ? AND expires_at <= ?",
            (utc_now().strftime(TS_FMT), soon),
        )
        expiring = int((await cur.fetchone())[0])
        cur = await db.execute("SELECT COUNT(*) FROM payments WHERE status = 'review'")
        pending = int((await cur.fetchone())[0])
    by_plan = {n: sum(1 for p in plans.values() if p == n) for n in PLANS}
    lines = [
        "💎 <b>Obunachilar</b>",
        f"• Majburiy obuna: <b>{'YOQILGAN' if await paywall_on() else 'o‘chiq'}</b>",
        f"• Faol obunalar: <b>{len(plans)}</b> (" + ", ".join(f"{PLANS[n][0]}: {c}" for n, c in by_plan.items()) + ")",
        f"• 7 kun ichida tugaydi: {expiring}",
        f"• Tekshirilmagan cheklar: {pending}",
    ]
    for n in PLANS:
        lines.append(f"• {PLANS[n][0]} narxi: {html.escape(await plan_price(n))}")
    await send_safe_html(message, "\n".join(lines))


async def admin_menu_text() -> str:
    all_on = await broadcast_all_on()
    mode = await signal_mode()
    pw = await paywall_on()
    subs_n = len(await get_subscribers())
    active_n = len(await active_sub_plans())
    return (
        "🛠 <b>Admin menyusi</b>\n\n"
        f"• Barchaga signal: <b>{'🟢 YONIQ' if all_on else '🔴 O‘CHIQ'}</b>\n"
        f"• Signal rejimi: <b>{'🟢 JONLI' if mode == 'live' else '🧪 SINOV'}</b>\n"
        f"• Obuna filtri (paywall): <b>{'🔒 YONIQ' if pw else '🔓 O‘CHIQ'}</b>\n"
        f"• Jami obunachi: <b>{subs_n}</b> | Faol tarif: <b>{active_n}</b>"
    )


async def users_stats_text() -> str:
    """Admin uchun: nechta odam, qaysi tarifda, qaysi robotni olgan."""
    now = utc_now()
    async with aiosqlite.connect(DB_NAME) as db:
        async def one(sql: str, args: tuple = ()) -> int:
            return (await (await db.execute(sql, args)).fetchone())[0] or 0

        async def pairs(sql: str, args: tuple = ()) -> dict:
            return {r[0]: r[1] for r in await (await db.execute(sql, args)).fetchall()}

        admins = tuple(ADMIN_IDS) or (0,)
        no_admin = f"user_id NOT IN ({','.join('?' * len(admins))})"
        total = await one(f"SELECT COUNT(*) FROM users WHERE {no_admin}", admins)
        active = await one(f"SELECT COUNT(*) FROM users WHERE subscribed = 1 AND {no_admin}", admins)
        blocked = await one(f"SELECT COUNT(*) FROM users WHERE blocked = 1 AND {no_admin}", admins)
        today = await one(f"SELECT COUNT(*) FROM users WHERE created_at >= ? AND {no_admin}",
                          (now.strftime("%Y-%m-%d"), *admins))
        week = await one(f"SELECT COUNT(*) FROM users WHERE created_at >= ? AND {no_admin}",
                         ((now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M"), *admins))
        plans = await pairs(f"SELECT plan, COUNT(*) FROM subscriptions WHERE expires_at > ? AND {no_admin} GROUP BY plan",
                            (now.strftime(TS_FMT), *admins))
        expired = await one(f"SELECT COUNT(*) FROM subscriptions WHERE expires_at <= ? AND {no_admin}",
                            (now.strftime(TS_FMT), *admins))
        pc = await pairs(f"SELECT broker, COUNT(*) FROM mt5_accounts WHERE status = 'approved' AND {no_admin} GROUP BY broker", admins)
        pc_wait = await one(f"SELECT COUNT(*) FROM mt5_accounts WHERE status = 'pending' AND {no_admin}", admins)
        files = await pairs(f"SELECT platform, COUNT(DISTINCT user_id) FROM robot_downloads WHERE {no_admin} GROUP BY platform", admins)
        cloud = await one(f"SELECT COUNT(*) FROM mt5_cloud WHERE status = 'on' AND {no_admin}", admins)
        scalp = await one(f"SELECT COUNT(*) FROM mt5_scalp WHERE status = 'on' AND {no_admin}", admins)
        razgon = await one(f"SELECT COUNT(*) FROM mt5_razgon WHERE status = 'on' AND {no_admin}", admins)
        ote = await one(f"SELECT COUNT(*) FROM mt5_ote WHERE status = 'on' AND {no_admin}", admins)

    paid = sum(plans.values())
    tariffs = "\n".join(f"{PLAN_ICON[n]} {PLANS[n][0]}: <b>{plans.get(n, 0)}</b>" for n in PLANS)
    brokers = ", ".join(f"{html.escape(str(k))} {v}" for k, v in pc.items())
    return (
        "📊 <b>Foydalanuvchilar statistikasi</b> (adminlarsiz)\n\n"
        f"Botga qo‘shilgan: <b>{total}</b> (bugun {today}, 7 kunda {week})\n"
        f"Signal yoqilgan: <b>{active}</b> · botni bloklagan: <b>{blocked}</b>\n\n"
        f"<b>Tariflar (faol)</b>\n{tariffs}\nJami pulli: <b>{paid}</b> · tarifsiz: <b>{max(total - paid, 0)}</b> · "
        f"muddati tugagan: <b>{expired}</b>\n\n"
        "<b>Robotlar</b>\n"
        f"🤖 AURUM kompyuter roboti, tasdiqlangan hisob: <b>{sum(pc.values())}</b>"
        + (f" ({brokers})" if brokers else "") + f" · kutilayotgan: {pc_wait}\n"
        f"📥 Fayl yuklab olgan: MT5 <b>{files.get('mt5', 0)}</b>, MT4 <b>{files.get('mt4', 0)}</b> (bugundan sanaladi)\n"
        f"📱 AURUM telefondan ulangan: <b>{cloud}</b>\n"
        f"⚡ VOLT ulangan: <b>{scalp}</b>\n"
        f"🔥 NITRO ulangan: <b>{razgon}</b>\n"
        f"🎯 OTE ulangan: <b>{ote}</b>"
    )


async def admin_menu_kb() -> InlineKeyboardMarkup:
    all_on = await broadcast_all_on()
    mode = await signal_mode()
    pw = await paywall_on()
    all_btn = "🔴 Barchaga signalni o‘chirish" if all_on else "🟢 Barchaga signalni yoqish"
    mode_btn = "🧪 Sinov rejimiga o‘tish" if mode == "live" else "🟢 Jonli rejimga o‘tish"
    pw_btn = "🔓 Obuna filtrini o‘chirish" if pw else "🔒 Obuna filtrini yoqish"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=all_btn, callback_data="adm:toggle_all")],
            [InlineKeyboardButton(text=mode_btn, callback_data="adm:toggle_mode")],
            [InlineKeyboardButton(text=pw_btn, callback_data="adm:toggle_paywall")],
            [InlineKeyboardButton(text="📐 Grafik tahlili", callback_data="adm:tahlil")],
            [InlineKeyboardButton(text="📊 Foydalanuvchilar statistikasi", callback_data="adm:users")],
            [InlineKeyboardButton(text="💬 Mijoz suhbatlari", callback_data="adm:chats")],
            [
                InlineKeyboardButton(text="🔎 Kanallar: 1 hafta", callback_data="adm:ch7"),
                InlineKeyboardButton(text="🔎 Kanallar: 1 oy", callback_data="adm:ch30"),
            ],
            [InlineKeyboardButton(text="🔐 Tekshirgichga ruxsat", callback_data="adm:access")],
            [InlineKeyboardButton(text="🔄 Yangilash", callback_data="adm:refresh")],
        ]
    )


@dp.message(Command("admin"))
@dp.message(F.text.in_(["Admin menyu", "🛠 Admin menyu"]))
async def cmd_admin(message: Message):
    if not await _admin_only(message):
        return
    await send_safe_html(message, await admin_menu_text(), reply_markup=await admin_menu_kb())


@dp.callback_query(F.data.startswith("adm:"))
async def admin_menu_cb(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Faqat admin.", show_alert=True)
        return
    action = callback.data.split(":", 1)[1]
    if action == "tahlil":
        await callback.answer()
        if callback.message:
            await send_analysis(callback.message)
        return
    if action in ("users", "ch7", "ch30", "access", "chats"):
        await callback.answer()
        if callback.message:
            if action == "users":
                text = await users_stats_text()
            elif action == "access":
                text = await access_text()
            elif action == "chats":
                text = await robot_chat.report(DB_NAME, _chat_ai)
            else:
                text = await channels.report(DB_NAME, int(action[2:]), utc_now().replace(tzinfo=None))
            await send_safe_html(callback.message, text)
        return
    if action == "toggle_all":
        new_val = "off" if await broadcast_all_on() else "on"
        await set_setting("broadcast_all", new_val)
        await callback.answer("Barchaga signal O‘CHIRILDI" if new_val == "off" else "Barchaga signal YOQILDI")
    elif action == "toggle_mode":
        new_val = "paper" if await signal_mode() == "live" else "live"
        await set_setting("mode", new_val)
        await callback.answer("Sinov rejimi yoqildi" if new_val == "paper" else "Jonli rejim yoqildi")
    elif action == "toggle_paywall":
        new_val = "off" if await paywall_on() else "on"
        await set_setting("paywall", new_val)
        await callback.answer("Obuna filtri O‘CHIRILDI" if new_val == "off" else "Obuna filtri YOQILDI")
    else:
        await callback.answer("Yangilandi")
    if callback.message:
        await edit_or_send(callback.message, await admin_menu_text(), await admin_menu_kb())


# --------------------------------------------------------------------------
# Mini ilova
# --------------------------------------------------------------------------
MINIAPP_HTML = r'''<!doctype html>
<html lang="uz">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>XAU/USD Signal</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{--bg:#0a0a0c;--card:#141519;--line:#24262d;--text:#f3f4f6;--mute:#8b909c;--green:#34d27b;--red:#f0605d;--gold:#f5c542}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
button{font-family:inherit}
html,body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
body{padding-bottom:calc(84px + env(safe-area-inset-bottom))}
header{padding:20px 18px 4px}
h1{margin:0;font-size:27px;letter-spacing:-.3px}
h2{margin:6px 0 4px;font-size:22px}
.mute{color:var(--mute)}
.small{font-size:13px}
.card{background:var(--card);border:1px solid var(--line);border-radius:22px;padding:16px;margin:12px 14px}
.hero{background:linear-gradient(160deg,#1b1c22 0%,#0f1014 60%);position:relative;overflow:hidden}
.hero:after{content:"";position:absolute;right:-40px;top:-40px;width:150px;height:150px;border-radius:50%;background:radial-gradient(circle,rgba(245,197,66,.25),transparent 70%)}
.tag{display:inline-block;background:#e9eaee;color:#111;font-weight:600;font-size:12px;border-radius:999px;padding:4px 10px}
.ok{border-color:#1f5a3a;background:#0f1d15}
.row{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.pn{font-size:20px;font-weight:700}
.price{font-size:24px;font-weight:700;color:var(--gold);white-space:nowrap}
ul{margin:12px 0 0;padding-left:18px;color:#cfd2da}
li{margin:3px 0}
.btn{width:100%;margin-top:14px;padding:14px;border-radius:16px;border:0;background:#fff;color:#000;font-weight:700;font-size:16px}
.btn.ghost{background:transparent;border:1px solid var(--line);color:var(--text)}
pre{white-space:pre-wrap;word-break:break-word;background:#0c0d10;border:1px solid var(--line);border-radius:14px;padding:12px;margin:10px 0;font:14px/1.4 ui-monospace,Menlo,Consolas,monospace}
.chips{display:flex;gap:8px;overflow-x:auto;padding:8px 14px 2px;scrollbar-width:none}
.chips::-webkit-scrollbar{display:none}
.chip{flex:none;padding:8px 14px;border-radius:999px;background:var(--card);border:1px solid var(--line);color:var(--mute);font:inherit;font-size:14px}
.chip.on{background:#fff;color:#000;border-color:#fff;font-weight:600}
.seg{display:flex;gap:8px;padding:8px 14px 0}
.seg .chip{flex:1;text-align:center}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px;padding:10px 14px 0}
.stat{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:12px}
.stat b{display:block;font-size:21px;margin-top:2px}
.r1{display:flex;justify-content:space-between;gap:8px}
.up{color:var(--green);font-weight:700}
.dn{color:var(--red);font-weight:700}
.item{padding:12px 14px;margin:8px 14px}
nav{position:fixed;left:0;right:0;bottom:0;display:flex;background:rgba(13,14,17,.94);border-top:1px solid var(--line);padding:8px 6px calc(8px + env(safe-area-inset-bottom));backdrop-filter:blur(12px)}
nav button{flex:1;background:none;border:0;color:var(--mute);font:inherit;font-size:11px;display:flex;flex-direction:column;align-items:center;gap:3px;padding:4px}
nav button.on{color:var(--text)}
nav .ico{font-size:22px}
/* treyder terminali */
:root{--bg:#04090a;--card:#071011;--line:#16302a;--text:#e6f4ee;--mute:#6f8f85;--green:#00e08a;--red:#ff5d5d;--gold:#00e08a}
html,body{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;font-size:14px}
header{padding:16px 14px 10px;border-bottom:1px solid var(--line)}
h1{font-size:20px;letter-spacing:0}h1:before{content:"> ";color:var(--green)}
h2{font-size:18px}
.card,.stat,pre{border-radius:6px;background:var(--card)}
.card{margin:10px 12px;padding:14px}
.hero{background:var(--card)}.hero:after{display:none}
.tag,.chip,.btn{border-radius:4px}
.tag{background:var(--green);color:#001a10}
.pn{font-size:18px}
.btn{background:var(--green);color:#001a10;text-transform:uppercase;font-size:14px;letter-spacing:.5px}
.btn.ghost{background:transparent;border:1px solid #1f4a3d;color:var(--text)}
input,select{border-radius:4px!important;font-family:inherit!important;background:#020606!important}
.chip{background:transparent}.chip.on{background:var(--green);border-color:var(--green);color:#001a10}
ul{color:#bcd5cc}
nav{background:rgba(4,9,10,.95)}nav button.on{color:var(--green)}
nav svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
#view.in>*{animation:rise .35s ease both}
#view.in>*:nth-child(2){animation-delay:.05s}#view.in>*:nth-child(3){animation-delay:.1s}#view.in>*:nth-child(4){animation-delay:.15s}
@keyframes rise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
@keyframes blink{50%{opacity:.2}}
@media (prefers-reduced-motion:reduce){*{animation:none!important}}
.dot{display:inline-block;width:7px;height:7px;background:var(--green);margin-right:6px;animation:blink 1.2s infinite}
.dot.off{background:var(--mute);animation:none}
.ticker{background:#000;border-bottom:1px solid var(--line);padding-bottom:10px}
.quote{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:10px 12px 0}
.quote div{display:flex;flex-direction:column;font-size:11px;color:#c8ccd2;line-height:1.5}
.quote div b{color:#4da3ff;font-size:13px}
.quote strong{background:#1668d6;color:#fff;border-radius:4px;padding:8px 12px;font-size:24px;font-variant-numeric:tabular-nums}
.ticker .tfs,.ticker #ohlc,.ticker .lvls,.ticker .sigbox{margin-left:12px;margin-right:12px}
.ticker>.btn{margin:10px 12px 0;width:calc(100% - 24px)}
body.term header{display:none}
.chart{display:block;margin-top:6px;font-size:10px}
#tvbox{overflow:hidden;height:64vh;min-height:380px;margin-top:8px}
.ruler{position:absolute;left:6px;top:8px;padding:5px 8px;border:1px solid #2a4796;border-radius:9px;background:rgba(6,11,36,.85);font-size:11px;line-height:1.45;min-width:104px;touch-action:none;cursor:move}.lots{display:flex;align-items:center;justify-content:space-between;gap:6px;margin:0;pointer-events:auto;touch-action:manipulation}.lots button{width:28px;height:26px;padding:0;border:1px solid #2a4796;border-radius:8px;background:#0d1a45;color:#fff;font-size:17px;line-height:1}.ruler .lots+div{margin-top:4px}.ruler div{display:flex;justify-content:space-between;gap:10px}#chartwrap{position:relative;-webkit-user-select:none;user-select:none}
#axis{position:absolute;top:0;bottom:0;right:0;touch-action:none;cursor:ns-resize;-webkit-touch-callout:none}
#chartbox{touch-action:none;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none}#chartbox *{pointer-events:none}#chartbox .ruler,#chartbox .ruler *,#chartbox .lots,#chartbox .lots *{pointer-events:auto}
.tfs{display:flex;gap:6px;margin-top:10px}.tfs .grow{flex:1}.tfs .chip{padding:4px 11px;font:inherit;font-size:12px}
.chart .lv{paint-order:stroke;stroke:#04090a;stroke-width:3px}
.lvls{margin-top:10px;font-size:12px;line-height:1.5}
.grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
.grid3>div{border:1px solid var(--line);border-radius:4px;padding:5px 7px}.grid3 span{display:block;font-size:10px}
.ticker .grid3 b{display:block;font-size:14px}
.sigbox{border-top:1px solid var(--line);margin-top:10px;padding-top:10px;line-height:1.7}
.ticker .sigbox b{display:inline;font-size:18px}
#ohlc{font-size:11px;margin-top:8px;white-space:pre}.tasdiq{display:inline-block;margin:8px 12px 0;padding:4px 12px;border-radius:999px;border:1px solid currentColor;font-weight:700;font-size:13px}
table{width:100%;border-collapse:collapse}
.bots td{padding:13px 0;border-top:1px solid var(--line)}
.bots td:last-child{text-align:right}
.bots tr{cursor:pointer}
.duo{display:flex;gap:8px;margin:14px 12px;align-items:center}
.pic{flex:1;min-width:0;height:206px;display:flex;flex-direction:column;padding:5px;border:2px solid var(--bc);border-radius:20px;background:#0a1234;box-shadow:0 0 14px var(--bc);cursor:pointer}
.pic.mid{flex:1.18;height:244px;box-shadow:0 0 22px rgba(0,0,0,.8)}
.pic span{display:block;flex:1;min-height:0;border-radius:11px;overflow:hidden}
.pic img,.big img{width:100%;height:100%;display:block;object-fit:cover;object-position:50% 0}
.pic b{display:block;text-align:center;padding:8px 0 4px;font-size:15px;letter-spacing:.5px;color:#fff}
.big{height:380px;margin:10px 12px;border:1px solid var(--line);border-radius:6px;overflow:hidden}
.ava{display:block;width:60px;height:60px;border:1px solid var(--line);border-radius:6px;overflow:hidden}
.ava img{width:100%;height:100%;display:block;object-fit:cover;object-position:50% 0;transform:scale(1.5);transform-origin:50% 22%}
.big{position:relative}
.big .st{position:absolute;left:10px;right:10px;bottom:10px;padding:9px 12px;border:1px solid var(--bc);border-radius:10px;background:rgba(6,8,12,.86);font-size:12px;letter-spacing:.3px;color:#fff}
.big.live{border-color:var(--bc);box-shadow:0 0 18px var(--bc)}
.big .eq{position:absolute;top:0;bottom:56px;width:34px;display:flex;flex-direction:column;justify-content:flex-end;gap:5px;padding:8px}
.big .eq.l{left:0}.big .eq.r{right:0;align-items:flex-end}
.big .eq i{height:4px;border-radius:2px;background:var(--bc);width:8px;opacity:.35}
.big.live .eq i{animation:eq 1.2s ease-in-out infinite alternate}
@keyframes eq{to{width:22px;opacity:1}}
@media (prefers-reduced-motion:reduce){.big.live .eq i{animation:none}}
:root{--bg:#040818;--card:#0a1234;--line:#1d3170;--text:#eef3ff;--mute:#8d9ccf;--green:#3be477;--red:#ff5d6c;--gold:#ffd23f}
body{background:radial-gradient(120% 60% at 50% 0,#0d1a4d 0,#040818 62%) fixed #040818;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.card,.stat,pre{border-radius:18px}.btn{border-radius:14px}.chip{border-radius:999px}
nav{background:rgba(6,11,36,.96);border-top:1px solid #2b4bb0;align-items:flex-end}
nav button.mid{position:relative;flex:1.3;color:#cfe0ff;font-weight:800;letter-spacing:1px}
nav button.mid i{display:block;width:62px;height:62px;margin-top:-34px;border-radius:20px;border:2px solid #38bdf8;background:#0d1a4d url(/video/volt.jpg) 50% 8%/150%;box-shadow:0 0 18px rgba(56,189,248,.75)}
.stage{position:relative;height:390px;margin:10px 12px;border:3px solid var(--bc);border-radius:28px;overflow:hidden;background:radial-gradient(90% 70% at 50% 35%,var(--bg2) 0,#060b22 75%);box-shadow:0 0 26px var(--bc),inset 0 0 34px rgba(0,0,0,.6)}
.stage svg{position:absolute;inset:0;width:100%;height:100%}
.stage .who{position:absolute;left:50%;bottom:0;height:88%;aspect-ratio:702/931;transform:translateX(-50%) translateY(var(--y,0px)) rotate(var(--r,0deg));transform-origin:50% 100%;filter:drop-shadow(0 0 18px rgba(0,0,0,.7))}
.stage .who img{position:absolute;inset:0;width:100%;height:100%}
.stage .who canvas{position:absolute;left:42.735%;top:42.427%;width:14.53%;height:11.815%}
.stage .tag1,.stage .tag2{position:absolute;top:12px;padding:6px 12px;border:2px solid var(--bc);border-radius:999px;background:rgba(5,9,28,.85);font-size:12px;font-weight:800;letter-spacing:.6px;color:#fff}
.stage .tag1{left:12px}.stage .tag2{right:12px}.stage .tag2 b{color:var(--bc)}
.stage .tk line{stroke:var(--mute);stroke-width:5;stroke-linecap:round;opacity:.28}
.stage .tk line.lit{stroke:var(--green);opacity:1}
.stage.live .tk line.lit{animation:tk 1.4s ease-in-out infinite alternate}
.stage.live .tag2 b{animation:tk .9s ease-in-out infinite alternate}
@keyframes tk{from{opacity:.3}to{opacity:1}}
.status{display:flex;align-items:center;gap:10px;margin:10px 12px;padding:14px 16px;border:2px solid #24459f;border-radius:20px;background:#0a1440;font-size:13px;font-weight:800;text-transform:uppercase}
.status u{display:flex;gap:4px;text-decoration:none}.status u i{width:6px;height:6px;border-radius:50%;background:#5b9dff;animation:tk .8s ease-in-out infinite alternate}
.status u i:nth-child(2){animation-delay:.25s}.status u i:nth-child(3){animation-delay:.5s}
.status em{font-style:normal;color:var(--green)}
.panel{margin:10px 12px;padding:10px 0 4px;border:2px solid #24459f;border-radius:26px;background:linear-gradient(#0b1544,#070d2c);box-shadow:0 0 16px rgba(36,69,159,.45)}
.ptabs{display:grid;grid-template-columns:1fr 1fr;gap:7px;padding:0 9px 4px}
.ptabs button{min-width:0;padding:11px 4px;border:2px solid #2a4796;border-radius:999px;background:#0a1238;color:#a9bbf0;font:inherit;font-size:12px;font-weight:800;white-space:nowrap}
.ptabs button.on{color:var(--gold);border-color:var(--gold);box-shadow:0 0 12px rgba(255,210,63,.45)}
.ptabs button b{color:var(--green)}
.panel .card{border:0;background:none;margin:4px 0}
.deal{display:flex;align-items:center;gap:8px;margin:8px 9px;padding:8px 14px 8px 8px;border:2px solid #1f3b8c;border-radius:999px;background:#0a1340;font-size:13px;font-weight:700}
.deal .coin{flex:none;width:30px;height:30px;border-radius:50%;display:grid;place-items:center;background:radial-gradient(circle at 35% 30%,#ffe98a,#c98f0c);color:#3a2600;font-size:11px;font-weight:900;font-style:normal}
.deal span.s{flex:1;min-width:0;white-space:nowrap}.deal small{color:var(--mute);font-size:11px}
.deal .r{min-width:62px;text-align:right}
.stitle{margin:12px 16px 10px;padding-bottom:10px;border-bottom:1px solid #2a3f86;font-size:17px;font-weight:900;letter-spacing:.5px}
.per{display:flex;margin:10px 12px;padding:5px;border-radius:14px;background:#101b4a}
.per button{flex:1;padding:9px 2px;border:0;border-radius:11px;background:none;color:#a9bbf0;font:inherit;font-size:12px;font-weight:800}
.per button.on{background:#12d6f5;color:#fff;box-shadow:0 0 12px rgba(18,214,245,.7)}
.tiles{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin:0 12px 8px}
.tiles div{border:1px solid #22347a;border-radius:14px;padding:13px 6px;text-align:center;background:#111a45}
.tiles span{display:block;font-size:10px;font-weight:800;letter-spacing:.6px;color:#c3cdf2}.tiles b{display:block;margin-top:7px;font-size:19px}
.tiles div.hl{border:2px solid var(--green);box-shadow:0 0 12px rgba(59,228,119,.35)}
.tiles b.cy{color:#12d6f5}
.two{display:flex;gap:8px;margin:10px 12px}.two .btn{margin:0}
.back{display:block;width:44px;height:44px;margin:10px 12px 0 auto;padding:0;border:2px solid #2a4796;border-radius:50%;background:#0a1238;color:#fff;font:inherit;font-size:18px;font-weight:800}
.step{display:flex;gap:10px;border-top:1px solid var(--line);margin-top:10px;padding-top:10px}
.step i{flex:none;font-style:normal;color:var(--green);font-weight:700}
</style>
</head>
<body>
<header><h1 id="title">XAU/USD Signal</h1><div class="mute" id="subtitle">Obuna va yangiliklar tarixi</div></header>
<main id="view"></main>
<nav>
  <button data-tab="terminal"><svg viewBox="0 0 24 24"><path d="M7 3v4M7 17v4M17 6v3M17 16v3"/><rect x="5" y="7" width="4" height="10" rx="1"/><rect x="15" y="9" width="4" height="7" rx="1"/></svg><span>Terminal</span></button>
  <button data-tab="plans"><svg viewBox="0 0 24 24"><path d="M6 4h12l3 5-9 11L3 9z"/><path d="M3 9h18"/></svg><span>Obuna</span></button>
  <button data-tab="robot" class="on mid"><i></i><span>ROBOTLAR</span></button>
  <button data-tab="history"><svg viewBox="0 0 24 24"><path d="M4 19V5M4 19h16M8 15l3-4 3 2 5-6"/></svg><span>Tarix</span></button>
  <button data-tab="profile"><svg viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-7 8-7s8 3 8 7"/></svg><span>Profil</span></button>
</nav>
<script>
(function(){
"use strict";
var tg = window.Telegram && window.Telegram.WebApp;
if (tg) { try { tg.ready(); tg.expand(); if (tg.disableVerticalSwipes) { tg.disableVerticalSwipes(); } tg.setHeaderColor("#04090a"); tg.setBackgroundColor("#04090a"); } catch(e) {} }
var INIT = tg ? (tg.initData || "") : "";
var view = document.getElementById("view");
var NEWS = [["all","Hammasi"],["CPI","CPI"],["NFP","NFP"],["FOMC","FOMC"],["PPI","PPI"],["CORE_CPI","Core CPI"],["GDP","GDP"],["OTHER","Boshqa"]];
var st = {lot:0.01, tf: "1", zoom:4, off:0, yz:1, yo:0, big:false, sig:0, autotf:false, tab:"robot", mode:"tv", pane:"how", view:"", code:"all", years:1, plans:null, hist:null, ref:null, pay:null, robot:null, stats:"today", acct:"", bot:0, edit:false, broker:"exness", form:{password:"", server:"", platform:"mt5", lot:"0.01"}, scalp:{login:"", password:"", server:"", lot:"0.01"}, chat:{}, draft:"", mute:false, live:{}, period:"week", err:null};

function esc(s){ return String(s == null ? "" : s).replace(/[&<>"']/g, function(c){ return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]; }); }
function toast(m){ if (tg && tg.showAlert) { tg.showAlert(m); } else { alert(m); } }

function api(path, body){
  return fetch(path, {method:"POST", headers:{"Content-Type":"application/json","X-Init-Data":INIT}, body:JSON.stringify(body || {})})
    .then(function(r){ return r.json().catch(function(){ return {}; }).then(function(j){
      if (!r.ok || j.ok === false) { throw new Error(j.error || ("Xato " + r.status)); }
      return j;
    }); });
}

function setTab(t){
  st.tab = t; st.err = null; document.body.classList.remove("term");
  Array.prototype.forEach.call(document.querySelectorAll("nav button"), function(b){ b.classList.toggle("on", b.getAttribute("data-tab") === t); });
  if (t === "robot" || t === "terminal") {
    st.bot = 0; st.view = "";
    document.getElementById("title").textContent = t === "robot" ? "XAU/USD Robot" : "XAU/USD Terminal";
    document.getElementById("subtitle").textContent = t === "robot" ? "Oltin uchun avtomatik savdo robotlari" : "Grafik va signal darajalari";
    loading(); loadRobot(); window.scrollTo(0, 0); return;
  }
  document.getElementById("title").textContent = t === "history" ? "XAU/USD Tarix" : "XAU/USD Signal";
  document.getElementById("subtitle").textContent = t === "plans" ? "Signal obunasi" : (t === "history" ? "Yangiliklardan keyin narx harakati" : "Mening obunam va referal");
  if (t === "history") { loadHistory(); } else if (t === "profile") { loadProfile(); } else { loadPlans(); }
  window.scrollTo(0, 0);
}

function loading(){ view.innerHTML = '<div class="card mute">Yuklanmoqda…</div>'; }
function errorCard(msg){ view.innerHTML = '<div class="card"><b>Xatolik</b><p class="mute">' + esc(msg) + '</p><button class="btn ghost" data-retry="1">Qayta urinish</button></div>'; }

function loadPlans(){
  loading();
  api("/api/plans").then(function(d){ st.plans = d; render(); }).catch(function(e){ errorCard(e.message); });
}
function loadHistory(){
  loading();
  api("/api/history", {code: st.code, years: st.years}).then(function(d){ st.hist = d; render(); }).catch(function(e){ errorCard(e.message); });
}
function loadProfile(){
  loading();
  Promise.all([api("/api/plans"), api("/api/referral")]).then(function(r){ st.plans = r[0]; st.ref = r[1].referral; render(); }).catch(function(e){ errorCard(e.message); });
}

function onRobot(){ return st.tab === "robot" || st.tab === "terminal"; }
function loadRobot(){
  api("/api/robot", {signal: st.sig}).then(function(d){ st.robot = d;
    if (st.autotf && d.chart && st.mode === "sig") { var age = (d.chart.open ? Date.now() / 1000 - d.chart.t : 600) / 60; st.tf = age < 35 ? "1" : age < 200 ? "5" : "15"; st.autotf = false; if (d.chart.open) { st.off = -14; } } if (onRobot() && !grab) { renderRobot(); } })
    .catch(function(e){ if (onRobot()) { errorCard(e.message); } });
}
// jonli narx: oxirgi sham har 2 soniyada yuradi
setInterval(function(){
  if (st.tab !== "terminal" || st.mode === "tv" || grab || document.hidden || !st.robot) { return; }
  fetch("/api/price").then(function(r){ return r.json(); }).then(function(q){
    var d = st.robot; if (!q.ok || !d || !d.candles || past(d) || grab) { return; }
    [1, 5, 15].forEach(function(tf){
      var a = d.candles[tf], t = q.t - q.t % (tf * 60), x = a && a[a.length - 1];
      if (!x || t < x[0]) { return; }
      if (t === x[0]) { x[2] = Math.max(x[2], q.h); x[3] = Math.min(x[3], q.l); x[4] = q.c; } else { a.push([t, q.o, q.h, q.l, q.c]); }
    });
    d.price = q.c.toFixed(2); d.price_time = q.time;
    var p = document.querySelector(".quote strong"); if (p) { p.textContent = d.price; }
    if ((d.candles[st.tf] || []).length > 1) { redraw(); }
  }).catch(function(){});
}, 2000);
setInterval(function(){ var v = document.querySelector("video"); if (grab || (v && v.currentTime > 0 && !v.ended)) { return; }
  if (onRobot() && !document.hidden && st.robot && !(document.activeElement && /^(INPUT|SELECT)$/.test(document.activeElement.tagName))) { loadRobot(); if (st.tab === "robot" && st.bot) { loadStats(); } } }, 20000);
document.addEventListener("input", function(e){
  if (e.target.id === "acct") { st.acct = e.target.value; }
  if (e.target.id === "chat") { st.draft = e.target.value; }
  var f = e.target.getAttribute("data-f"); if (f) { st.form[f] = e.target.value; }
  var q = e.target.getAttribute("data-s"); if (q) { st.scalp[q] = e.target.value; }
});

function cloudCard(c, m){
  if (!c.available || m.status !== "approved") { return ""; }
  var h = '<div class="card"><b>📱 Telefondan ulash</b>';
  if (c.status === "on") { return h + '<p>✅ Robot ulangan. Lot: ' + esc(c.lot) + '</p><p class="mute small">Uzsangiz, ochiq savdolar SL va TP bilan qoladi.</p><button class="btn ghost" data-off="1">Robotni uzish</button></div>'; }
  if (c.status === "connecting" || c.status === "removing") { return h + '<p class="mute">⏳ ' + (c.status === "connecting" ? "Ulanmoqda, 1-3 daqiqa kuting…" : "Uzilmoqda…") + '</p><button class="btn ghost" data-off="1">Bekor qilish</button></div>'; }
  var inp = ' style="width:100%;margin-top:8px;padding:14px;border-radius:14px;border:1px solid var(--line);background:#0c0d10;color:var(--text);font:inherit;font-size:16px"';
  if (c.status === "error") { h += '<p class="dn">' + esc(c.error) + '</p>'; }
  return h + '<p class="mute small">Hisob: ' + esc(m.broker) + ' ' + esc(m.account) + '</p>'
    + '<select data-f="platform"' + inp + '><option value="mt5">MetaTrader 5</option><option value="mt4"' + (st.form.platform === "mt4" ? " selected" : "") + '>MetaTrader 4</option></select>'
    + '<input data-f="server" autocapitalize="off" placeholder="Server nomi (MetaTrader ilovasida yozilgan)" value="' + esc(st.form.server) + '"' + inp + '>'
    + '<input data-f="password" type="password" autocomplete="off" placeholder="Savdo paroli" value="' + esc(st.form.password) + '"' + inp + '>'
    + '<input data-f="lot" inputmode="decimal" placeholder="Lot" value="' + esc(st.form.lot) + '"' + inp + '>'
    + '<button class="btn" data-on="1">⚡ Robotni ulash</button>'
    + '<div class="mute small" style="margin-top:8px">Parolingiz MetaApi bulut xizmatiga yuboriladi, botda saqlanmaydi. Robot hisobingizda o‘zi savdo ochadi: pulingizni yo‘qotishingiz mumkin, foyda kafolatlanmaydi. Avval demo hisobda sinang.</div></div>';
}

function scalpCard(c, kind){
  var name = {scalp:"VOLT", razgon:"NITRO", ote:"OTE"}[kind];
  if (!c.available) { return ""; }
  var h = '<div class="card"><b>⚡ ' + name + (kind === "scalp" ? ' · Skalp robot' : ' · SMC sinov robot') + '</b>';
  var off = '<button class="btn ghost" data-soff="' + kind + '">';
  if (c.status === "on") { return h + '<p>✅ Ulangan: hisob ' + esc(c.login) + (kind !== "scalp" ? '' : ', lot ' + esc(c.lot)) + '</p><p>Bugun: ' + esc(c.trades) + ' ta savdo, natija ' + esc(c.profit) + '</p>' + off + name + ' ni uzish</button></div>'; }
  if (c.status === "connecting" || c.status === "removing") { return h + '<p class="mute">⏳ ' + (c.status === "connecting" ? "Ulanmoqda, 1-3 daqiqa kuting…" : "Uzilmoqda…") + '</p>' + off + 'Bekor qilish</button></div>'; }
  var inp = ' style="width:100%;margin-top:8px;padding:14px;border-radius:14px;border:1px solid var(--line);background:#0c0d10;color:var(--text);font:inherit;font-size:16px"';
  if (c.status === "error") { h += '<p class="dn">' + esc(c.error) + '</p>'; }
  return h + '<p class="mute small">Alohida MT5 hisob kerak. ' + (c.admin && kind === "scalp" ? 'Siz admin sifatida istalgan hisobni ulay olasiz.' : 'Faqat demo hisobda ishlaydi.') + '</p>'
    + '<input data-s="login" inputmode="numeric" maxlength="12" placeholder="Hisob raqami" value="' + esc(st.scalp.login) + '"' + inp + '>'
    + '<input data-s="server" autocapitalize="off" placeholder="Server nomi" value="' + esc(st.scalp.server) + '"' + inp + '>'
    + '<input data-s="password" type="password" autocomplete="off" placeholder="Savdo paroli" value="' + esc(st.scalp.password) + '"' + inp + '>'
    + (kind !== "scalp" ? '<div class="mute small" style="margin-top:8px">Lot doim 0.01: bu usul hali sinovda.</div>' : '<input data-s="lot" inputmode="decimal" placeholder="Lot" value="' + esc(st.scalp.lot) + '"' + inp + '>')
    + '<button class="btn" data-son="' + kind + '">⚡ ' + name + ' ni ulash</button>'
    + '<div class="dn small" style="margin-top:8px">' + RISK[kind] + '</div></div>';
}

var RISK = {
  scalp: "Sinovda (2024–2026 narxlari, M1) bu sxema zarar qilgan. Foyda kafolatlanmaydi.",
  razgon: "Sinov roboti. Bu usul 2024–2026 narxlaridagi sinovda zarar qilgan. Foyda kafolatlanmaydi.",
  ote: "Sinov roboti. 2024–2026 sinovida 2024 va 2025-yillar zarar, faqat 2026 foyda bo‘lgan. Foyda kafolatlanmaydi."
};

function mt5Card(m){
  var h = '<div class="card"><b>🔌 MetaTrader 4 / 5 ga ulash</b>';
  var names = {exness:"Exness", amarkets:"AMarkets"}, ids = Object.keys(m.links);
  if (!ids.length) { return h + '<p class="mute">Ulanish tez orada ochiladi.</p></div>'; }
  if (m.status === "approved" && !st.edit) {
    return h + '<p class="mute small">✅ ' + esc(m.broker) + ' hisobi ' + esc(m.account) + ' tasdiqlangan. Kerakli versiyani tanlang, kalit fayl ichiga yozib beriladi.</p>'
      + '<button class="btn" data-ea="mt5">📥 MT5 robotini olish</button><button class="btn ghost" data-ea="mt4">📥 MT4 robotini olish</button>'
      + '<ul><li>Kompyuter yoki VPS dagi MetaTrader kerak. Telefonda robot ishlamaydi.</li><li>File → Open Data Folder → MQL5 (MT4 da MQL4) → Experts ichiga faylni soling.</li><li>Faylni MetaEditor da ochib F7 bosing.</li><li>Tools → Options → Expert Advisors → Allow WebRequest ga shu manzilni qo‘shing: ' + esc(location.origin) + '</li><li>XAUUSD grafigiga robotni qo‘ying va Algo Trading (MT4 da AutoTrading) ni yoqing.</li></ul>'
      + '<div class="mute small" style="margin-top:8px">Avval demo hisobda sinang. Savdo xavfli: pulingizni yo‘qotishingiz mumkin, foyda kafolatlanmaydi.</div><button class="btn ghost" data-edit="1">✏️ Hisobni o‘zgartirish</button></div>';
  }
  if (m.status === "approved") { h += '<p class="mute small">Hozirgi hisob: ' + esc(m.account) + '. Yangisini yuborsangiz, u qayta tasdiqlanadi va eski hisobda robot to‘xtaydi.</p><button class="btn ghost" data-edit="0">Bekor qilish</button>'; }
  if (m.status === "pending") { h += '<p class="mute">⏳ Hisob ' + esc(m.account) + ' admin tasdig‘ini kutyapti.</p>'; }
  if (m.status === "rejected") { h += '<p class="dn">Hisob ' + esc(m.account) + ' tasdiqlanmadi.</p>'; }
  if (ids.indexOf(st.broker) < 0) { st.broker = ids[0]; }
  var link = m.links[st.broker];
  h += '<p class="mute small">1. Brokerni tanlang:</p><div style="display:flex;gap:8px">';
  ids.forEach(function(b){ h += '<button class="chip' + (st.broker === b ? ' on' : '') + '" style="flex:1" data-broker="' + b + '">' + names[b] + '</button>'; });
  return h + '</div><p class="mute small">2. Hisobni faqat shu havola orqali oching:</p><pre>' + esc(link) + '</pre><button class="btn ghost" data-copy="' + esc(link) + '">📋 Havolani nusxalash</button>'
    + '<p class="mute small">3. MT4 yoki MT5 hisob raqamingizni yuboring:</p><input id="acct" inputmode="numeric" maxlength="12" placeholder="Masalan 12345678" value="' + esc(st.acct) + '" style="width:100%;padding:14px;border-radius:14px;border:1px solid var(--line);background:#0c0d10;color:var(--text);font:inherit;font-size:16px">'
    + '<button class="btn" data-reg="1">Tasdiqlashga yuborish</button></div>';
}

var HOW = {
  1: ["Bot oltinning 15 daqiqalik grafigida narx oldingi cho‘qqi yoki tubni yorib o‘tishini kuzatadi.", "Harakat boshlangan joy zona deb belgilanadi va narx shu zonaga qaytishi kutiladi.", "Zonada 1 daqiqalik grafik kerakli tomonga burilsa signal chiqadi va ulangan hisobingizda savdo SL va TP bilan ochiladi.", "SL zona ortida turadi, TP1 esa SL masofasining 2 barobari.", "Savdo TP1, SL yoki 3 kun tugashi bilan yopiladi. Keyin robot keyingi signalni kutadi.", "Telefondan ulangan robot: mablag‘ bir kunda 5% kamaysa, ertagacha yangi savdo ochmaydi."],
  2: ["VOLT alohida hisobingizda M1 grafikni kuzatadi.", "Narx ikki marta bir cho‘qqiga (yoki tubga) chiqib, keyin yorib o‘tishini kutadi: bu likvidlik yig‘ilishi.", "Qolgan bo‘shliqqa (FVG) narx qaytganda savdo ochadi. SL cho‘qqi ortida, TP undan 2 baravar uzoq.", "Kuniga 30 tagacha savdo. Ketma-ket 3 zarardan keyin 30 daqiqa dam oladi. Mablag‘ 5% kamaysa, ertagacha to‘xtaydi.", "Dushanba–juma 12:00–01:00 (Toshkent), muhim yangilik paytida kirmaydi."],
  3: ["NITRO alohida demo hisobingizda M5 grafikni kuzatadi.", "Narx oxirgi tub (yoki cho‘qqi) ortiga chiqib likvidlikni yechishini, keyin keskin qaytishini kutadi.", "Qaytishda qolgan zonaning (order blok va FVG) 70% iga narx kelganda savdo ochadi. SL zona ortida, TP 60 pips.", "Lot 0.01. Kuniga 10 tagacha savdo. Ketma-ket 3 zarardan keyin 30 daqiqa dam oladi. Mablag‘ 10% kamaysa, ertagacha to‘xtaydi.", "Sinov roboti: faqat demo hisobda ishlaydi."],
  4: ["OTE alohida demo hisobingizda M5 grafikni kuzatadi.", "Ikki teng cho‘qqi (yoki tub) paydo bo‘lishini kutadi: u yerda likvidlik yig‘ilgan.", "Narx impulsning 0.786 qismiga qaytib, BPR zonasiga tushganda savdo ochadi. SL zona ortida, TP impuls cho‘qqisida.", "Lot 0.01. Dushanba–juma 12:00–01:00 (Toshkent), muhim yangilik paytida kirmaydi.", "Kuniga 10 tagacha savdo. Ketma-ket 3 zarardan keyin 30 daqiqa dam oladi. Mablag‘ 10% kamaysa, ertagacha to‘xtaydi.", "Sinov roboti: faqat demo hisobda ishlaydi."]
};
var BOTS = {
  1: {name:"AURUM", sub:"XAUUSD · Barqaror robot", line:"Barqaror: bitta aniq savdo", tag:"BARQAROR", c:"#f5c542", c2:"#4a3a06", body:["#6b5410","#ffe58a","#d4a728","#4d3b08"]},
  2: {name:"VOLT", sub:"XAUUSD · Skalp robot", line:"Skalp: ko‘p savdo, xavfli", tag:"SKALP", c:"#4da3ff", c2:"#0a2f66", body:["#173a6e","#9fcbff","#3d7ed0","#0e2547"]},
  3: {name:"NITRO", sub:"XAUUSD · SMC sinov robot", line:"SMC: sinov, faqat demo", tag:"SINOV", c:"#ff5d7a", c2:"#5c0a1e", body:["#6e1730","#ffa3b5","#cf3d5e","#470e1f"]},
  4: {name:"OTE", sub:"XAUUSD · SMC sinov robot", line:"OTE + BPR: sinov, faqat demo", tag:"SINOV", c:"#34d399", c2:"#064e3b", body:["#14532d","#a7f3d0","#10b981","#052e16"]}
};

function art(n, face){
  return '<img class="bot' + (face ? ' face' : '') + '" src="/video/' + BOTS[n].name.toLowerCase() + '.jpg?v=3" alt="" draggable="false">';
}

function hhmm(t){ var x = new Date(t * 1000); return ("0" + x.getHours()).slice(-2) + ":" + ("0" + x.getMinutes()).slice(-2); }
function chartSvg(d){
  var all = (d.candles || {})[st.tf] || [];
  if (all.length < 2) { return '<p class="mute small">' + (st.sig ? "Bu signal vaqtidagi narxlar saqlanmagan." : "Grafik uchun narxlar yig‘ilyapti.") + '</p>'; }
  var W = Math.max((view.clientWidth || 390), 260), H = Math.round(Math.max(320, (window.innerHeight || 700) * (st.big ? .78 : .56))), R = 58, T = 6, B = 18, pw = W - R, ph = H - T - B;
  var n = Math.max(10, Math.floor(pw / st.zoom));
  st.off = Math.max(-Math.floor(n * (st.mode === "an" ? .3 : .7)), Math.min(st.off, all.length - Math.min(10, all.length)));
  var off = Math.round(st.off), empty = Math.max(0, -off), end = all.length - Math.max(0, off), v = all.slice(Math.max(0, end - (n - empty)), end), step = pw / Math.max(v.length + empty, Math.min(n, 30)), lv = [], sg = st.mode === "an" ? null : d.chart, tr = st.mode === "an" ? setupOf(d) : null;
  var zones = tr && tr.zone ? [[tr.zone, tr.side + " kirish zonasi", tr.side === "BUY" ? "#00e08a" : "#ff5d5d"]] : [];
  if (tr) { lv = [["KIRISH", tr.entry, "#e6f4ee"], ["SL", tr.sl, "#ff5d5d"], ["TP", tr.tp, "#00e08a"]]; }
  if (sg) { lv = [["KIRISH", sg.entry, "#e6f4ee"], ["SL", sg.sl, "#ff5d5d"], ["TP1", sg.tp1, "#00e08a"], ["TP2", sg.tp2, "#00e08a"], ["TP3", sg.tp3, "#00e08a"]].filter(function(x){ return x[1] !== null; }); }
  var lo = Infinity, hi = -Infinity;
  v.forEach(function(c){ lo = Math.min(lo, c[3]); hi = Math.max(hi, c[2]); });
  lv.forEach(function(x){ lo = Math.min(lo, x[1]); hi = Math.max(hi, x[1]); });
  zones.forEach(function(x){ lo = Math.min(lo, x[0][0]); hi = Math.max(hi, x[0][1]); });
  var pad = (hi - lo) * .06 || 1; lo -= pad; hi += pad;
  var mid = (lo + hi) / 2, half = (hi - lo) / 2 * st.yz; mid += st.yo * half * 2; lo = mid - half; hi = mid + half;
  function y(p){ return (T + (hi - p) / (hi - lo) * ph).toFixed(1); }
  var h = '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" width="100%">';
  var rows = Math.max(5, Math.round(ph / 30));
  var busy = lv.map(function(x){ return x[1]; }).concat(v[v.length - 1][4]).map(function(p){ return Math.max(T + 8, Math.min(T + ph - 8, +y(p))); });
  // sham yopilishigacha qolgan vaqt: faqat narx jonli bo‘lsa
  var live = !d.market_closed && !past(d) && Date.now() / 1000 - all[all.length - 1][0] < st.tf * 60 + 300;
  var py = Math.max(T + 8, Math.min(T + ph - 8, +y(v[v.length - 1][4]))), cy = live ? (py + 24 > T + ph ? py - 16 : py + 16) : py;
  if (live) { busy.push(cy); }
  for (var g = 0; g < rows; g++) { var p = lo + (hi - lo) * (g + .5) / rows;
    h += '<path d="M0 ' + y(p) + 'H' + pw + '" stroke="#2b3038" stroke-dasharray="3 3"/>';
    if (busy.some(function(u){ return Math.abs(u - y(p)) < 14; })) { continue; }
    h += '<path d="M' + pw + ' ' + y(p) + 'h4" stroke="#8a9099"/><text x="' + (pw + 7) + '" y="' + (+y(p) + 3.5) + '" fill="#c8ccd2">' + p.toFixed(2) + '</text>'; }
  h += '<path d="M' + pw + ' 0V' + (T + ph) + 'M0 ' + (T + ph) + 'H' + W + '" stroke="#5a606a"/>';
  h += '<clipPath id="plot"><rect x="0" y="' + T + '" width="' + pw + '" height="' + ph + '"/></clipPath><g clip-path="url(#plot)">';
  // pozitsiya qutisi: signal yoki tahlil savdosi
  var pos = sg ? {side: sg.side, entry: sg.entry, sl: sg.sl, tp: sg.tp3 !== null ? sg.tp3 : sg.tp2 !== null ? sg.tp2 : sg.tp1, tp1: sg.tp1, open: sg.open, t: sg.t}
    : tr ? {side: tr.side, entry: tr.entry, sl: tr.sl, tp: tr.tp, tp1: tr.tp, open: tr.state === "open", t: tr.t} : null;
  var at = -1, x0 = null;
  if (pos && pos.t < v[v.length - 1][0] + st.tf * 60) { v.forEach(function(c, i){ if (c[0] <= pos.t) { at = i; } }); x0 = at < 0 ? 0 : (at + .5) * step; }
  if (x0 !== null) {
    var band = function(a, b, col, o){ h += '<rect x="' + x0.toFixed(1) + '" y="' + y(Math.max(a, b)) + '" width="' + Math.max(pw - x0, 0).toFixed(1) + '" height="' + Math.abs(y(a) - y(b)).toFixed(1) + '" fill="' + col + '" fill-opacity="' + o + '" stroke="' + col + '" stroke-opacity=".75"/>'; };
    band(pos.entry, pos.tp, "#00e08a", .16); band(pos.entry, pos.sl, "#ff5d5d", .18);
    if (pos.open && !past(d)) { var now = all[all.length - 1][4], win = (now - pos.entry) * (pos.side === "BUY" ? 1 : -1) >= 0;
      band(pos.entry, win ? (pos.side === "BUY" ? Math.min(now, pos.tp) : Math.max(now, pos.tp)) : (pos.side === "BUY" ? Math.max(now, pos.sl) : Math.min(now, pos.sl)), win ? "#00e08a" : "#ff5d5d", .3); }
    if (sg && sg.zone_lo !== null && sg.zone_hi !== null) { h += '<rect x="' + x0.toFixed(1) + '" y="' + y(sg.zone_hi) + '" width="' + Math.max(pw - x0, 0).toFixed(1) + '" height="' + Math.abs(y(sg.zone_lo) - y(sg.zone_hi)).toFixed(1) + '" fill="#e6f4ee" fill-opacity=".14"/>'; }
  }
  // tahlil: trend chiziqlari va tasdiq joyi (vaqt bo‘yicha joylanadi)
  var trend = "";
  if (st.mode === "an" && d.analysis) {
    var xAt = function(t){ var i = 0; while (i < all.length - 1 && all[i + 1][0] <= t) { i++; } return (i - (end - v.length) + .5) * step; };
    ((d.analysis.lines || {})[st.tf] || []).forEach(function(l){
      var x1 = xAt(l.a[0]), x2 = xAt(l.end[0]); if (x2 - x1 < 1) { return; }
      var top = l.key === "h", col = top ? "#ffb020" : "#38bdf8";
      trend += '<path d="M' + x1.toFixed(1) + ' ' + y(l.a[1]) + 'L' + x2.toFixed(1) + ' ' + y(l.end[1]) + '" stroke="' + col + '" stroke-width="2" fill="none"/>';
      l.touch.forEach(function(p){ trend += '<circle cx="' + xAt(p[0]).toFixed(1) + '" cy="' + y(p[1]) + '" r="3.5" fill="' + col + '"/>'; });
      if (l.broken) { trend += '<circle cx="' + x2.toFixed(1) + '" cy="' + y(l.end[1]) + '" r="5" fill="none" stroke="' + col + '" stroke-width="2"/>'; }
    });
    if (tr) {
      var cx = xAt(tr.t + 300 - st.tf * 60), up = tr.side === "BUY", cc = v.filter(function(c){ return c[0] <= tr.t + 300 - st.tf * 60; }).pop();
      if (cc) { var tip = +y(up ? cc[3] : cc[2]) + (up ? 6 : -6), dir = up ? 1 : -1;
        trend += '<path d="M' + cx.toFixed(1) + ' ' + tip.toFixed(1) + 'l-6 ' + (dir * 11) + 'h12z" fill="#ffd23f"/>'; }
    }
  }
  var times = "", last = -99, gap = [5, 10, 15, 30, 60, 120, 240, 480].filter(function(m){ return m >= st.tf && m / st.tf * step >= 48; })[0] || 960;
  v.forEach(function(c, i){
    var x = (i + .5) * step, col = c[4] >= c[1] ? "#26a69a" : "#ef5350", top = +y(Math.max(c[1], c[4])), bh = Math.max(+y(Math.min(c[1], c[4])) - top, 1);
    if (Math.round(c[0] / 60 - new Date(c[0] * 1000).getTimezoneOffset()) % gap === 0 && x - last > 46 && x > 16 && x < pw - 16) { last = x;
      h += '<path d="M' + x.toFixed(1) + ' ' + T + 'V' + (T + ph) + '" stroke="#2b3038" stroke-dasharray="3 3"/>'; times += '<text x="' + x.toFixed(1) + '" y="' + (H - 4) + '" text-anchor="middle" fill="#c8ccd2">' + hhmm(c[0]) + '</text>'; }
    h += '<path d="M' + x.toFixed(1) + ' ' + y(c[2]) + 'V' + y(c[3]) + '" stroke="' + col + '"/><rect x="' + (x - step * .35).toFixed(1) + '" y="' + top + '" width="' + (step * .7).toFixed(1) + '" height="' + bh.toFixed(1) + '" fill="' + col + '"/>';
  });
  zones.forEach(function(x){
    var top = +y(x[0][1]), zh = Math.max(+y(x[0][0]) - top, 2);
    h += '<rect x="0" y="' + top + '" width="' + pw + '" height="' + zh.toFixed(1) + '" fill="' + x[2] + '" fill-opacity=".18" stroke="' + x[2] + '" stroke-opacity=".6"/>'
      + '<text class="lv" x="3" y="' + (tr.side === "BUY" ? top + zh + 11 : top - 3).toFixed(1) + '" fill="' + x[2] + '">' + x[1] + '</text>'; });
  var used = [];
  lv.forEach(function(x){ h += '<path d="M0 ' + y(x[1]) + 'H' + pw + '" stroke="' + x[2] + '" stroke-dasharray="5 4"/>';
    var ty = +y(x[1]) - 3; if (used.some(function(u){ return Math.abs(u - ty) < 10; })) { return; } used.push(ty);
    h += '<text class="lv" x="' + (pos && pos.open && !past(d) && !st.rp && ty < (st.ro ? 122 : 50) ? 180 : 3) + '" y="' + ty + '" fill="' + x[2] + '">' + x[0] + ' ' + x[1].toFixed(2) + '</text>'; });
  if (x0 !== null && st.mode !== "an") {
    var buy = pos.side === "BUY", ac = buy ? "#00e08a" : "#ff5d5d", ax = Math.max(8, x0), ay = +y(pos.entry), dir = buy ? 1 : -1;
    var bx = Math.max(2, Math.min(pw - 92, ax - 45)), by = Math.max(T + 2, Math.min(T + ph - 50, ay + (buy ? 14 : -62)));
    h += '<path d="M' + ax.toFixed(1) + ' ' + ay + 'l-7 ' + (dir * 15) + 'h14z" fill="' + ac + '"/><circle cx="' + ax.toFixed(1) + '" cy="' + ay + '" r="3" fill="#fff"/>'
      + '<rect x="' + bx.toFixed(1) + '" y="' + by.toFixed(1) + '" width="90" height="48" rx="9" fill="' + ac + '"/>'
      + '<g fill="#04120c" text-anchor="middle" font-weight="700"><text x="' + (bx + 45).toFixed(1) + '" y="' + (by + 17).toFixed(1) + '" style="font-size:14px">' + pos.side + '</text>'
      + '<text x="' + (bx + 45).toFixed(1) + '" y="' + (by + 31).toFixed(1) + '">TP: ' + pos.tp1.toFixed(2) + '</text><text x="' + (bx + 45).toFixed(1) + '" y="' + (by + 43).toFixed(1) + '">SL: ' + pos.sl.toFixed(2) + '</text></g>';
  }
  h += trend;
  var c = v[v.length - 1], col = c[4] >= c[1] ? "#26a69a" : "#ef5350";
  h += '</g>' + times;
  var tags = [py, cy];
  lv.forEach(function(x){
    var ty = Math.max(T + 8, Math.min(T + ph - 8, +y(x[1]))); if (tags.some(function(u){ return Math.abs(u - ty) < 16; })) { return; } tags.push(ty);
    h += '<rect x="' + pw + '" y="' + (ty - 8) + '" width="' + R + '" height="16" fill="#04090a" stroke="' + x[2] + '"/><text x="' + (pw + 5) + '" y="' + (ty + 3.5) + '" fill="' + x[2] + '">' + x[1].toFixed(2) + '</text>';
  });
  h += '<path d="M0 ' + py + 'H' + pw + '" stroke="' + col + '" stroke-dasharray="2 3"/><rect x="' + pw + '" y="' + (py - 8) + '" width="' + R + '" height="16" fill="' + col + '"/><text x="' + (pw + 5) + '" y="' + (py + 3.5) + '" fill="#fff" font-weight="700">' + c[4].toFixed(2) + '</text>';
  if (live) { h += '<rect x="' + pw + '" y="' + (cy - 8) + '" width="' + R + '" height="16" fill="#04090a" stroke="' + col + '"/><text id="left" x="' + (pw + R / 2) + '" y="' + (cy + 3.5) + '" text-anchor="middle" fill="#fff">' + left() + '</text>'; }
  h += '<path id="cross" d="" stroke="#6f8f85" stroke-dasharray="3 3"/></svg>';
  if (pos && pos.open && !past(d)) {
    // lineyka: SL, hozirgi holat va TP lar tanlangan lotda necha dollar
    var usd = function(price){ return (price - pos.entry) * (pos.side === "BUY" ? 1 : -1) * 100 * st.lot; };
    var t1 = sg ? sg.tp1 : (pos.entry + pos.tp) / 2, t2 = sg ? sg.tp2 : pos.tp1;
    var rows = [["SL", pos.sl], ["Hozir", all[all.length - 1][4]], ["TP1", t1], ["TP2", t2]].filter(function(x){ return x[1] !== null; });
    var at2 = st.rp ? ' style="left:min(' + st.rp.x + 'px,calc(100% - 176px));top:' + Math.min(st.rp.y, T + ph - (st.ro ? 112 : 38)) + 'px"' : "";
    h += '<div class="ruler"' + at2 + '>' + lotStep() + (st.ro ? rows.map(function(x){ var q = usd(x[1]); return '<div><span>' + x[0] + '</span><b class="' + tone(q) + '">' + money(q) + '</b></div>'; }).join("") : "") + '</div>';
  }
  st.shown = {v: v, step: step, w: W, h: T + ph, ph: ph};
  return h;
}
// 1 lot oltin = 100 unsiya, $1 harakat 0.01 lotda $1
try { st.rp = JSON.parse(localStorage.getItem("ruler")); } catch (err) {}
try { st.ro = localStorage.getItem("ro") === "1"; } catch (err) {}
function lotStep(){ return '<p class="lots"><button data-lot="-1" aria-label="Lotni kamaytirish">−</button><span>' + st.lot + ' lot</span><button data-lot="1" aria-label="Lotni oshirish">+</button><button data-ro="1" aria-expanded="' + !!st.ro + '" aria-label="Foyda va zararni ko‘rsatish">' + (st.ro ? "▴" : "▾") + '</button></p>'; }
function left(){ var p = st.tf * 60, s = p - Math.floor(Date.now() / 1000) % p; return (s / 60 < 10 ? "0" : "") + Math.floor(s / 60) + ":" + (s % 60 < 10 ? "0" : "") + s % 60; }
setInterval(function(){ var e = document.getElementById("left"); if (e) { e.textContent = left(); } }, 1000);
function past(d){ return !!st.sig && !(d.chart && d.chart.open); }
function tfChips(){ return [["1", "M1"], ["5", "M5"], ["15", "M15"]].map(function(t){ return '<button class="chip' + (st.tf === t[0] ? ' on' : '') + '" data-tf="' + t[0] + '">' + t[1] + '</button>'; }).join(""); }
function ohlc(c){ return hhmm(c[0]) + "  O " + c[1].toFixed(2) + "  H " + c[2].toFixed(2) + "  L " + c[3].toFixed(2) + "  C " + c[4].toFixed(2); }
function crosshair(e){
  var svg = inChart(e) && !onAxis(e) && document.querySelector("#chartbox svg.chart"); if (!svg || !st.shown) { return; }
  var r = svg.getBoundingClientRect(), s = st.shown, x = (e.clientX - r.left) * s.w / r.width;
  var i = Math.max(0, Math.min(s.v.length - 1, Math.floor(x / s.step))), cx = ((i + .5) * s.step).toFixed(1);
  svg.querySelector("#cross").setAttribute("d", "M" + cx + " 0V" + s.h);
  document.getElementById("ohlc").textContent = ohlc(s.v[i]);
}

function redraw(){
  var box = document.getElementById("chartbox"); if (!box || !st.robot) { return; }
  box.innerHTML = chartSvg(st.robot);
  var v = st.shown.v;
  document.getElementById("ohlc").textContent = ohlc(v[v.length - 1]);
}
function zoomBy(k){ st.zoom = Math.max(2, Math.min(30, st.zoom * k)); redraw(); }
var touches = {}, grab = null;
function inChart(e){ return e.target.closest && e.target.closest("#chartwrap"); }
function onAxis(e){ return e.target.id === "axis"; }
function spread(){ var p = Object.keys(touches).map(function(k){ return touches[k]; }); return p.length > 1 ? Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) : 0; }
document.addEventListener("pointerdown", function(e){
  if (!inChart(e)) { return; }
  var box = e.target.closest(".ruler"), btn = e.target.closest(".lots button");
  if (box || btn) {
    // tugma yoki oyna ushlab turilganda grafik qayta chizilmaydi, aks holda bosish yo‘qoladi
    if (!btn) { e.preventDefault(); }
    touches[e.pointerId] = {x: e.clientX, y: e.clientY};
    grab = {ruler: btn ? null : box, x: e.clientX, y: e.clientY, left: box && box.offsetLeft, top: box && box.offsetTop};
    return;
  }
  e.preventDefault();
  touches[e.pointerId] = {x: e.clientX, y: e.clientY};
  grab = {x: e.clientX, y: e.clientY, axis: onAxis(e), off: st.off, zoom: st.zoom, yz: st.yz, yo: st.yo, far: spread()};
  crosshair(e);
});
document.addEventListener("pointermove", function(e){
  if (!touches[e.pointerId]) { if (e.pointerType === "mouse") { crosshair(e); } return; }
  touches[e.pointerId] = {x: e.clientX, y: e.clientY};
  if ("ruler" in grab) {
    var b = grab.ruler; if (!b) { return; }
    var w = document.getElementById("chartwrap");
    st.rp = {x: Math.round(Math.max(0, Math.min(w.clientWidth - b.offsetWidth, grab.left + e.clientX - grab.x))), y: Math.round(Math.max(0, Math.min(w.clientHeight - b.offsetHeight, grab.top + e.clientY - grab.y)))};
    b.style.left = st.rp.x + "px"; b.style.top = st.rp.y + "px";
    try { localStorage.setItem("ruler", JSON.stringify(st.rp)); } catch (err) {}
    return;
  }
  var far = spread();
  // narx o‘qi: tepaga surilsa shamlar cho‘ziladi, pastga surilsa kichrayadi
  if (grab.axis) { st.yz = Math.max(.15, Math.min(8, grab.yz * Math.exp((e.clientY - grab.y) / 120))); redraw(); }
  else if (far && grab.far) { st.zoom = Math.max(2, Math.min(30, grab.zoom * far / grab.far)); redraw(); }
  else if (!far && (grab.moved || Math.hypot(e.clientX - grab.x, e.clientY - grab.y) > 6)) {
    grab.moved = true;
    st.off = grab.off + (e.clientX - grab.x) / st.shown.step; st.yo = grab.yo + (e.clientY - grab.y) / st.shown.ph; redraw(); }
});
function release(e){
  delete touches[e.pointerId];
  var k = Object.keys(touches)[0];
  grab = k ? {x: touches[k].x, y: touches[k].y, yz: st.yz, yo: st.yo, off: st.off, zoom: st.zoom, far: 0} : null;
}
document.addEventListener("dblclick", function(e){ if (inChart(e) && !e.target.closest(".ruler,.lots")) { st.yz = 1; st.yo = 0; st.off = 0; redraw(); } });
document.addEventListener("pointerup", release);
document.addEventListener("pointercancel", release);
document.addEventListener("wheel", function(e){ if (inChart(e)) { e.preventDefault(); zoomBy(e.deltaY < 0 ? 1.15 : 1 / 1.15); } }, {passive: false});

function levels(d){
  var g = d.chart;
  if (!g) {
    if (d.locked) { return '<div class="lvls mute">🔒 SL va TP faqat obunachilar uchun.</div>'; }
    return '<div class="lvls mute">Hozir ochiq signal yo‘q. Signal chiqqanda SL va TP shu yerda turadi.' + (d.rules ? '<br>SL: ' + esc(d.rules.sl) + ' · TP: ' + esc(d.rules.tp) : '') + '</div>';
  }
  function cell(name, v, cls){ var diff = Math.abs(v - g.entry);
    return '<div><span class="mute">' + name + '</span><b class="' + cls + '">' + v.toFixed(2) + '</b>' + (diff ? '<span class="mute">' + (cls === "dn" ? "−" : "+") + diff.toFixed(2) + '$</span>' : '<span class="mute">' + esc(g.side) + '</span>') + '</div>'; }
  var h = '<div class="lvls grid3">' + cell("KIRISH", g.entry, "") + cell("SL (stop)", g.sl, "dn") + cell("TP1", g.tp1, "up") + (g.tp2 !== null ? cell("TP2", g.tp2, "up") : "") + (g.tp3 !== null ? cell("TP3", g.tp3, "up") : "");
  return h + '</div>';
}

function setupOf(d){ return (d.analysis && d.analysis.trade) || null; }
function analysisBox(a){
  if (!a) { return '<div class="sigbox">Tahlil uchun narx ma’lumoti hali yetarli emas.</div>'; }
  var t = a.trade, h = '<div class="sigbox"><div class="mute small">Xulosa (M5 bo‘yicha)</div>';
  if (t) {
        h += '<div class="' + (t.side === "BUY" ? "up" : "dn") + '"><b>' + t.side + ' TASDIQ</b></div>'
      + '<div class="small">M5 sham trend chizig‘ini yorib yopildi.' + (t.moved ? ' <b style="font-size:inherit">SL narx ortidan surildi: ' + t.sl.toFixed(2) + ' ga qo‘ying.</b>' : ' Narx 30 pips foydaga yursa, SL ortidan suriladi.') + '</div>'
      + '<div class="grid3"><div><span class="mute">KIRISH</span><b>' + t.entry.toFixed(2) + '</b></div><div><span class="mute">SL</span><b class="dn">' + t.sl.toFixed(2) + '</b></div><div><span class="mute">TP (chiqish)</span><b class="up">' + t.tp.toFixed(2) + '</b></div></div>';
  } else {
    h += '<div><b>Hozir kirish yo‘q</b></div><div>' + esc(a.why) + '</div>';
  }
  return h + '<div class="mute small">' + esc(a.time) + ' holatiga. Signal emas. Bu usul 2026-yil sentyabr–noyabr sinovida foyda bermagan.</div>' + signalLog(a.history) + '</div><div class="sigbox"><div class="mute small">🧪 Kanal + FVG sinovi (M15), signal emas. Faqat sizga ko‘rinadi.</div>' + signalLog(a.kanal) + '</div>';
}
function signalLog(x){
  if (!x) { return ""; }
  var n = x.count, other = (n.REV || 0) + (n.EXP || 0) + (n.BEKOR || 0), name = {TP: "✅ TP oldi", SL: "❌ SL oldi", TSL: "🔒 Surilgan SL", BE: "➖ Bezubitka", BEKOR: "🚫 Ochilmadi", REV: "⚠️ Teskari tasdiq", EXP: "⌛ Vaqt tugadi"};
  var h = '<div class="mute small" style="margin-top:14px">Signallar tarixi: jami ' + x.total + '</div>';
  if (!x.total) { return h + '<div class="small">Hali signal yozilmagan.</div>'; }
  h += '<div class="small"><b class="up">TP ' + (n.TP || 0) + '</b> · <b class="dn">SL ' + (n.SL || 0) + '</b> · surilgan SL ' + (n.TSL || 0) + ' · bezubitka ' + (n.BE || 0) + ' · boshqa ' + other + (n.OPEN ? ' · ochiq ' + n.OPEN : '') + '</div>';
  var net = Math.round(x.plus + x.minus);
  h += '<div class="grid3" style="margin:8px 0"><div><span class="mute">JAMI FOYDA</span><b class="up">+' + Math.round(x.plus) + ' pips</b></div><div><span class="mute">JAMI ZARAR</span><b class="dn">' + Math.round(x.minus) + ' pips</b></div><div><span class="mute">FARQI</span><b class="' + (net > 0 ? "up" : net < 0 ? "dn" : "") + '">' + (net > 0 ? "+" : "") + net + ' pips</b></div></div>';
  return h + x.items.map(function(r){
    var d = new Date(r.t * 1000), day = ("0" + d.getDate()).slice(-2) + "." + ("0" + (d.getMonth() + 1)).slice(-2), p = r.pips;
    return '<div class="small" style="display:flex;justify-content:space-between;gap:8px;padding:6px 0;border-top:1px solid var(--line)"><span>' + day + ' ' + hhmm(r.t) + ' · ' + r.side + ' ' + r.entry.toFixed(2) + '<br><span class="mute">SL ' + r.sl_pips + ' pips · TP ' + r.tp_pips + ' pips</span></span><b style="font-size:13px;white-space:nowrap" class="' + (p > 0 ? "up" : p < 0 ? "dn" : "") + '">'
      + (r.result ? name[r.result] + (p === null ? "" : " " + (p > 0 ? "+" : "") + Math.round(p) + " pips") : r.filled === null ? "⏳ Order kutyapti" : "⏳ Ochiq") + '</b></div>'; }).join("");
}

function ticker(d){
  var v = (d.candles || {})[st.tf] || [], all = v, stale = all.length && Date.now() / 1000 - all[all.length - 1][0] > st.tf * 60 + 300,
    h = '<div class="ticker"><div class="quote"><div><b>XAUUSD · M' + st.tf + '</b><span>Gold vs US Dollar</span><span><span class="dot' + (stale || past(d) || d.market_closed ? " off" : "") + '"></span>' + (past(d) ? "Yopilgan signal" : d.market_closed ? "Bozor yopiq" : stale ? "Narx yangilanmayapti" : "Jonli, daqiqalik") + ' · ' + esc(d.price_time || "") + '</span></div><strong>' + esc(d.price || "—") + '</strong></div>';
  var chart = chartSvg(d);
  h += '<div class="tfs">';
  h += tfChips();
  h += '<span class="grow"></span><button class="chip" data-z="out" aria-label="Uzoqlashtirish">−</button><button class="chip" data-z="in" aria-label="Yaqinlashtirish">+</button><button class="chip' + (st.big ? ' on' : '') + '" data-z="big" aria-label="Kattalashtirish">⛶</button></div>';
  if (st.mode === "an" && setupOf(d)) { var s0 = setupOf(d); h += '<div class="tasdiq ' + (s0.side === "BUY" ? "up" : "dn") + '">' + (s0.side === "BUY" ? "▲ " : "▼ ") + s0.side + ' TASDIQ · ' + hhmm(s0.t) + ' · ' + s0.entry.toFixed(2) + '</div>'; }
  if (v.length > 1) { h += '<div id="ohlc" class="mute">' + ohlc(st.shown.v[st.shown.v.length - 1]) + '</div>'; }
  h += '<div id="chartwrap"><div id="chartbox">' + chart + '</div>' + (v.length > 1 ? '<div id="axis" style="width:' + (58 / st.shown.w * 100).toFixed(1) + '%" aria-label="Narx shkalasi"></div>' : '') + '</div>';
  if (st.mode === "an") { return h + analysisBox(d.analysis) + '</div>'; }
  h += levels(d);
  var g = d.chart;
  if (g) {
    h += '<div class="sigbox"><div class="r1"><b class="' + (g.side === "BUY" ? "up" : "dn") + '">' + esc(g.side) + ' ' + g.entry.toFixed(2) + '</b><span class="small">' + esc(g.status) + '</span></div>'
      + (g.zone_lo !== null ? '<div>Kirish zonasi: ' + g.zone_lo.toFixed(2) + ' – ' + g.zone_hi.toFixed(2) + '</div>' : '')
      + '<div class="mute small">#' + esc(g.id) + ' · ' + esc(g.time) + '</div></div>';
  }
  if (st.sig) { h += (d.locked ? '<div class="sigbox">🔒 Signal darajalari faqat obunachilar uchun.<button class="btn" data-tab="plans">Obuna bo‘lish</button></div>' : '') + '<button class="btn ghost" data-live="1">Hozirgi grafikka qaytish</button>'; }
  return h + '</div>';
}

function howCard(n){
  var h = '<div class="card"><b>Qanday ishlaydi</b>';
  HOW[n].forEach(function(x, i){ h += '<div class="step"><i>' + (i + 1) + '</i><span>' + esc(x) + '</span></div>'; });
  return h + '</div>';
}

function isOn(d, n){ return d[["cloud", "scalp", "razgon", "ote"][n - 1]].status === "on"; }

function chartTabs(){
  var h = '<div class="tfs">';
  [["tv", "TradingView"], ["sig", "Signal grafigi"]].concat(st.robot && st.robot.analysis !== undefined ? [["an", "📐 Tahlil"]] : []).forEach(function(m){ h += '<button class="chip' + (st.mode === m[0] ? ' on' : '') + '" data-mode="' + m[0] + '">' + m[1] + '</button>'; });
  return h + '</div>';
}

function mountTv(){
  var box = document.getElementById("tvbox");
  if (!box) { return; }
  var sc = document.createElement("script");
  sc.src = "https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js"; sc.async = true;
  sc.innerHTML = JSON.stringify({autosize: true, symbol: "OANDA:XAUUSD", interval: st.tf, timezone: "__TZ__", theme: "dark", style: "1", locale: "en", allow_symbol_change: false, save_image: false, support_host: "https://www.tradingview.com"});
  box.firstChild.appendChild(sc);
}

function tvLevels(d){
  var g = d.chart, h = levels(d);
  if (g) { h += '<div class="sigbox"><div class="r1"><b class="' + (g.side === "BUY" ? "up" : "dn") + '">' + esc(g.side) + ' ' + g.entry.toFixed(2) + '</b><span class="small">' + esc(g.status) + '</span></div><div class="mute small">#' + esc(g.id) + ' · ' + esc(g.time) + '</div></div>'; }
  return h + '<div class="mute small" style="padding:6px 14px">Signal darajalari bot narxi bo‘yicha. TradingView narxidan biroz farq qilishi mumkin.</div>';
}

function terminalHome(d){
  var tv = st.mode === "tv", rest = tv ? '<div class="ticker">' + tvLevels(d) + '</div>' : '';
  if (tv && document.getElementById("tvbox")) { document.getElementById("below").innerHTML = rest; return; }
  view.innerHTML = chartTabs() + (tv
    ? '<div class="tfs" style="margin:10px 12px 0;align-items:center">' + tfChips() + '<span class="grow"></span>' + (d.market_closed ? '<span class="mute small">Bozor yopiq</span>' : '<span class="mute small">Sham yopilishiga</span><b id="left">' + left() + '</b>') + '</div><div id="tvbox"><div class="tradingview-widget-container" style="height:100%;width:100%"><div class="tradingview-widget-container__widget" style="height:100%;width:100%"></div></div></div><div class="small" style="line-height:26px;text-align:center"><a class="mute" href="https://www.tradingview.com/" target="_blank" rel="noopener">TradingView grafigi</a></div>'
    : ticker(d)) + '<div id="below">' + rest + '</div>';
  if (tv) { mountTv(); }
}

function robotList(d){
  var h = '<div class="duo">';
  [2, 1, 3].forEach(function(n){ h += '<div class="pic' + (n === 1 ? ' mid' : '') + '" style="--bc:' + BOTS[n].c + '" data-bot="' + n + '"><span>' + art(n) + '</span><b>' + BOTS[n].name + '</b></div>'; });
  h += '</div><div class="card"><div class="r1"><b>ROBOTLAR</b><span class="mute small">HOLAT</span></div><table class="bots" style="margin-top:8px">';
  [1, 2, 3, 4].forEach(function(n){ var b = BOTS[n];
    h += '<tr data-bot="' + n + '"><td style="width:74px"><span class="ava">' + art(n, true) + '</span></td><td><b>' + b.name + '</b><div class="mute small">' + b.line + '</div></td><td class="small">' + (isOn(d, n) ? '<span class="up">● ULANGAN</span>' : '<span class="mute">○ ULANMAGAN</span>') + ' ›</td></tr>'; });
  h += '</table></div><div style="margin:0 14px"><button class="btn" data-bot="1" data-go="connect">Ulash</button></div>';
  return h + '<div class="card"><b>VIDEO: HISOBNI ULASH</b><video controls playsinline preload="metadata" poster="/video/ulash.jpg?v=8" src="/video/ulash.mp4?v=8" style="width:100%;margin-top:12px;border-radius:4px;background:#000"></video></div>'
    + '<div class="card mute small">Savdo xavfli: pulingizni yo‘qotishingiz mumkin. O‘tgan natija kelajakdagi foydani kafolatlamaydi.</div>';
}

function signalCards(d){
  var s = d.signal, h = "";
  var states = {
    open: ["Signal ochiq", "TP yoki SL bo‘lguncha yangi signal berilmaydi."],
    expected: [d.expected ? d.expected + " signal kutilyapti" : "Signal kutilyapti", "Narx muhim zonaga yaqinlashdi, tasdiq kutilmoqda."],
    searching: ["Bozor kuzatilyapti", "Strategiyaga mos holat qidirilmoqda."],
    closed: ["Robot dam olyapti", "Signal vaqti tugagan yoki dam olish kuni."],
    no_data: ["Narx kutilyapti", "Yangi narx kelishi bilan kuzatuv davom etadi."]
  };
  var cur = states[d.state];
  h += '<div class="card hero"><span class="tag">Hozir</span><h2>' + esc(cur[0]) + '</h2><div class="mute">' + esc(cur[1]) + '</div></div>';
  if (s) {
    var buy = s.side === "BUY";
    h += '<div class="card"><div class="r1"><span class="' + (buy ? "up" : "dn") + ' pn">' + esc(s.side) + ' ' + esc(s.entry) + '</span><span class="mute small">#' + esc(s.id) + ' · ' + esc(s.time) + '</span></div><ul>'
      + (s.zone ? '<li>Kirish zonasi: ' + esc(s.zone) + '</li>' : '') + '<li>SL: ' + esc(s.sl) + '</li>';
    s.tps.forEach(function(v, i){ h += '<li>TP' + (i + 1) + ': ' + esc(v) + '</li>'; });
    h += '</ul>' + (s.dolivka ? '<div class="mute small" style="margin-top:8px">➕ Dolivka signali berilgan.</div>' : '') + '<button class="btn" data-sig="' + esc(s.id) + '">📈 Terminalda ko‘rish</button></div>';
  }
  if (d.locked) { h += '<div class="card">🔒 Signal darajalari faqat obunachilar uchun.<button class="btn" data-tab="plans">Obuna bo‘lish</button></div>'; }
  return h;
}

function rulesCard(d){
  return '<div class="card"><b>Strategiya qoidalari</b><ul><li>SL: ' + esc(d.rules.sl) + '. TP: ' + esc(d.rules.tp) + '.</li><li>Muhim USD yangiligidan 30 daqiqa oldin va keyin texnik signal yo‘q.</li><li>Kuniga 3 ta SL dan keyin texnik signal to‘xtaydi.</li><li>Sinovda (2024–2026 narxlari) bu usul nolga yaqin, ozgina zararda chiqqan.</li><li>Bir vaqtda bitta signal.</li></ul><div class="mute small" style="margin-top:8px">Bu moliyaviy maslahat emas.</div></div>';
}

function loadStats(){
  var n = st.bot;
  api("/api/robot/stats", {bot: n}).then(function(r){ st.live[n] = r; if (st.tab === "robot" && st.bot === n && !grab && !/^(INPUT|SELECT)$/.test((document.activeElement || {}).tagName)) { renderRobot(); } }).catch(function(){});
}
function money(v){ return v === null || v === undefined ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + "$" + Math.abs(v).toFixed(2); }
function tone(v){ return v > 0 ? "up" : v < 0 ? "dn" : ""; }
function stageSvg(){
  var h = '<svg viewBox="0 0 360 390" preserveAspectRatio="xMidYMid slice"><path d="M0 200C40 200 50 130 90 138S140 175 180 92S250 60 275 140S330 150 360 118V390H0Z" fill="var(--bc)" fill-opacity=".13" stroke="var(--bc)" stroke-width="2.5"/><path d="M0 262C50 250 70 200 120 214S200 250 240 205S320 225 360 196V390H0Z" fill="var(--bc)" fill-opacity=".1"/><g class="tk">';
  [[1, 0], [-1, 360]].forEach(function(side){
    for (var i = 0; i < 17; i++) { var a = (-24 + i * 5.4) * Math.PI / 180, x = 180 - Math.cos(a) * 172, y = 300 - Math.sin(a) * 175, x2 = 180 - Math.cos(a) * 146, y2 = 300 - Math.sin(a) * 149;
      if (side[0] < 0) { x = 360 - x; x2 = 360 - x2; }
      h += '<line x1="' + x.toFixed(1) + '" y1="' + y.toFixed(1) + '" x2="' + x2.toFixed(1) + '" y2="' + y2.toFixed(1) + '"' + (i < 11 ? ' class="lit" style="animation-delay:-' + (i * .15).toFixed(2) + 's"' : '') + '/>'; }
  });
  return h + '</g></svg>';
}
function hero(d, n){
  var on = isOn(d, n), r = st.live[n], b = BOTS[n], text = "Robot ulanmagan";
  if (on) { text = r && r.open && r.open.length ? "Savdo ochiq: " + r.open[0].side + " " + money(r.open[0].profit) : "Kirish sharti kutilmoqda…"; }
  return '<div class="stage' + (on ? " live" : "") + '" style="--bc:' + b.c + ';--bg2:' + b.c2 + '">' + stageSvg() + '<div class="who"><img src="/video/' + b.name.toLowerCase() + '.webp?v=1" alt="" draggable="false"><canvas width="306" height="330"></canvas></div><span class="tag1">' + b.name + ' #' + n + '</span><span class="tag2">' + (on ? "ISHLAYAPTI" : "O‘CHIQ") + ' <b>●</b></span></div>'
    + '<div class="status">' + (on ? '<u><i></i><i></i><i></i></u>' : '') + '<em>&gt;</em>' + esc(text) + '</div>';
}
function emptyStats(r){
  if (!r) { return '<div class="card mute">Yuklanmoqda…</div>'; }
  if (!r.connected) { return '<div class="card mute">Bu yerda telefondan ulangan MT5 hisobingizdagi haqiqiy savdolar chiqadi. Hozircha robot ulanmagan.</div>'; }
  if (r.failed) { return '<div class="card mute">Hisobdan ma’lumot olinmadi. Birozdan keyin qayta urinib ko‘ring.</div>'; }
  return "";
}
function statsPane(n){
  var r = st.live[n], empty = emptyStats(r), x = empty ? null : r.stats[st.period];
  var h = '<div class="stitle">UMUMIY STATISTIKA</div><div class="per">';
  [["day","KUN"],["week","HAFTA"],["month","OY"],["all","1 YIL"]].forEach(function(p){ h += '<button class="' + (st.period === p[0] ? 'on' : '') + '" data-period="' + p[0] + '">' + p[1] + '</button>'; });
  h += '</div>';
  if (empty) { return h + empty; }
  var tile = function(label, value, cls, box){ return '<div class="' + (box || "") + '"><span>' + label + '</span><b class="' + (cls || "") + '">' + value + '</b></div>'; };
  return h + '<div class="tiles">' + tile("SAVDOLAR", x.count) + tile("MUVAFFAQIYATLI", x.win === null ? "—" : x.win + "%", x.win >= 50 ? "up" : "")
    + tile("SOF NATIJA", money(x.profit), tone(x.profit), x.profit > 0 ? "hl" : "") + tile("AYLANMA", x.lots + " lot", "cy")
    + tile("O‘RTACHA SAVDO", money(x.avg), tone(x.avg)) + tile("MIN / MAX", x.count ? money(x.min) + " / " + money(x.max) : "—") + '</div>'
    + '<div class="card mute small">MT5 hisobingizdagi yopilgan savdolar, komissiya bilan. O‘tgan natija kelajakdagi foydani kafolatlamaydi.</div>';
}
function tradesPane(n){
  var r = st.live[n], empty = emptyStats(r);
  if (empty) { return empty + (r && !r.connected ? '<div style="margin:0 14px 12px"><button class="btn" data-pane="connect">' + BOTS[n].name + ' ni ulash</button></div>' : ''); }
  var row = function(t, mid){ return '<div class="deal"><i class="coin">Au</i><span class="s">' + esc(t.symbol) + ' <b class="' + (t.side === "BUY" ? "up" : "dn") + '">' + (t.side === "BUY" ? "▲" : "▼") + '</b><br><small>' + esc(t.lot) + ' lot</small></span><small>' + mid + '</small><b class="r ' + tone(t.profit) + '">' + money(t.profit) + '</b></div>'; };
  var h = "";
  r.open.forEach(function(t){ h += row(t, '<span class="up">Savdoda…</span>'); });
  r.trades.forEach(function(t){ h += row(t, esc(t.time)); });
  return h || '<div class="card mute">Hali bu robot savdosi yo‘q.</div>';
}
function panelTabs(n){
  var r = st.live[n], eq = r && typeof r.equity === "number" ? "$" + Math.round(r.equity) : "—";
  var h = '<div class="ptabs">';
  [["chat","💬 SUHBAT"],["trades","⇅ SAVDO"],["stats","▮ STATISTIKA"],["connect","HISOB <b>" + eq + "</b>"]].forEach(function(p){ h += '<button class="' + (st.pane === p[0] ? 'on' : '') + '" data-pane="' + p[0] + '">' + p[1] + '</button>'; });
  return h + '</div>';
}

var HELLO = __HELLO__;
// bitta pleyer: Telegram ovozga faqat tugma bosilgandan keyin ruxsat beradi
var player = new Audio();
var QUIET = "data:audio/wav;base64,UklGRiYAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQIAAAAAAA==";
var loud = [], shownO = 0, frame = 0;
// ovoz balandligi oldindan o‘lchanadi (har 50 ms), og‘iz shunga qarab ochiladi
function measure(src){
  var Ctx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
  loud = [];
  if (!Ctx || src === QUIET) { return; }
  fetch(src).then(function(r){ return r.arrayBuffer(); }).then(function(raw){
    return new Promise(function(ok, no){ new Ctx(1, 1, 44100).decodeAudioData(raw, ok, no); });
  }).then(function(buf){
    var x = buf.getChannelData(0), n = Math.floor(buf.sampleRate / 20), out = [], top = 0.01;
    for (var i = 0; i < x.length; i += n) { var sum = 0, end = Math.min(x.length, i + n); for (var j = i; j < end; j++) { sum += x[j] * x[j]; } var v = Math.sqrt(sum / (end - i)); top = Math.max(top, v); out.push(v); }
    if (player.getAttribute("src") === src) { loud = out.map(function(v){ return Math.min(1, v / top * 1.4); }); }
  }).catch(function(){});
}
// pastki lab va iyakni rasmning o‘zidan pastga suradi (rasm koordinatalari: 702x931)
function lips(who, o){
  var c = who.querySelector("canvas"), img = who.querySelector("img");
  if (!c || !img.complete || !img.naturalWidth) { return; }
  var g = c.getContext("2d"), X = 300, Y = 395, W = 102, H = 110, K = 3;
  g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, c.width, c.height);
  if (o < 0.02) { return; }
  g.setTransform(K, 0, 0, K, -X * K, -Y * K);
  function part(x, w, sy, sh, dy, dh){ g.drawImage(img, x, sy, w, sh, x, dy, w, dh); }
  for (var x = 308; x < 393; x += 0.5) {
    var t = (x + 0.25 - 350.5) / 43, d = o * 11 * Math.pow(Math.max(0, 1 - t * t), 0.7), lip = 413 - 3 * t * t;
    part(x, 0.7, lip, 432 - lip, lip + d, 432 - lip);            // pastki lab
    part(x, 0.7, 432, 68, 432 + d, 68 - d);                      // iyak
    if (d > 0.3) {                                               // og‘iz ichi
      var in_ = g.createLinearGradient(0, lip, 0, lip + d);
      in_.addColorStop(0, "#0c0506"); in_.addColorStop(1, "#2a1511");
      g.fillStyle = in_; g.fillRect(x, lip - 0.4, 0.7, d + 0.8);
    }
  }
}
function talk(){
  var who = document.querySelector(".stage .who"), t = player.currentTime, on = !player.paused && !player.ended && player.getAttribute("src") !== QUIET;
  // o‘lchab bo‘lmasa, taxminiy harakat
  var want = !on ? 0 : loud.length ? loud[Math.floor(t * 20)] || 0 : Math.abs(Math.sin(t * 11) * Math.sin(t * 3.7));
  shownO += (want - shownO) * 0.45;
  if (who) {
    lips(who, shownO);
    who.style.setProperty("--y", (on ? Math.sin(t * 5) * 3 - shownO * 3 : 0).toFixed(1) + "px");
    who.style.setProperty("--r", (on ? Math.sin(t * 2.3) * 1.1 : 0).toFixed(2) + "deg");
  }
  frame = on || shownO > 0.01 ? requestAnimationFrame(talk) : 0;
}
player.addEventListener("playing", function(){ if (!frame) { talk(); } });
function play(src){ if (st.mute) { return; } player.src = src; measure(src); var p = player.play(); if (p && p.catch) { p.catch(function(){}); } }
function hush(){ player.pause(); }
// ---- qo‘ng‘iroq: mikrofon ochiq turadi, gap tugaganda yuboriladi, robot gapirayotganda eshitilmaydi
var call = null;
var CALLTXT = {wait:"⏳ Ulanyapman…", listen:"🎙 Gapiring, eshityapman", think:"💭 O‘ylayapman…", speak:"🔊 Gapiryapman", end:"👋 Xayr", sleep:"💤 «Ey AI» deng, shu yerdaman"};
function callState(s){
  if (!call) { return; }
  call.state = s; call.since = Date.now(); call.buf = []; call.pre = []; call.voiced = 0; call.quiet = 0;
  var el = document.getElementById("callst"); if (el) { el.textContent = CALLTXT[s]; }
}
function endCall(note){
  if (!call) { return; }
  var c = call; call = null; hush();
  if (c.stream) { c.stream.getTracks().forEach(function(t){ t.stop(); }); }
  if (c.node) { c.node.disconnect(); c.src.disconnect(); }
  if (c.ctx) { c.ctx.close(); }
  st.callNote = note || ""; renderRobot();
}
function after(c){ if (c.next === "end") { endCall("Suhbat tugadi."); } else { callState(c.next); } }
function say(src, next){ if (!call) { return; } call.next = next; callState("speak"); play(src); }
function spoken(){
  if (!call || call.state !== "speak" || player.getAttribute("src") === QUIET) { return; }
  var c = call; setTimeout(function(){ if (call === c && c.state === "speak") { after(c); } }, 350);
}
player.addEventListener("ended", spoken);
player.addEventListener("error", spoken);
function startCall(){
  var Ctx = window.AudioContext || window.webkitAudioContext;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !Ctx) { st.callNote = "Bu telefonda mikrofon ishlamadi. Pastga yozib so‘rang."; renderRobot(); return; }
  st.mute = false; st.callNote = ""; play(QUIET);
  var c = call = {bot: st.bot, state: "wait", since: Date.now(), floor: 0.005, buf: [], pre: [], voiced: 0, quiet: 0, ctx: new Ctx()};
  renderRobot();
  navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}}).then(function(stream){
    if (call !== c) { stream.getTracks().forEach(function(t){ t.stop(); }); return; }
    c.stream = stream; c.ctx.resume();
    c.src = c.ctx.createMediaStreamSource(stream); c.node = c.ctx.createScriptProcessor(4096, 1, 1);
    c.node.onaudioprocess = function(e){ hear(c, e.inputBuffer.getChannelData(0)); };
    c.src.connect(c.node); c.node.connect(c.ctx.destination);
    say("/say/open", "listen");
    var s = document.querySelector(".stage"); if (s) { s.scrollIntoView({behavior: "smooth"}); }
  }).catch(function(){ if (call === c) { endCall("Mikrofonga ruxsat berilmadi. Telefon sozlamalarida Telegramga mikrofonni yoqing."); } });
}
function hear(c, x){
  if (call !== c) { return; }
  if (document.hidden || st.tab !== "robot" || st.bot !== c.bot || st.pane !== "chat") { endCall(); return; }
  var idle = (Date.now() - c.since) / 1000;
  if (c.state === "speak" && idle > 60) { after(c); return; }
  if (c.state !== "listen" && c.state !== "sleep") { return; }
  var sum = 0, sec = x.length / c.ctx.sampleRate;
  for (var i = 0; i < x.length; i++) { sum += x[i] * x[i]; }
  var v = Math.sqrt(sum / x.length), talking = v > Math.max(0.018, c.floor * 3);
  var part = new Float32Array(x);
  if (!c.buf.length && !talking) {
    c.floor = c.floor * 0.9 + v * 0.1; c.pre = c.pre.concat([part]).slice(-3);
    if (c.state === "listen" && idle > 25) { say("/say/bye", "sleep"); }
    else if (c.state === "sleep" && idle > 180) { endCall("Suhbat tugadi. Savol bo‘lsa yana bosing."); }
    return;
  }
  if (!c.buf.length) { c.buf = c.pre.slice(); c.len = 0; }
  c.buf.push(part); c.len += sec;
  if (talking) { c.voiced += sec; c.quiet = 0; } else { c.quiet += sec; }
  if (c.quiet < 1.1 && c.len < 15) { return; }
  var parts = c.buf, voiced = c.voiced;
  c.buf = []; c.pre = []; c.voiced = 0; c.quiet = 0;
  if (c.len >= 15) { c.floor = Math.max(c.floor, v); }   // doimiy shovqin
  if (voiced >= 0.25) { sendVoice(c, wav16(parts, c.ctx.sampleRate)); }
}
// 16 kHz mono WAV, base64
function wav16(parts, rate){
  var n = 0; parts.forEach(function(p){ n += p.length; });
  var all = new Float32Array(n), o = 0; parts.forEach(function(p){ all.set(p, o); o += p.length; });
  var step = rate / 16000, m = Math.floor(n / step), v = new DataView(new ArrayBuffer(44 + m * 2));
  function str(at, s){ for (var i = 0; i < s.length; i++) { v.setUint8(at + i, s.charCodeAt(i)); } }
  str(0, "RIFF"); v.setUint32(4, 36 + m * 2, true); str(8, "WAVEfmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data"); v.setUint32(40, m * 2, true);
  for (var i = 0; i < m; i++) { var a = Math.floor(i * step), b = Math.max(a + 1, Math.floor((i + 1) * step)), s = 0; for (var j = a; j < b && j < n; j++) { s += all[j]; } v.setInt16(44 + i * 2, Math.max(-1, Math.min(1, s / (b - a))) * 32767, true); }
  var bytes = new Uint8Array(v.buffer), bin = "";
  for (var k = 0; k < bytes.length; k += 32768) { bin += String.fromCharCode.apply(null, bytes.subarray(k, k + 32768)); }
  return btoa(bin);
}
function sendVoice(c, audio){
  var asleep = c.state === "sleep", since = c.since;
  callState("think");
  api("/api/robot/call", {bot: c.bot, audio: audio, standby: asleep}).then(function(r){
    if (call !== c) { return; }
    if (r.what === "ignore") { callState(asleep ? "sleep" : "listen"); if (asleep) { c.since = since; } return; }
    if (r.what === "wake") { say("/say/wake", "listen"); return; }
    if (r.what === "bye") { say("/say/bye", "sleep"); return; }
    if (r.what === "end") { say("/say/end", "end"); return; }
    (st.chat[c.bot] = st.chat[c.bot] || []).push([r.question, r.answer]); renderRobot();
    if (r.audio) { say("data:audio/mpeg;base64," + r.audio, "listen"); } else { callState("listen"); }
  }).catch(function(e){ if (call === c) { endCall(e.message); } });
}
function callBox(){
  return '<div style="margin:10px 12px 0">' + (call
    ? '<div id="callst" style="text-align:center;font-weight:800;margin-bottom:8px">' + CALLTXT[call.state] + '</div><button class="btn ghost" data-hang="1" style="border-color:#ff5c6c;color:#ff5c6c">✕ Suhbatni tugatish</button>'
    : '<button class="btn" data-call="1">📞 Gaplashish</button>' + (st.callNote ? '<div class="mute small" style="margin-top:6px">' + esc(st.callNote) + '</div>' : '')) + '</div>';
}
var ASKS = ["Qanday ishlaysan?", "Qanday ulayman?", "Xavfi qanday?", "Muammom bor"];
function chatPane(n){
  var log = st.chat[n] || [], bub = function(text, me){ return '<div style="margin:8px 12px;display:flex;justify-content:' + (me ? "flex-end" : "flex-start") + '"><div style="max-width:85%;padding:10px 13px;border-radius:14px;white-space:pre-wrap;overflow-wrap:anywhere;border:1px solid var(--line);background:' + (me ? "#1b2a63" : "#0c0d10") + '">' + esc(text) + '</div></div>'; };
  var h = callBox() + '<div style="margin:8px 12px 0;display:flex;gap:6px;justify-content:flex-end"><button class="chip" data-hear="1">▶ Salomni eshitish</button><button class="chip" data-mute="1">' + (st.mute ? "🔇 Ovoz o‘chiq" : "🔊 Ovoz yoqiq") + '</button></div>' + bub(HELLO[n], false);
  log.forEach(function(m){ h += bub(m[0], true) + bub(m[1] === null ? "Yozyapman…" : m[1], false); });
  h += '<div style="margin:4px 12px;display:flex;flex-wrap:wrap;gap:6px">';
  ASKS.forEach(function(q){ h += '<button class="chip" data-ask="' + q + '">' + q + '</button>'; });
  return h + '</div><div style="margin:8px 12px;display:flex;gap:8px"><input id="chat" maxlength="500" placeholder="Xabar yozing" value="' + esc(st.draft) + '" style="flex:1;min-width:0;padding:12px;border-radius:14px;border:1px solid var(--line);background:#0c0d10;color:var(--text);font:inherit;font-size:16px"><button class="chip on" data-send="1" aria-label="Yuborish">➤</button></div>'
    + '<div class="mute small" style="margin:0 12px 10px">Javobni sunʼiy intellekt yozadi. Suhbatni admin ko‘rishi mumkin.</div>';
}
function sendChat(text){
  var n = st.bot, log = st.chat[n] = st.chat[n] || [];
  text = text.trim();
  if (!text || (log.length && log[log.length - 1][1] === null)) { return; }
  var m = [text, null]; log.push(m); st.draft = ""; renderRobot();
  play(QUIET);
  var shown = function(){ return st.tab === "robot" && st.bot === n && st.pane === "chat"; };
  var done = function(a){ m[1] = a; if (shown()) { renderRobot(); } };
  api("/api/robot/chat", {bot: n, text: text, voice: !st.mute}).then(function(r){ done(r.answer); if (r.audio && shown()) { var src = "data:audio/mpeg;base64," + r.audio; if (call) { say(src, "listen"); } else { play(src); } } }).catch(function(e){ done(e.message); });
}
document.addEventListener("keydown", function(e){ if (e.key === "Enter" && e.target.id === "chat") { sendChat(e.target.value); } });

function renderRobot(){
  var d = st.robot, n = st.bot, term = st.tab === "terminal", key = st.tab + ":" + n + ":" + st.pane, h;
  view.className = st.view === key ? "" : "in"; st.view = key;
  document.body.classList.toggle("term", term);
  if (term) { terminalHome(d); return; }
  if (!n) { view.innerHTML = robotList(d); return; }
  var b = BOTS[n];
  h = '<button class="back" data-bot="0" aria-label="Yopish">✕</button>' + hero(d, n) + '<div class="panel">' + panelTabs(n);
  if (st.pane === "chat") {
    h += chatPane(n);
  } else if (st.pane === "stats") {
    h += statsPane(n);
  } else if (st.pane === "trades") {
    h += tradesPane(n);
  }
  if (st.pane === "trades" || st.pane === "stats") { h += '</div><div style="margin:0 12px"><button class="btn ghost" data-pane="how">Robot qanday ishlaydi</button></div>'; }
  else { h += '</div>'; }
  if (st.pane === "how") {
    h += (n === 1 ? signalCards(d) : '') + howCard(n) + (n === 1 ? rulesCard(d) : '') + '<div style="margin:0 14px"><button class="btn" data-pane="connect">' + b.name + ' ni ulash</button></div>';
  } else if (st.pane === "connect" && n === 1) {
    h += cloudCard(d.cloud, d.mt5) + mt5Card(d.mt5);
  } else if (st.pane === "connect") {
    var kind = {2:"scalp", 3:"razgon", 4:"ote"}[n];
    h += scalpCard(d[kind], kind) || '<div class="card">' + b.name + ' ni ulash uchun avval AURUM bo‘limida hisobingizni tasdiqlating.<button class="btn" data-bot="1">Hisobni tasdiqlatish</button></div>';
  }
  view.innerHTML = h;
}

function statusCard(d){
  if (d.status.active) {
    return '<div class="card ok">✅ Faol obuna: <b>' + esc(d.status.plan) + '</b><br><span class="mute">' + esc(d.status.expires) + ' gacha · ' + esc(d.status.days_left) + ' kun qoldi</span></div>';
  }
  return '<div class="card"><span class="mute">Hozircha faol obunangiz yo‘q.</span></div>';
}

function renderPlans(){
  var d = st.plans, h = "";
  h += '<div class="card hero"><span class="tag">Signal obunasi</span><h2>Avtomatik signallar</h2><div class="mute">Kirish zonasi, SL va TP, kirishdan oldingi ogohlantirish, news signal va natija xabarlari: hammasi shu bot ichida.</div></div>';
  h += statusCard(d);
  d.plans.forEach(function(p){
    h += '<div class="card"><div class="row"><div><div class="pn">' + esc(p.icon) + ' ' + esc(p.name) + '</div><div class="mute">' + esc(Math.round(p.days / 30)) + ' oy · kuniga ' + esc(p.cap) + ' tagacha signal</div></div><div class="price">' + esc(p.price) + '</div></div>'
      + '<ul><li>Avtomatik BUY/SELL signallar</li><li>Kirish zonasi, SL, TP1 / TP2 / TP3</li><li>News signal hamma tarifda</li></ul>'
      + '<button class="btn" data-buy="' + esc(p.id) + '">Obuna bo‘lish</button></div>';
  });
  if (!d.paywall) { h += '<div class="card mute small">Hozircha signallar hamma uchun ochiq.</div>'; }
  if (st.pay) {
    h += '<div class="card" id="paybox"><b>💳 To‘lov: ' + esc(st.pay.plan) + ' (' + esc(st.pay.price) + ')</b><pre>' + esc(st.pay.pay_info) + '</pre>'
      + '<div class="mute small">To‘lovdan keyin <b>chek skrinshotini botga rasm qilib yuboring</b>. Admin tasdiqlagach obuna faollashadi.</div>'
      + '<button class="btn" data-close="1">Botga qaytish</button></div>';
  }
  view.innerHTML = h;
  if (st.pay) { var pb = document.getElementById("paybox"); if (pb && pb.scrollIntoView) { pb.scrollIntoView({behavior:"smooth", block:"center"}); } }
}

function renderHistory(){
  var d = st.hist, h = "", i;
  h += '<div class="chips">';
  NEWS.forEach(function(n){ h += '<button class="chip' + (st.code === n[0] ? ' on' : '') + '" data-code="' + esc(n[0]) + '">' + esc(n[1]) + '</button>'; });
  h += '</div><div class="seg"><button class="chip' + (st.years === 1 ? ' on' : '') + '" data-years="1">1 yil</button><button class="chip' + (st.years === 5 ? ' on' : '') + '" data-years="5">5 yil</button></div>';
  if (!d.rows.length) {
    h += '<div class="card"><b>Hozircha real yozuv yo‘q</b><p class="mute">Bot har bir muhim USD yangiligidan keyin narx harakatini (yurish va otkat, pip) avtomatik yozib boradi. O‘tgan yillar yozuvlari bozor yopiq kunlarda asta-sekin qo‘shiladi. Raqamlar to‘qib chiqarilmaydi: faqat haqiqiy yozuvlar ko‘rsatiladi.</p></div>';
    view.innerHTML = h; return;
  }
  var s = d.summary;
  h += '<div class="grid">'
    + '<div class="stat"><span class="mute small">Yozuvlar</span><b>' + esc(s.n) + '</b></div>'
    + '<div class="stat"><span class="mute small">O‘rtacha yurish</span><b>' + esc(s.avg_move) + ' pip</b></div>'
    + '<div class="stat"><span class="mute small">O‘rtacha otkat</span><b>' + esc(s.avg_otkat) + ' pip</b></div>'
    + '<div class="stat"><span class="mute small">Yo‘nalish ▲ / ▼</span><b>' + esc(s.up) + ' / ' + esc(s.dn) + '</b></div></div>';
  h += '<div class="card" style="margin-top:12px"><button class="btn" style="margin-top:0" data-pdf="1">📄 PDF ni chatga yuborish</button></div>';
  var rows = d.rows;
  for (i = 0; i < rows.length; i++) {
    var r = rows[i];
    h += '<div class="card item"><div class="r1"><span>' + esc(r.date) + ' · <b>' + esc(r.label) + '</b></span><span class="' + (r.dir === "▲" ? "up" : "dn") + '">' + esc(r.dir) + ' ' + esc(r.move) + ' pip</span></div>'
      + '<div class="mute small">' + esc(r.price) + ' → ' + esc(r.peak) + ' → ' + esc(r.back) + ' · otkat ' + esc(r.otkat) + ' pip (' + esc(r.pct) + ')</div></div>';
  }
  h += '<div class="card"><b>' + esc(st.years) + ' yil: jami ' + esc(s.n) + ' ta yangilik</b><div style="margin-top:8px"><span class="up">BUY (narx ko‘tarildi): ' + esc(s.up) + ' ta</span><br><span class="dn">SELL (narx tushdi): ' + esc(s.dn) + ' ta</span></div>'
    + '<div class="mute small" style="margin-top:8px">Yozuvlar ' + esc(s.since) + ' dan beri. Bu yangilikdan keyingi haqiqiy narx yo‘nalishi, bot signallari emas.</div></div>';
  view.innerHTML = h;
}

function renderProfile(){
  var d = st.plans, h = statusCard(d);
  h += referralBlock();
  h += '<div class="card"><b>Qanday ishlaydi</b><ul><li>Tarifni tanlang va to‘lovni amalga oshiring.</li><li>Chek skrinshotini botga yuboring.</li><li>Admin tasdiqlagach signallar avtomatik keladi.</li></ul></div>';
  h += '<div class="card"><button class="btn" style="margin-top:0" data-close="1">Botga qaytish</button></div>';
  view.innerHTML = h;
}

function referralBlock(){
  var r = st.ref, h = "";
  if (!r) { return ""; }
  h += '<div class="card hero"><span class="tag">Referal</span><h2>5 ta do‘st = +1 oy Start</h2><div class="mute">Faqat server/baza orqali tasdiqlangan yangi foydalanuvchilar hisoblanadi. O‘z-o‘zini taklif qilish yoki yolg‘on ma’lumot o‘tmaydi.</div></div>';
  h += '<div class="grid">'
    + '<div class="stat"><span class="mute small">Tasdiqlangan</span><b>' + esc(r.verified) + ' / ' + esc(r.goal) + '</b></div>'
    + '<div class="stat"><span class="mute small">Qolgan</span><b>' + esc(r.left) + ' ta</b></div>'
    + '<div class="stat"><span class="mute small">Olingan bonus</span><b>' + esc(r.bonuses) + ' oy</b></div>'
    + '<div class="stat"><span class="mute small">Tarif</span><b>Start</b></div></div>';
  h += '<div class="card"><b>Sizning referal havolangiz</b><pre>' + esc(r.link) + '</pre>'
    + '<button class="btn" data-copy="' + esc(r.link) + '">📋 Havolani nusxalash</button></div>';
  return h;
}

function render(){
  if (st.tab === "plans" && st.plans) { renderPlans(); }
  else if (st.tab === "history" && st.hist) { renderHistory(); }
  else if (st.tab === "profile" && st.plans && st.ref) { renderProfile(); }
}

document.addEventListener("click", function(e){
  var t = e.target.closest("[data-tab],[data-buy],[data-code],[data-years],[data-pdf],[data-copy],[data-close],[data-retry],[data-reg],[data-ea],[data-broker],[data-on],[data-off],[data-edit],[data-son],[data-soff],[data-bot],[data-pane],[data-call],[data-hang],[data-tf],[data-sig],[data-live],[data-z],[data-mode],[data-period],[data-lot],[data-ro],[data-ask],[data-send],[data-hear],[data-mute]");
  if (!t) { return; }
  if (t.hasAttribute("data-tab")) { hush(); setTab(t.getAttribute("data-tab")); }
  else if (t.hasAttribute("data-ask")) { sendChat(t.getAttribute("data-ask")); }
  else if (t.hasAttribute("data-send")) { sendChat(st.draft); }
  else if (t.hasAttribute("data-call")) { startCall(); }
  else if (t.hasAttribute("data-hang")) { endCall(); }
  else if (t.hasAttribute("data-hear")) { st.mute = false; play("/voice/" + st.bot); renderRobot(); }
  else if (t.hasAttribute("data-mute")) { st.mute = !st.mute; if (st.mute) { hush(); } renderRobot(); }
  else if (t.hasAttribute("data-bot")) { var to = parseInt(t.getAttribute("data-bot"), 10); st.pane = t.getAttribute("data-go") || "chat"; st.bot = to; renderRobot(); window.scrollTo(0, 0); hush(); if (to) { loadStats(); if (st.pane === "chat") { play("/voice/" + to); } } }
  else if (t.hasAttribute("data-ro")) { st.ro = !st.ro; try { localStorage.setItem("ro", st.ro ? "1" : "0"); } catch (err) {} redraw(); }
  else if (t.hasAttribute("data-lot")) {
    // 0.1 gacha 0.01 dan, 1 gacha 0.1 dan, undan keyin 1 dan
    var dir = +t.getAttribute("data-lot"), l = st.lot, stp = (dir > 0 ? l < .1 : l <= .1) ? .01 : (dir > 0 ? l < 1 : l <= 1) ? .1 : 1;
    st.lot = Math.round(Math.max(.01, Math.min(10, l + dir * stp)) * 100) / 100; redraw(); }
  else if (t.hasAttribute("data-mode")) { st.mode = t.getAttribute("data-mode"); if (st.mode === "an") { st.tf = "5"; st.off = -14; st.yz = 1; st.yo = 0; } if (st.mode === "sig" && st.robot && st.robot.chart && st.robot.chart.open) { st.off = -14; } if (st.mode !== "sig" && st.sig) { st.sig = 0; st.robot = null; loading(); loadRobot(); } else { view.innerHTML = ""; renderRobot(); } }
  else if (t.hasAttribute("data-sig")) { st.mode = "sig"; st.sig = parseInt(t.getAttribute("data-sig"), 10); st.off = 0; st.yz = 1; st.yo = 0; st.autotf = true; st.robot = null; setTab("terminal"); }
  else if (t.hasAttribute("data-live")) { st.mode = "tv"; st.sig = 0; st.off = 0; st.yz = 1; st.yo = 0; st.autotf = true; loadRobot(); }
  else if (t.hasAttribute("data-z")) { var z = t.getAttribute("data-z"); if (z === "big") { st.big = !st.big; renderRobot(); } else { zoomBy(z === "in" ? 1.35 : 1 / 1.35); } }
  else if (t.hasAttribute("data-tf")) { st.off = 0; st.yz = 1; st.yo = 0; st.tf = t.getAttribute("data-tf"); if (st.mode === "tv") { view.innerHTML = ""; } renderRobot(); }
  else if (t.hasAttribute("data-pane")) { st.pane = t.getAttribute("data-pane"); renderRobot(); loadStats(); }
  else if (t.hasAttribute("data-period")) { st.period = t.getAttribute("data-period"); renderRobot(); }
  else if (t.hasAttribute("data-broker")) { st.broker = t.getAttribute("data-broker"); renderRobot(); }
  else if (t.hasAttribute("data-edit")) { st.edit = t.getAttribute("data-edit") === "1"; st.acct = ""; renderRobot(); }
  else if (t.hasAttribute("data-reg")) {
    t.disabled = true;
    api("/api/mt5/register", {account: st.acct.trim(), broker: st.broker}).then(function(){ st.edit = false; loadRobot(); }).catch(function(err){ t.disabled = false; toast(err.message); });
  }
  else if (t.hasAttribute("data-on")) {
    t.disabled = true;
    api("/api/cloud/connect", st.form).then(function(){ st.form.password = ""; loadRobot(); }).catch(function(err){ t.disabled = false; toast(err.message); });
  }
  else if (t.hasAttribute("data-off")) {
    t.disabled = true;
    api("/api/cloud/disconnect").then(function(){ loadRobot(); }).catch(function(err){ t.disabled = false; toast(err.message); });
  }
  else if (t.hasAttribute("data-son")) {
    t.disabled = true;
    api("/api/scalp/connect", Object.assign({bot: t.getAttribute("data-son")}, st.scalp)).then(function(){ st.scalp.password = ""; loadRobot(); }).catch(function(err){ t.disabled = false; toast(err.message); });
  }
  else if (t.hasAttribute("data-soff")) {
    t.disabled = true;
    api("/api/scalp/disconnect", {bot: t.getAttribute("data-soff")}).then(function(){ loadRobot(); }).catch(function(err){ t.disabled = false; toast(err.message); });
  }
  else if (t.hasAttribute("data-ea")) {
    t.disabled = true;
    api("/api/mt5/file", {platform: t.getAttribute("data-ea")}).then(function(){ t.disabled = false; toast("Fayl chatga yuborildi ✅"); }).catch(function(err){ t.disabled = false; toast(err.message); });
  }
  else if (t.hasAttribute("data-buy")) {
    t.disabled = true;
    api("/api/subscribe", {plan: parseInt(t.getAttribute("data-buy"), 10)}).then(function(r){ st.pay = r; renderPlans(); }).catch(function(err){ t.disabled = false; toast(err.message); });
  }
  else if (t.hasAttribute("data-code")) { st.code = t.getAttribute("data-code"); loadHistory(); }
  else if (t.hasAttribute("data-years")) { st.years = parseInt(t.getAttribute("data-years"), 10); loadHistory(); }
  else if (t.hasAttribute("data-pdf")) {
    t.disabled = true;
    api("/api/send_pdf", {code: st.code, years: st.years}).then(function(){ t.disabled = false; toast("PDF chatga yuborildi ✅"); }).catch(function(err){ t.disabled = false; toast(err.message); });
  }
  else if (t.hasAttribute("data-copy")) {
    var link = t.getAttribute("data-copy");
    if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(link).then(function(){ toast("Havola nusxalandi ✅"); }).catch(function(){ toast(link); }); } else { toast(link); }
  }
  else if (t.hasAttribute("data-close")) { if (tg && tg.close) { tg.close(); } }
  else if (t.hasAttribute("data-retry")) { setTab(st.tab); }
});

if (!INIT) {
  view.innerHTML = '<div class="card"><b>Telegram ichida oching</b><p class="mute">Bu sahifa faqat Telegram bot ichida ishlaydi. Botda 💎 Obuna tugmasini bosing.</p></div>';
} else {
  st.sig = parseInt(new URLSearchParams(window.location.search).get("signal"), 10) || 0; st.autotf = true; if (st.sig) { st.mode = "sig"; }
  if (new URLSearchParams(window.location.search).get("mode") === "an") { st.mode = "an"; st.tf = "5"; st.off = -14; }
  var want = new URLSearchParams(window.location.search).get("tab") || (st.sig ? "terminal" : "");
  if (want === "referral") { want = "profile"; }
  setTab(want === "terminal" || want === "plans" || want === "history" || want === "profile" ? want : "robot");
}
})();
</script>
</body>
</html>
'''


async def pay_info_text() -> str:
    return (
        (await get_setting("pay_info"))
        or PAY_DETAILS_ENV
        or "To‘lov rekvizitlari hali kiritilmagan. Admin bilan bog‘laning."
    )


def validate_init_data(init_data: str, token: str, max_age: int = 86400) -> dict | None:
    from urllib.parse import parse_qsl

    try:
        data = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        return None
    given = data.pop("hash", None)
    if not given:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, given):
        return None
    try:
        if time.time() - int(data.get("auth_date", "0")) > max_age:
            return None
        user = json.loads(data.get("user", "{}"))
    except (ValueError, TypeError):
        return None
    return user if isinstance(user, dict) and "id" in user else None


def _api_json(data: dict, status: int = 200):
    return web.json_response(data, status=status)


async def _api_user(request) -> dict | None:
    init = request.headers.get("X-Init-Data", "")
    return validate_init_data(init, BOT_TOKEN) if init else None


async def _api_body(request) -> dict:
    try:
        b = await request.json()
        return b if isinstance(b, dict) else {}
    except Exception:
        return {}


# TradingView vidjeti Toshkent nomini tanimaydi, o'sha UTC+5 mintaqa beriladi
TV_TZ = {"Asia/Tashkent": "Asia/Ashkhabad", "Asia/Samarkand": "Asia/Ashkhabad"}


async def miniapp_page(request):
    return web.Response(text=MINIAPP_HTML.replace("__TZ__", TV_TZ.get(BOT_TZ_NAME, BOT_TZ_NAME)).replace("__HELLO__", json.dumps(robot_chat.HELLO, ensure_ascii=False)), content_type="text/html", headers={"Cache-Control": "no-store"})


async def api_plans(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    uid = int(user["id"])
    await record_activity(uid)  # mini ilovani ochgan odam ham signal oluvchilar ro‘yxatiga kiradi
    plans = [
        {"id": n, "name": name, "days": days, "price": await plan_price(n), "cap": cap, "icon": PLAN_ICON[n]}
        for n, (name, days, _p, cap) in PLANS.items()
    ]
    status = {"active": False, "plan": None, "expires": None, "days_left": None}
    sub = await get_sub(uid)
    if sub and _parse_ts(sub["expires_at"]) > utc_now():
        left = (_parse_ts(sub["expires_at"]) - utc_now()).total_seconds() / 86400
        status = {
            "active": True,
            "plan": PLANS[sub["plan"]][0],
            "expires": _fmt_exp(sub["expires_at"]),
            "days_left": max(int(left + 0.999), 0),
        }
    return _api_json({"ok": True, "paywall": await paywall_on(), "plans": plans, "status": status})


async def api_subscribe(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    body = await _api_body(request)
    try:
        n = int(body.get("plan"))
    except (TypeError, ValueError):
        n = 0
    if n not in PLANS:
        return _api_json({"ok": False, "error": "Noto‘g‘ri tarif"}, 400)
    uid = int(user["id"])
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM payments WHERE user_id = ? AND status = 'wait'", (uid,))
        await db.execute(
            "INSERT INTO payments (user_id, plan, status, created_at) VALUES (?, ?, 'wait', ?)",
            (uid, n, utc_now().strftime(TS_FMT)),
        )
        await db.commit()
    return _api_json({"ok": True, "plan": PLANS[n][0], "price": await plan_price(n), "pay_info": await pay_info_text()})


async def _history_payload(code: str, years: int) -> list[dict]:
    codes = history_codes(code)
    out = []
    for c in codes:
        for r in await history_rows_since(c, 365 * years):
            peak, back = row_levels(r)
            out.append(
                {
                    "date": r["event_date"],
                    "code": c,
                    "label": (r["extra_info"] if c == "OTHER" else "") or plain_label(c),
                    "price": f"{r['price']:.2f}",
                    "dir": r["direction"],
                    "peak": f"{peak:.2f}",
                    "back": f"{back:.2f}",
                    "move": f"{r['move_pts']:.0f}",
                    "otkat": f"{r['otkat_pts']:.0f}",
                    "pct": f"{r['otkat_pts'] / r['move_pts'] * 100:.0f}%" if r["move_pts"] > 0 else "–",
                    "_move": r["move_pts"],
                    "_otkat": r["otkat_pts"],
                }
            )
    out.sort(key=lambda x: x["date"], reverse=True)
    return out


def _parse_hist_args(body: dict) -> tuple[str, int] | None:
    code = str(body.get("code", "all"))
    code = "all" if code.lower() == "all" else code.upper()
    try:
        years = int(body.get("years", 1))
    except (TypeError, ValueError):
        return None
    if (code not in ("all", "OTHER") and code not in VALID_CODES) or years not in (1, 5):
        return None
    return code, years


async def api_history(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    args = _parse_hist_args(await _api_body(request))
    if not args:
        return _api_json({"ok": False, "error": "Noto‘g‘ri so‘rov"}, 400)
    rows = await _history_payload(*args)
    n = len(rows)
    am = sum(r["_move"] for r in rows) / n if n else 0.0
    ao = sum(r["_otkat"] for r in rows) / n if n else 0.0
    up = sum(1 for r in rows if r["dir"] == "▲")
    since = rows[-1]["date"] if rows else ""
    rows = rows[:1000]
    for r in rows:
        del r["_move"], r["_otkat"]
    return _api_json(
        {
            "ok": True,
            "rows": rows,
            "summary": {"n": n, "avg_move": f"{am:.0f}", "avg_otkat": f"{ao:.0f}", "up": up, "dn": n - up, "since": since},
        }
    )


async def robot_state() -> dict:
    """Robot bo‘limi: botdagi strategiya hozir nimani ko‘ryapti."""
    now = utc_now()
    last = BARS[-1] if BARS else None
    fresh = bool(last) and bars_ok(BARS) and (now - _parse_ts(last["ts"])).total_seconds() <= 180
    sig = await open_auto_signal()
    expected = None
    if sig and not sig.get("paper"):
        state = "open"
    elif not market_open(now) or now.weekday() >= 5 or not (TRADE_START_UTC <= now.hour < TRADE_END_UTC):
        state = "closed"
    elif not fresh or feed_frozen(BARS):
        state = "no_data"
    else:
        expected = (await zone_scan())[1]
        state = "expected" if expected else "searching"
    return {
        "state": state,
        "expected": expected,
        "signal": sig if state == "open" else None,
        "price": f"{last['c']:.2f}" if last else None,
        "price_time": fmt_local_dt(last["ts"], with_date=False) if last else None,
    }


async def robot_stats(days: int) -> dict:
    since = local_now().date() - timedelta(days=days - 1)
    a, _ = day_bounds_utc(since)
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT status, result_pips FROM gold_signals WHERE paper = 0 AND status != 'CANCEL' AND created_at >= ?", (a,)
        )
        rows = await cur.fetchall()
    return {
        "total": len(rows),
        "tp": sum(1 for st_, _p in rows if st_ in WIN_STATUSES),
        "sl": sum(1 for st_, _p in rows if st_ == "SL"),
        "pips": f"{sum(p or 0 for st_, p in rows if st_ != 'OPEN'):+.0f}",
    }


def chart_signal(sig: dict) -> dict:
    def num(k):
        return None if sig.get(k) is None else round(sig[k], 2)

    return {
        "id": sig["id"],
        "side": sig["side"],
        "t": int(_parse_ts(sig["created_at"]).timestamp()),
        "time": fmt_local_dt(sig["created_at"]),
        "status": GOLD_STATUS_LABEL.get(sig["status"], sig["status"]),
        "open": sig["status"] == "OPEN",
        **{k: num(k) for k in ("entry", "zone_lo", "zone_hi", "sl", "tp1", "tp2", "tp3")},
    }


async def chart_candles(limit: int = 300, end: str | None = None) -> dict:
    """1, 5 va 15 daqiqalik shamlar: [ochilish vaqti, o, h, l, c]."""
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT ts, o, h, l, c FROM bars WHERE ts <= ? ORDER BY ts DESC LIMIT ?", (end or "9999", limit * 15)
        )
        rows = list(reversed(await cur.fetchall()))
    live = live_bar()
    if live and not end and (not rows or live["ts"] > rows[-1][0]):
        rows.append(tuple(live[k] for k in ("ts", "o", "h", "l", "c")))
    out = {}
    for tf in (1, 5, 15):
        bars = []
        for ts, o, h, l, c in rows:
            # ts - sham yopilgan vaqt
            t = int(_parse_ts(ts).timestamp()) - 60
            t -= t % (tf * 60)
            if bars and bars[-1][0] == t:
                b = bars[-1]
                b[2], b[3], b[4] = max(b[2], h), min(b[3], l), c
            else:
                bars.append([t, o, h, l, c])
        out[str(tf)] = [[b[0], *(round(x, 2) for x in b[1:])] for b in bars[-limit:]]
    return out


async def api_robot(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    can_see = await can_see_signals(int(user["id"]))
    data = await robot_state()
    sig = data.pop("signal")
    data["locked"] = not can_see
    if live := live_bar():
        data["price"], data["price_time"] = f"{live['c']:.2f}", fmt_local_dt(live["ts"], with_date=False)
    if not can_see:
        data["expected"] = None
    elif sig:
        data["signal"] = {
            "id": sig["id"],
            "side": sig["side"],
            "entry": f"{sig['entry']:.2f}",
            "zone": f"{sig['zone_lo']:.2f} – {sig['zone_hi']:.2f}" if sig.get("zone_lo") is not None else None,
            "sl": f"{sig['sl']:.2f}",
            "tps": [f"{sig[k]:.2f}" for k in ("tp1", "tp2", "tp3") if sig.get(k)],
            "dolivka": bool(sig.get("dolivka")),
            "time": fmt_local_dt(sig["created_at"]),
        }
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM gold_signals WHERE paper = 0 AND status NOT IN ('OPEN', 'CANCEL') ORDER BY id DESC LIMIT 15"
        )
        closed = [dict(r) for r in await cur.fetchall()]
    data["history"] = [
        {
            "id": r["id"],
            "side": r["side"],
            "time": fmt_local_dt(r["created_at"]),
            "status": GOLD_STATUS_LABEL.get(r["status"], r["status"]),
            "pips": None if r["result_pips"] is None else f"{r['result_pips']:+.0f}",
        }
        for r in closed
    ]
    data["stats"] = {"today": await robot_stats(1), "week": await robot_stats(7), "month": await robot_stats(30)}
    acc = await mt5_get(int(user["id"]))
    status = acc["status"] if acc else None
    data["mt5"] = {
        "links": await mt5_links(),
        "broker": MT5_BROKERS[acc["broker"]] if acc else None,
        "status": status,
        "account": acc["account"] if acc else None,
        "key": acc["robot_key"] if status == "approved" else None,
    }
    cloud = await mt5_cloud.get(DB_NAME, int(user["id"])) if mt5_cloud.enabled() else None
    data["cloud"] = {
        "available": mt5_cloud.enabled(),
        "status": cloud["status"] if cloud else None,
        "error": cloud["error"] if cloud else None,
        "lot": cloud["lot"] if cloud else None,
    }
    for kind, bot in mt5_scalp.BOTS.items():
        row = await mt5_cloud.get(DB_NAME, int(user["id"]), bot["table"]) if mt5_cloud.enabled() else None
        today = row and row["day"] == utc_now().strftime("%Y-%m-%d")
        data[kind] = {
            "available": mt5_cloud.enabled() and await scalp_allowed(int(user["id"])),
            "admin": int(user["id"]) in ADMIN_IDS,
            "status": row["status"] if row else None,
            "error": row["error"] if row else None,
            "login": row["login"] if row else None,
            "lot": row["lot"] if row else None,
            "trades": row["day_trades"] if today else 0,
            "profit": round(row["equity"] - row["day_start"], 2) if today else 0,
        }
    try:
        wanted = int((await request.json()).get("signal") or 0)
    except Exception:
        wanted = 0
    shown, end = None, None
    if can_see:
        if wanted:
            async with aiosqlite.connect(DB_NAME) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute("SELECT * FROM gold_signals WHERE id = ? AND paper = 0", (wanted,))
                row = await cur.fetchone()
            shown = dict(row) if row else None
        else:
            shown = sig
    if wanted and shown and shown["status"] != "OPEN" and shown.get("closed_at"):
        end = (_parse_ts(shown["closed_at"]) + timedelta(minutes=10)).strftime(TS_FMT)
    data["chart"] = chart_signal(shown) if shown else None
    data["candles"] = await chart_candles(end=end)
    data["market_closed"] = not market_open(utc_now())
    if int(user["id"]) in ADMIN_IDS:  # tahlil hozircha faqat adminga
        candles, m5, ts = await load_analysis(5)
        verdict = await analysis_state()
        drawn = {str(tf): trend_lines((await load_analysis(tf))[0]) for tf in (1, 5, 15)}
        trade = verdict["trade"]
        if trade:
            broke = trade.pop("line")
            drawn["5"] = [x for x in drawn["5"] if x["key"] != broke["key"]] + [broke]
            verdict["trade"] = trade
        data["analysis"] = {
            **verdict,
            "time": fmt_local_dt(ts) if ts else "",
            "lines": drawn,
            "history": await analysis_history(),
            "kanal": await analysis_history(table="kanal_trades"),
        }
    data["rules"] = {"sl": "zona ortida", "tp": "SL ning 2 barobari"}
    return _api_json({"ok": True, **data})


async def api_robot_stats(request):
    """Foydalanuvchining o‘z MT5 hisobidagi robot savdolari."""
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    body = await _api_body(request)
    tables = {"1": ("mt5_cloud", mt5_cloud.MAGIC)}
    for n, kind in (("2", "scalp"), ("3", "razgon"), ("4", "ote")):
        tables[n] = (mt5_scalp.BOTS[kind]["table"], mt5_scalp.BOTS[kind]["magic"])
    target = tables.get(str(body.get("bot")))
    if not target:
        return _api_json({"ok": False, "error": "Noto‘g‘ri so‘rov"}, 400)
    table, magic = target
    row = await mt5_cloud.get(DB_NAME, int(user["id"]), table) if mt5_cloud.enabled() else None
    if not row or row["status"] != "on" or not row.get("account_id") or not row.get("region"):
        return _api_json({"ok": True, "connected": False})
    try:
        data = await mt5_stats.load(row, magic, LOCAL_TZ)
    except Exception as e:
        log.warning("Robot statistikasi olinmadi: %s", type(e).__name__)
        data = None
    if data is None:
        return _api_json({"ok": True, "connected": True, "failed": True})
    return _api_json({"ok": True, "connected": True, **data})


async def _chat_ai(prompt: str | list) -> str | None:
    return await _run_gemini(prompt, temperature=0.3)


async def api_robot_chat(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    uid = int(user["id"])
    body = await _api_body(request)
    robot = {"1": 1, "2": 2, "3": 3, "4": 4}.get(str(body.get("bot")))
    text = str(body.get("text", "")).strip()[:500]
    if not robot or not text:
        return _api_json({"ok": False, "error": "Xabar yozing"}, 400)
    wait_s = cooldown_left(uid, 5)
    if wait_s:
        return _api_json({"ok": False, "error": f"{wait_s} soniyadan keyin qayta yozing"}, 429)
    reply, kind = await robot_chat.answer(DB_NAME, uid, robot, text, _chat_ai)
    await _report_chat(user, robot, text, reply, kind)
    audio = await robot_chat.voice(reply) if body.get("voice") else None
    return _api_json({"ok": True, "answer": reply, "audio": base64.b64encode(audio).decode() if audio else None})


async def _report_chat(user, robot, text, reply, kind):
    uid = int(user["id"])
    if kind in ("muammo", "shikoyat"):
        icon = "🔴 Shikoyat" if kind == "shikoyat" else "🟠 Muammo"
        who = html.escape(str(user.get("first_name") or uid))
        # "ID 123" tufayli admin shu xabarga reply qilsa, javob mijozga boradi
        note = (f"{icon} · {robot_chat.FACTS[robot][0]} · {who} · ID <code>{uid}</code>\n\n{html.escape(text)}"
                f"\n\n<i>Robot javobi:</i> {html.escape(reply[:700])}")
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(admin_id, note, parse_mode="HTML")
            except Exception as e:
                log.warning("Shikoyat adminga yetmadi: %s", type(e).__name__)


_calls: dict[tuple[int, str], int] = {}  # (mijoz, kun) -> eshitilgan gaplar soni
CALL_DAY_LIMIT = 150


async def api_robot_call(request):
    """Qo‘ng‘iroqdagi bitta gap: WAV ovoz -> matn -> ovozli javob."""
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    uid = int(user["id"])
    body = await _api_body(request)
    robot = {"1": 1, "2": 2, "3": 3, "4": 4}.get(str(body.get("bot")))
    try:
        wav = base64.b64decode(str(body.get("audio", "")), validate=True)
    except ValueError:
        wav = b""
    if not robot or wav[:4] != b"RIFF":
        return _api_json({"ok": False, "error": "Ovoz kelmadi"}, 400)
    key = (uid, datetime.now(timezone.utc).date().isoformat())
    if _calls.get(key, 0) >= CALL_DAY_LIMIT:
        return _api_json({"ok": False, "error": "Bugungi qo‘ng‘iroq chegarasi tugadi"}, 429)
    _calls[key] = _calls.get(key, 0) + 1
    heard = await _chat_ai([types.Part.from_bytes(data=wav, mime_type="audio/wav"), robot_chat.TRANSCRIBE])
    if heard is None:
        return _api_json({"ok": False, "error": "Hozir eshita olmayapman"}, 503)
    what, question = robot_chat.intent(heard[:500], bool(body.get("standby")))
    if what != "ask":
        return _api_json({"ok": True, "what": what})
    reply, kind = await robot_chat.answer(DB_NAME, uid, robot, question, _chat_ai)
    await _report_chat(user, robot, question, reply, kind)
    audio = await robot_chat.voice(reply + (robot_chat.MORE if kind else ""))
    return _api_json({"ok": True, "what": what, "question": question, "answer": reply,
                      "audio": base64.b64encode(audio).decode() if audio else None})


async def api_robot_say(request):
    audio = await robot_chat.phrase_voice(request.match_info["key"]) if request.match_info["key"] in robot_chat.PHRASES else None
    if not audio:
        return web.Response(status=404)
    return web.Response(body=audio, content_type="audio/mpeg")


async def api_robot_hello(request):
    """Robot salomi (ovoz). Matn o‘zgarmas, shuning uchun ochiq va keshlanadi."""
    robot = {"1": 1, "2": 2, "3": 3, "4": 4}.get(request.match_info["robot"])
    audio = await robot_chat.hello_voice(robot) if robot else None
    if not audio:
        raise web.HTTPNotFound()
    return web.Response(body=audio, content_type="audio/mpeg", headers={"Cache-Control": "public, max-age=3600"})


async def api_send_pdf(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    args = _parse_hist_args(await _api_body(request))
    if not args:
        return _api_json({"ok": False, "error": "Noto‘g‘ri so‘rov"}, 400)
    code, years = args
    uid = int(user["id"])
    wait_s = render_cooldown(uid)
    if wait_s:
        return _api_json({"ok": False, "error": f"{wait_s} soniyadan keyin qayta urinib ko‘ring"}, 429)
    groups = []
    for c in history_codes(code):
        rows = await history_rows_since(c, 365 * years)
        if rows:
            groups.append((c, plain_label(c), rows))
    if not groups:
        return _api_json({"ok": False, "error": "Hozircha real yozuv yo‘q"}, 404)
    try:
        async with _render_lock:
            pdf = await asyncio.to_thread(
                render_history_pdf, groups, f"{years} yil", local_now().strftime("%d.%m.%Y %H:%M")
            )
        total = sum(len(r) for _, _, r in groups)
        await bot.send_document(
            uid,
            BufferedInputFile(pdf, filename=f"yangiliklar_tarixi_{code.lower()}_{years}yil.pdf"),
            caption=f"📄 Yangiliklar tarixi · {years} yil · {total} ta real yozuv",
        )
    except Exception:
        log.exception("Mini ilova PDF yuborilmadi")
        return _api_json({"ok": False, "error": "PDF yuborib bo‘lmadi"}, 500)
    return _api_json({"ok": True})


async def api_referral(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    return _api_json({"ok": True, "referral": await referral_stats(int(user["id"]))})


# --------------------------------------------------------------------------
# MT5 robot: faqat admin tasdiqlagan Exness hisoblari ulanadi
# --------------------------------------------------------------------------
MT5_BROKERS = {"exness": "Exness", "amarkets": "AMarkets"}
MT5_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mt5")
MT5_DEFAULT_LINKS = {"exness": "https://one.toexness.com/a/qy45l3bvw6"}


async def mt5_get(uid: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM mt5_accounts WHERE user_id = ?", (uid,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def mt5_links() -> dict[str, str]:
    """Referal havolasi kiritilgan brokerlar."""
    links = {b: await get_setting(f"ref_{b}") or MT5_DEFAULT_LINKS.get(b) for b in MT5_BROKERS}
    return {b: url for b, url in links.items() if url}


async def mt5_set_status(uid: int, account: str, status: str) -> bool:
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "UPDATE mt5_accounts SET status = ? WHERE user_id = ? AND account = ?", (status, uid, account)
        )
        await db.commit()
        return cur.rowcount > 0


async def api_mt5_register(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    uid = int(user["id"])
    body = await _api_body(request)
    account = str(body.get("account", "")).strip()
    broker = str(body.get("broker", ""))
    if not (account.isascii() and account.isdigit() and 5 <= len(account) <= 12):
        return _api_json({"ok": False, "error": "MT5 hisob raqamini faqat raqamlar bilan yozing"}, 400)
    if broker not in await mt5_links():
        return _api_json({"ok": False, "error": "Ulanish hali ochilmagan"}, 400)
    old = await mt5_get(uid)
    if old and (old["broker"], old["account"]) == (broker, account) and old["status"] in ("pending", "approved"):
        return _api_json({"ok": True})
    wait_s = cooldown_left(-uid, 60)
    if wait_s:
        return _api_json({"ok": False, "error": f"{wait_s} soniyadan keyin qayta urinib ko‘ring"}, 429)
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT 1 FROM mt5_accounts WHERE broker = ? AND account = ? AND user_id != ? AND status = 'approved'",
            (broker, account, uid),
        )
        if await cur.fetchone():
            return _api_json({"ok": False, "error": "Bu hisob boshqa foydalanuvchiga ulangan"}, 400)
        await db.execute(
            "INSERT OR REPLACE INTO mt5_accounts (user_id, broker, account, robot_key, status, created_at) "
            "VALUES (?, ?, ?, ?, 'pending', ?)",
            (uid, broker, account, secrets.token_urlsafe(18), utc_now().strftime(TS_FMT)),
        )
        await db.commit()
    if old:  # eski hisobdagi bulut roboti uziladi
        await mt5_cloud.disconnect(DB_NAME, uid)
    who = html.escape(str(user.get("username") or user.get("first_name") or uid))
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"mt5:ok:{uid}:{account}"),
                InlineKeyboardButton(text="❌ Rad etish", callback_data=f"mt5:no:{uid}:{account}"),
            ]
        ]
    )
    for admin in ADMIN_IDS:
        try:
            await bot.send_message(
                admin,
                f"🤖 MT4/MT5 ulash so‘rovi\nFoydalanuvchi: {who} (<code>{uid}</code>)\nBroker: <b>{MT5_BROKERS[broker]}</b>\nMT5 hisob: <code>{account}</code>\n\n"
                f"{MT5_BROKERS[broker]} hamkor kabinetida bu hisob sizning referalingizdan ochilganini tekshiring.",
                parse_mode="HTML",
                reply_markup=kb,
            )
        except Exception:
            log.warning("MT5 so'rovi adminga yuborilmadi: %s", admin)
    return _api_json({"ok": True})


@dp.callback_query(F.data.startswith("mt5:"))
async def mt5_decision(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Faqat admin.", show_alert=True)
        return
    await callback.answer()
    try:
        _, action, uid, account = callback.data.split(":")
        uid = int(uid)
    except ValueError:
        return
    ok = action == "ok"
    if not await mt5_set_status(uid, account, "approved" if ok else "rejected"):
        if callback.message:
            await callback.message.answer("So‘rov eskirgan: foydalanuvchi boshqa hisob yuborgan.")
        return
    note = f"{'✅ Tasdiqlandi' if ok else '❌ Rad etildi'}: {account}"
    try:
        await bot.send_message(
            uid,
            "✅ Hisobingiz tasdiqlandi. Mini saytdagi 🤖 Robot bo‘limini oching."
            if ok
            else "❌ Hisobingiz tasdiqlanmadi. Hisob referal havola orqali ochilganini tekshiring yoki admin bilan bog‘laning.",
        )
    except Exception:
        note += " (foydalanuvchiga xabar yuborilmadi)"
    if callback.message:
        await callback.message.answer(note)


@dp.message(Command("exness", "amarkets"))
async def cmd_broker_link(message: Message):
    if not await _admin_only(message):
        return
    parts = (message.text or "").split()
    broker = parts[0].lstrip("/").split("@")[0].lower()
    if len(parts) != 2 or not parts[1].startswith("https://"):
        await send_safe_html(message, f"Foydalanish: <code>/{broker} https://sizning-referal-havolangiz</code>")
        return
    await set_setting(f"ref_{broker}", parts[1][:300])
    await send_safe_html(message, f"✅ {MT5_BROKERS[broker]} referal havolasi saqlandi.")


@dp.message(Command("mt5"))
async def cmd_mt5(message: Message):
    """/mt5 ro‘yxat, /mt5 off <hisob> uzib qo‘yish."""
    if not await _admin_only(message):
        return
    parts = (message.text or "").split()
    async with aiosqlite.connect(DB_NAME) as db:
        if len(parts) == 3 and parts[1] == "off":
            cur = await db.execute("UPDATE mt5_accounts SET status = 'rejected' WHERE account = ?", (parts[2],))
            await db.commit()
            await send_safe_html(message, "✅ Uzildi." if cur.rowcount else "Bunday hisob topilmadi.")
            return
        cur = await db.execute("SELECT broker, account, user_id, status FROM mt5_accounts ORDER BY created_at DESC LIMIT 50")
        rows = await cur.fetchall()
    lines = [f"{MT5_BROKERS[b]} <code>{a}</code> · {u} · {st_}" for b, a, u, st_ in rows] or ["Hozircha hisob yo‘q."]
    await send_safe_html(message, "\n".join(["🤖 MT5 hisoblar (uzish: /mt5 off hisob)", *lines]))


async def api_mt5_signal(request):
    """MT5 ekspert shu yerdan oxirgi avto-signallarni oladi."""

    def reply(text: str, status: int = 200):
        return web.Response(text=text, status=status, content_type="text/plain")

    key = request.headers.get("X-Robot-Key", "")
    account = request.headers.get("X-Mt5-Account", "")
    broker = request.headers.get("X-Mt5-Broker", "")
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM mt5_accounts WHERE robot_key = ? AND broker = ? AND account = ? AND status = 'approved'",
            (key, broker, account),
        )
        acc = await cur.fetchone()
        if not acc:
            return reply("Hisob tasdiqlanmagan yoki kalit noto‘g‘ri", 403)
        if not await can_see_signals(acc["user_id"]):
            return reply("Obuna faol emas", 403)
        cur = await db.execute(
            "SELECT * FROM gold_signals WHERE paper = 0 AND strategy != 'MANUAL' ORDER BY id DESC LIMIT 3"
        )
        rows = [dict(r) for r in await cur.fetchall()]
    price = BARS[-1]["c"] if BARS else None
    out = ["OK"]
    for sig in rows:
        entry = sig["entry"]
        sgn = 1 if sig["side"] == "BUY" else -1
        age = int((utc_now() - _parse_ts(sig["created_at"])).total_seconds())
        move = 0.0 if price is None else (price - entry) * sgn
        dists = [abs(sig[k] - entry) if sig.get(k) else 0.0 for k in ("sl", "tp1", "tp2", "tp3")]
        breakeven = bool(sig.get("be_sent")) or sig["status"] in (*WIN_STATUSES, "BE")
        out.append(
            "|".join(
                [str(sig["id"]), sig["side"], sig["status"], str(age), f"{move:.2f}"]
                + [f"{d:.2f}" for d in dists]
                + ["1" if breakeven else "0", "1" if sig.get("dolivka") else "0"]
            )
        )
    return reply("\n".join(out))


# --- Telefondan ulash (MetaApi) ---
async def cloud_allowed(uid: int, login: str) -> bool:
    acc = await mt5_get(uid)
    return bool(acc and acc["status"] == "approved" and acc["account"] == login and await can_see_signals(uid))


async def cloud_notify(uid: int, text: str):
    try:
        await bot.send_message(uid, text)
    except Exception:
        log.warning("Robot xabari yuborilmadi: %s", uid)


async def demo_notify(uid: int, text: str):
    try:
        await bot.send_message(uid, text, parse_mode="HTML")
    except Exception:
        log.warning("Robot xabari yuborilmadi: %s", uid)


async def channel_loop():
    """Admin kuzatayotgan signal kanallarini o'qiydi."""
    while True:
        await asyncio.sleep(120)
        try:
            now = utc_now().replace(tzinfo=None)
            await channels.poll(DB_NAME, now)
        except Exception:
            log.exception("Kanal sikli xatosi")


async def load_analysis(tf: int = 5, n: int = 96) -> tuple:
    """Oxirgi n ta (odatda 96) sham, ularning tahlili va oxirgi narx vaqti (jonli sham bilan)."""
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("SELECT ts, o, h, l, c FROM bars ORDER BY ts DESC LIMIT ?", (n * tf,))
        rows = [tuple(r) for r in reversed(await cur.fetchall())]
    live = live_bar()
    if live and (not rows or live["ts"] > rows[-1][0]):
        rows.append(tuple(live[k] for k in ("ts", "o", "h", "l", "c")))
    # bars.ts — yopilish vaqti; shamlar grafikdagidek ochilish vaqti bo‘yicha guruhlanadi
    opened = [((_parse_ts(r[0]) - timedelta(minutes=1)).strftime(TS_FMT), *r[1:]) for r in rows]
    candles = tahlil.resample(opened, tf)[-n:]
    return candles, tahlil.analyze(candles), rows[-1][0] if rows else None


def _epoch(t: datetime) -> int:
    return int(t.replace(tzinfo=timezone.utc).timestamp())


def line_json(x: dict) -> dict:
    def point(p):
        return [_epoch(p[0]), round(p[1], 2)]

    return {"key": x["key"], "broken": x["broken"], "a": point(x["a"]), "end": point(x["end"]),
            "touch": [point(p) for p in x["touch"]]}


def trend_lines(candles: list[dict]) -> list[dict]:
    return [line_json(x) for x in tahlil.lines(candles)]


ANALYSIS_MAX_MIN = 240
ANALYSIS_SL_PIPS = 50  # tahlil signalida SL bundan katta bo‘lmaydi
TRAIL_START_PIPS = 30  # narx foydaga shuncha yursa, SL orqasidan ergasha boshlaydi
TRAIL_PIPS = 20  # ergashuvchi SL eng yaxshi narxdan shuncha orqada turadi


async def analysis_record(cur: dict, result: str | None = None, pips: float | None = None):
    """Signallar tarixi: ochilganda yoziladi, yopilganda natijasi qo‘shiladi."""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("INSERT OR IGNORE INTO analysis_trades (t, side, entry, sl, tp) VALUES (?, ?, ?, ?, ?)",
                         (cur["t"], cur["side"], cur["entry"], cur["sl"], cur["tp"]))
        if result:
            await db.execute("UPDATE analysis_trades SET result = ?, pips = ? WHERE t = ? AND result IS NULL",
                             (result, pips, cur["t"]))
        await db.commit()


async def analysis_history(limit: int = 30, table: str = "analysis_trades") -> dict:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        q = await db.execute(f"SELECT * FROM {table} ORDER BY t DESC LIMIT ?", (limit,))
        items = [dict(r) for r in await q.fetchall()]
        q = await db.execute(f"SELECT COALESCE(result, 'OPEN'), COUNT(*) FROM {table} GROUP BY 1")
        count = dict(await q.fetchall())
        q = await db.execute(f"SELECT COALESCE(SUM(MAX(pips, 0)), 0), COALESCE(SUM(MIN(pips, 0)), 0) FROM {table}")
        plus, minus = await q.fetchone()
    for r in items:
        r["sl_pips"] = round(abs(r["entry"] - r["sl"]) / PIP_SIZE)
        r["tp_pips"] = round(abs(r["tp"] - r["entry"]) / PIP_SIZE)
    return {"items": items, "count": count, "total": sum(count.values()), "plus": plus, "minus": minus}
_analysis_lock = asyncio.Lock()


async def analysis_tell(text: str, markup=None):
    for admin in ADMIN_IDS:
        try:
            await bot.send_message(admin, text, reply_markup=markup)
        except Exception as e:
            log.warning("Tahlil xabari yuborilmadi: %s", type(e).__name__)


async def analysis_state() -> dict:
    """Tahlil xulosasi. Tasdiq chiqqach KIRISH/SL/TP qotib qoladi.

    Yangisi faqat eskisi SL, TP, bezubitka, teskari tasdiq yoki vaqt tugashi bilan yopilgach chiqadi.
    """
    async with _analysis_lock:
        candles, _, ts = await load_analysis(5)
        verdict = tahlil.trend_verdict(candles, max_sl=ANALYSIS_SL_PIPS * PIP_SIZE)
        new = verdict["trade"]
        cur = json.loads(await get_setting("analysis_trade") or "null")
        live = bool(ts) and market_open(utc_now()) and utc_now() - _parse_ts(ts) <= timedelta(minutes=5)
        if cur and not cur.get("closed") and ts:
            await analysis_record(cur)
            sg = 1 if cur["side"] == "BUY" else -1
            entry, sl, tp = cur["entry"], cur["sl"], cur["tp"]
            since = datetime.fromtimestamp(cur["t"] + 300, timezone.utc).strftime(TS_FMT)
            async with aiosqlite.connect(DB_NAME) as db:
                q = await db.execute("SELECT ts, h, l FROM bars WHERE ts >= ? ORDER BY ts", (since,))
                rows = [tuple(r) for r in await q.fetchall()]
            bar = live_bar()
            if bar and bar["ts"] >= since and (not rows or bar["ts"] > rows[-1][0]):
                rows.append((bar["ts"], bar["h"], bar["l"]))
            # SL faqat foyda tomonga suriladi; sham ichida avval eski SL tekshiriladi
            end, stop, top = None, sl, entry
            for _, h, l in rows:
                worst, best = (l, h) if sg > 0 else (h, l)
                if sg * (worst - stop) <= 0:
                    gain = round(sg * (stop - entry), 2)
                    end = "SL" if gain < 0 else "TSL" if gain > 0 else "BE"
                elif sg * (best - tp) >= 0:
                    end = "TP"
                if end:
                    break
                if sg * (best - top) > 0:
                    top = best
                trail = round(top - sg * TRAIL_PIPS * PIP_SIZE, 2)
                if sg * (top - entry) >= TRAIL_START_PIPS * PIP_SIZE - 1e-6 and sg * (trail - stop) > 0:
                    stop = trail
            turned = new and new["side"] != cur["side"] and _epoch(candles[new["brk"]]["t"]) > cur["t"]
            if not end and turned:
                end = "REV"
            if not end and utc_now().timestamp() - cur["t"] > ANALYSIS_MAX_MIN * 60:
                end = "EXP"
            say = None
            name = f"{cur['side']} {entry:.2f}"
            if end:
                cur["closed"] = end
                # teskari tasdiq yoki vaqt tugashida natija oxirgi narxdan hisoblanadi
                out = {"SL": stop, "TSL": stop, "TP": tp, "BE": stop}.get(end) or (bar["c"] if bar else candles[-1]["c"])
                await analysis_record(cur, end, round(sg * (out - entry) / PIP_SIZE, 1))
                say = {"SL": f"❌ {name}: SL {stop:.2f} tegdi.",
                       "TSL": f"🔒 {name}: surilgan SL {stop:.2f} tegdi, +{sg * (stop - entry) / PIP_SIZE:.0f} pips.",
                       "TP": f"✅ {name}: TP {tp:.2f} tegdi.",
                       "BE": f"➖ {name}: narx kirishga qaytdi, bezubitka.",
                       "REV": f"⚠️ {name}: teskari tomonga tasdiq chiqdi. Savdoni yopishni o‘ylang.",
                       "EXP": f"⌛ {name}: 4 soatda TP ham, SL ham tegmadi. Kuzatuv tugadi."}[end]
            elif sg * (stop - cur.get("stop", sl)) > 0:
                cur["stop"] = stop
                # adminga har 10 pips siljishda bir marta yoziladi
                if sg * (stop - cur.get("said", sl)) >= 10 * PIP_SIZE - 1e-6:
                    cur["said"] = stop
                    say = f"🛡 {name}: SL ni {stop:.2f} ga suring."
                await set_setting("analysis_trade", json.dumps(cur))
            if say:
                await set_setting("analysis_trade", json.dumps(cur))
                if cur.get("told"):
                    await analysis_tell(say)
        if (not cur or cur.get("closed")) and new and live:
            t = _epoch(candles[new["brk"]]["t"])
            if not cur or t > cur["t"]:
                cur = {"side": new["side"], "entry": new["entry"], "sl": new["sl"], "tp": new["tp"],
                       "level": new["level"], "line": line_json(new["line"]), "t": t}
                sent = int(await get_setting("analysis_alert_t") or 0)
                if new["brk"] >= len(candles) - 3 and t - sent >= 3600:  # soatiga ko‘pi bilan bitta
                    cur["told"] = True
                    await set_setting("analysis_alert_t", str(t))
                    kb = None
                    if WEBAPP_URL:
                        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                            text="📐 Terminalga kirish", web_app=WebAppInfo(url=WEBAPP_URL + "?tab=terminal&mode=an"))]])
                    await analysis_tell(
                        f"🔔 Admin, terminalga kiring. Trend chizig‘i yorildi: {cur['side']} tasdig‘i (M5), "
                        f"kirish {cur['entry']:.2f}, SL {cur['sl']:.2f}, TP {cur['tp']:.2f}.", kb)
                await set_setting("analysis_trade", json.dumps(cur))
                await analysis_record(cur)
        if cur and not cur.get("closed"):
            at = next((i for i, x in enumerate(candles) if _epoch(x["t"]) == cur["t"]), 0)
            trade = {**cur, "sl": cur.get("stop", cur["sl"]), "moved": "stop" in cur, "state": "open", "zone": None, "at": at, "brk": at}
            return {"side": cur["side"], "trade": trade, "why": ""}
        if new:  # bu tasdiq allaqachon yopilgan yoki narx eskirgan
            return {"side": None, "trade": None, "why": "Oxirgi tasdiq yakunlangan. Yangisi kutilyapti."}
        return verdict


async def kanal_tick():
    """Kanal + FVG sinovi: ochiq orderni kuzatadi, bo‘sh bo‘lsa yangisini qidiradi. Faqat admin."""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        q = await db.execute("SELECT ts, o, h, l, c FROM bars ORDER BY ts")
        # bars.ts — yopilish vaqti, bu yerda ochilish vaqti kerak
        rows = [(datetime.fromisoformat(r["ts"]) - timedelta(minutes=1), r["o"], r["h"], r["l"], r["c"])
                for r in await q.fetchall()]
        q = await db.execute("SELECT * FROM kanal_trades ORDER BY t DESC LIMIT 1")
        last = await q.fetchone()
    if not rows:
        return
    utc = lambda x: datetime.fromtimestamp(x, timezone.utc).replace(tzinfo=None)
    free = None
    if last:
        cur = dict(last)
        born = utc(cur["t"]) + kanal.TF
        name = f"{cur['side']} {cur['entry']:.2f}"
        if cur["result"] is None:
            was = cur["filled"]
            cur["filled"] = utc(was) if was else None
            result, px, filled = kanal.follow(cur, [r[:4] for r in rows if r[0] >= born], born)
            sg = 1 if cur["side"] == "BUY" else -1
            pips = None if px is None else round(sg * (px - cur["entry"]) / PIP_SIZE, 1)
            done = _epoch(rows[-1][0]) if result else None
            async with aiosqlite.connect(DB_NAME) as db:
                await db.execute("UPDATE kanal_trades SET filled = ?, result = ?, pips = ? WHERE t = ?",
                                 (_epoch(filled) if filled else None, result, pips, cur["t"]))
                if done:
                    await db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('kanal_free', ?)", (str(done),))
                await db.commit()
            if filled and not was:
                await analysis_tell(f"🧪 Sinov (kanal + FVG): {name} order ochildi.")
            if result:
                await analysis_tell("🧪 Sinov (kanal + FVG): " + {
                    "TP": f"✅ {name}: TP oldi, {pips or 0:+.0f} pips.",
                    "SL": f"❌ {name}: SL oldi, {pips or 0:+.0f} pips.",
                    "BEKOR": f"⌛ {name}: order ochilmadi, bekor bo‘ldi."}[result])
            if not result:
                return
        free = utc(int(await get_setting("kanal_free") or 0))
    candles = tahlil.resample([(r[0].strftime(TS_FMT), *r[1:]) for r in rows], 15)
    end = rows[-1][0] + timedelta(minutes=1)
    candles = [x for x in candles if x["t"] + kanal.TF <= end]
    if not candles:
        return
    born = candles[-1]["t"] + kanal.TF
    now = utc_now().replace(tzinfo=None)
    if now - born > timedelta(minutes=5) or (free and born < free) or not market_open(utc_now()):
        return
    new = await asyncio.to_thread(kanal.scan, candles)
    if not new:
        return
    async with aiosqlite.connect(DB_NAME) as db:
        q = await db.execute("INSERT OR IGNORE INTO kanal_trades (t, side, entry, sl, tp) VALUES (?, ?, ?, ?, ?)",
                             (_epoch(candles[-1]["t"]), new["side"], new["entry"], new["sl"], new["tp"]))
        added = q.rowcount
        await db.commit()
    if added:
        await analysis_tell(
            f"🧪 Sinov (kanal + FVG, M15), signal emas.\n{new['side']} LIMIT {new['entry']:.2f}\n"
            f"SL {new['sl']:.2f} ({abs(new['entry'] - new['sl']) / PIP_SIZE:.0f} pips)\n"
            f"TP {new['tp']:.2f} ({abs(new['tp'] - new['entry']) / PIP_SIZE:.0f} pips)\n12 soat ichida ochilmasa bekor bo‘ladi.")


async def analysis_loop():
    while True:
        await asyncio.sleep(60)
        try:
            await analysis_state()
        except Exception:
            log.exception("Tahlil kuzatuvi xatosi")
        try:
            await kanal_tick()
        except Exception:
            log.exception("Kanal sinovi xatosi")


async def send_analysis(target: Message):
    """Oxirgi M5 shamlar bo‘yicha rasm va tahlil."""
    candles, result, ts = await load_analysis()
    if not result:
        await send_safe_html(target, "Tahlil uchun narx ma’lumoti hali yetarli emas.")
        return
    last = _parse_ts(ts)
    stale = utc_now() - last > timedelta(minutes=10)
    verdict = await analysis_state()
    result["setup"]["trade"] = verdict["trade"]  # rasmda ham faqat tasdiqlangan kirish
    png = await asyncio.to_thread(tahlil.chart, candles, result)
    await target.answer_photo(BufferedInputFile(png, filename="tahlil.png"))
    await send_safe_html(target, tahlil.text(result, f"{last:%d.%m %H:%M} UTC", stale, verdict))


@dp.message(Command("tahlil"))
async def cmd_tahlil(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    await send_analysis(message)


async def cloud_loop():
    while True:
        await asyncio.sleep(3)
        if not mt5_cloud.enabled():
            continue
        try:
            await news_demo.tick(DB_NAME, ADMIN_IDS, utc_now().replace(tzinfo=None), demo_notify)
        except Exception:
            log.exception("Yangilik demo xatosi")
        try:
            # ochiq/kuzatilayotgan signallar va yaqinda yopilgan (EXP/CANCEL) signallar
            recent = (utc_now() - timedelta(minutes=10)).strftime(TS_FMT)
            async with aiosqlite.connect(DB_NAME) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT * FROM gold_signals WHERE paper = 0 AND strategy != 'MANUAL' AND (live = 1 "
                    "OR (status IN ('EXP', 'CANCEL') AND closed_at >= ?)) ORDER BY id",
                    (recent,),
                )
                signals = [dict(r) for r in await cur.fetchall()]
            price = BARS[-1]["c"] if BARS else None
            await mt5_cloud.tick(DB_NAME, signals, price, cloud_allowed, cloud_notify)
        except Exception:
            log.exception("Bulut sikli xatosi")


async def scalp_allowed(uid: int) -> bool:
    if uid in ADMIN_IDS:
        return True
    acc = await mt5_get(uid)
    return bool(acc and acc["status"] == "approved" and await can_see_signals(uid))


async def scalp_loop():
    while True:
        await asyncio.sleep(3)
        if not mt5_cloud.enabled():
            continue
        try:
            now = utc_now()
            hours = now.weekday() < 5 and TRADE_START_UTC <= now.hour < TRADE_END_UTC
            entries = hours and not await news_blackout()
            for kind, bot in mt5_scalp.BOTS.items():
                candles, _, ts = await load_analysis(bot["tf"], bot.get("bars", 96))
                fresh = ts and now - _parse_ts(ts) < timedelta(minutes=3)
                signal = bot["setup"](candles) if entries and fresh else None
                await mt5_scalp.tick(DB_NAME, kind, now.strftime("%Y-%m-%d"), signal, scalp_allowed, ADMIN_IDS, cloud_notify)
        except Exception:
            log.exception("Tez robot sikli xatosi")


async def api_scalp_connect(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    uid = int(user["id"])
    if not mt5_cloud.enabled() or not await scalp_allowed(uid):
        return _api_json({"ok": False, "error": "Avval hisobingiz tasdiqlanishi va obuna faol bo‘lishi kerak"}, 403)
    body = await _api_body(request)
    bot = mt5_scalp.BOTS.get(str(body.get("bot", "scalp")))
    if not bot:
        return _api_json({"ok": False, "error": "Robot topilmadi"}, 400)
    login = str(body.get("login", "")).strip()
    password = str(body.get("password", ""))
    server = str(body.get("server", "")).strip()
    try:
        lot = 0.01 if bot.get("demo_only") else round(float(str(body.get("lot", "0.01")).replace(",", ".")), 2)
    except ValueError:
        lot = 0
    broker = next((b for b in MT5_BROKERS if b in server.lower()), None)
    if not (login.isascii() and login.isdigit() and 5 <= len(login) <= 12) or not (0 < len(password) <= 100):
        return _api_json({"ok": False, "error": "Hisob raqami va parolni yozing"}, 400)
    if len(server) > 60 or not broker:
        return _api_json({"ok": False, "error": "Server Exness yoki AMarkets serveri bo‘lishi kerak"}, 400)
    if not 0.01 <= lot <= bot["max_lot"]:
        return _api_json({"ok": False, "error": f"Lot 0.01 dan {bot['max_lot']:g} gacha bo‘lsin"}, 400)
    main_acc = await mt5_get(uid)
    async with aiosqlite.connect(DB_NAME) as db:
        table = bot["table"]
        taken = False
        for other in mt5_scalp.BOTS.values():
            # bitta hisobda ikkita robot ishlamaydi
            own = " AND user_id != ?" if other is bot else ""
            cur = await db.execute(f"SELECT 1 FROM {other['table']} WHERE login = ?{own}", (login, uid) if own else (login,))
            taken = taken or await cur.fetchone() is not None
        cur = await db.execute("SELECT 1 FROM mt5_cloud WHERE login = ?", (login,))
        if taken or await cur.fetchone() or (main_acc and main_acc["account"] == login):
            return _api_json({"ok": False, "error": f"{bot['name']} uchun alohida hisob kerak"}, 400)
        cur = await db.execute(f"SELECT status, account_id FROM {table} WHERE user_id = ?", (uid,))
        old = await cur.fetchone()
        if old and (old[0] != "error" or old[1]):
            return _api_json({"ok": False, "error": f"{bot['name']} allaqachon ulangan. Avval uzing."}, 400)
        await db.execute(
            f"INSERT OR REPLACE INTO {table} (user_id, broker, login, lot, status) VALUES (?, ?, ?, ?, 'connecting')",
            (uid, broker, login, lot),
        )
        await db.commit()
    _spawn(
        mt5_cloud.connect(
            DB_NAME, uid, broker, login, password, server, "mt5", lot, cloud_notify,
            table=bot["table"], magic=bot["magic"], done_text=f"✅ {bot['name']} ulandi.",
        )
    )
    return _api_json({"ok": True})


async def api_scalp_disconnect(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    bot = mt5_scalp.BOTS.get(str((await _api_body(request)).get("bot", "scalp")))
    if bot:
        await mt5_cloud.disconnect(DB_NAME, int(user["id"]), bot["table"])
    return _api_json({"ok": True})


MEDIA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "media")


async def media_file(request):
    name = request.match_info["name"]
    if name not in ("ulash.mp4", "ulash.jpg", "volt.jpg", "aurum.jpg", "nitro.jpg", "ote.jpg", "volt.webp", "aurum.webp", "nitro.webp", "ote.webp"):
        raise web.HTTPNotFound()
    return web.FileResponse(os.path.join(MEDIA_DIR, name))


async def api_cloud_connect(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    uid = int(user["id"])
    acc = await mt5_get(uid)
    if not mt5_cloud.enabled() or not acc or not await cloud_allowed(uid, acc["account"]):
        return _api_json({"ok": False, "error": "Avval hisobingiz tasdiqlanishi va obuna faol bo‘lishi kerak"}, 403)
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT 1 FROM mt5_scalp WHERE login = ? UNION SELECT 1 FROM mt5_razgon WHERE login = ? "
            "UNION SELECT 1 FROM mt5_ote WHERE login = ?",
            (acc["account"],) * 3)
        if await cur.fetchone():
            return _api_json({"ok": False, "error": "Bu hisobda Tez robot ishlayapti. Boshqa hisob kerak."}, 400)
    body = await _api_body(request)
    password = str(body.get("password", ""))
    server = str(body.get("server", "")).strip()
    platform = str(body.get("platform", "mt5"))
    try:
        lot = round(float(str(body.get("lot", "0.01")).replace(",", ".")), 2)
    except ValueError:
        lot = 0
    if not (0 < len(password) <= 100) or platform not in ("mt4", "mt5"):
        return _api_json({"ok": False, "error": "Parolni yozing"}, 400)
    if len(server) > 60 or acc["broker"] not in server.lower():
        return _api_json({"ok": False, "error": f"Server nomi {MT5_BROKERS[acc['broker']]} serveri bo‘lishi kerak"}, 400)
    if not 0.01 <= lot <= mt5_cloud.MAX_LOT:
        return _api_json({"ok": False, "error": f"Lot 0.01 dan {mt5_cloud.MAX_LOT:g} gacha bo‘lsin"}, 400)
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "INSERT OR IGNORE INTO mt5_cloud (user_id, broker, login, lot, status) VALUES (?, ?, ?, ?, 'connecting')",
            (uid, acc["broker"], acc["account"], lot),
        )
        if not cur.rowcount:
            # xato bilan tugagan urinishni qayta boshlash mumkin
            cur = await db.execute("SELECT status, account_id FROM mt5_cloud WHERE user_id = ?", (uid,))
            status, account_id = await cur.fetchone()
            if status != "error" or account_id:
                return _api_json({"ok": False, "error": "Robot allaqachon ulangan. Avval uzing."}, 400)
            await db.execute("UPDATE mt5_cloud SET lot = ?, status = 'connecting', error = NULL WHERE user_id = ?", (lot, uid))
        await db.commit()
    _spawn(
        mt5_cloud.connect(
            DB_NAME, uid, acc["broker"], acc["account"], password, server, platform, lot, cloud_notify
        )
    )
    return _api_json({"ok": True})


async def api_cloud_disconnect(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    await mt5_cloud.disconnect(DB_NAME, int(user["id"]))
    return _api_json({"ok": True})


async def api_mt5_file(request):
    user = await _api_user(request)
    if not user:
        return _api_json({"ok": False, "error": "Telegram orqali oching"}, 401)
    uid = int(user["id"])
    acc = await mt5_get(uid)
    if not acc or acc["status"] != "approved":
        return _api_json({"ok": False, "error": "Avval hisobingiz tasdiqlanishi kerak"}, 403)
    wait_s = render_cooldown(uid)
    if wait_s:
        return _api_json({"ok": False, "error": f"{wait_s} soniyadan keyin qayta urinib ko‘ring"}, 429)
    ext = "mq4" if (await _api_body(request)).get("platform") == "mt4" else "mq5"
    with open(os.path.join(MT5_DIR, f"XAUUSD_Robot.{ext}"), encoding="utf-8") as f:
        source = f.read()
    # kalit fayl ichiga yozib beriladi: foydalanuvchi hech narsa kiritmaydi
    source = source.replace('RobotKey     = "";', f'RobotKey     = "{acc["robot_key"]}";')
    if PUBLIC_URL:
        source = source.replace("https://cpi-news-bot-production.up.railway.app", PUBLIC_URL)
    try:
        await bot.send_document(
            uid,
            BufferedInputFile(source.encode("utf-8-sig"), filename=f"XAUUSD_Robot.{ext}"),
            caption=f"🤖 {ext.replace('mq', 'MT')} robot fayli, kalitingiz ichida: boshqaga bermang. O‘rnatish tartibi mini saytdagi Robot bo‘limida. Avval demo hisobda sinang.",
        )
    except Exception:
        log.exception("Robot fayli yuborilmadi")
        return _api_json({"ok": False, "error": "Faylni yuborib bo‘lmadi"}, 500)
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("INSERT INTO robot_downloads VALUES (?, ?, ?)",
                         (uid, "mt4" if ext == "mq4" else "mt5", utc_now().strftime(TS_FMT)))
        await db.commit()
    return _api_json({"ok": True})


async def setup_menu_button():
    if not WEBAPP_URL:
        return
    try:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="🌐 Ilova", web_app=WebAppInfo(url=WEBAPP_URL))
        )
    except Exception:
        log.exception("Mini ilova tugmasi o'rnatilmadi")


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
        [KeyboardButton(text=GOLD_LABEL), KeyboardButton(text=REPORT_LABEL)],
        [KeyboardButton(text=NEWS_LABEL), KeyboardButton(text=SUB_LABEL)],
        [KeyboardButton(text=REF_LABEL), KeyboardButton(text=SUPPORT_LABEL)],
    ],
    resize_keyboard=True,
    input_field_placeholder="Bo‘limni tanlang yoki savol yozing",
)


ADMIN_LABEL = "🛠 Admin menyu"
admin_main_menu = ReplyKeyboardMarkup(
    keyboard=main_menu.keyboard[:-1] + [[KeyboardButton(text=REF_LABEL), KeyboardButton(text=ADMIN_LABEL)]],
    resize_keyboard=True,
    input_field_placeholder="Bo‘limni tanlang yoki savol yozing",
)


def menu_for(message: Message) -> ReplyKeyboardMarkup:
    return admin_main_menu if message.from_user and message.from_user.id in ADMIN_IDS else main_menu


NEWS_HELP = {
    "CPI": "AQShda narxlar qanchalik oshgani (inflyatsiya).",
    "NFP": "AQShda oyiga nechta yangi ish o‘rni ochilgani (mehnat bozori).",
    "FOMC": "AQSh markaziy bankining foiz stavkasi qarori.",
    "PPI": "Ishlab chiqaruvchilar narxlari o‘zgarishi.",
    "CORE_CPI": "Oziq-ovqat va yoqilg‘isiz inflyatsiya (asosiy ko‘rsatkich).",
    "GDP": "AQSh iqtisodiyoti o‘sishi (YaIM).",
}
NEWS_LIST_TEXT = "📜 <b>Natijalar tarixi</b>\n\nQaysi yangilikdan keyin oltin qanday yurganini ko‘rmoqchisiz? Tanlang 👇"

START_TEXT = (
    "Assalomu alaykum! 👋\n"
    "Bu bot oltin (XAU/USD) bo‘yicha signal va muhim yangiliklar tahlilini beradi.\n\n"
    "🥇 <b>Gold Signal</b> — oxirgi signal\n"
    "📅 <b>Kunlik hisobot</b> — kun natijalari (tugmani bosganingizda)\n"
    "🗓 <b>Haftalik newslar</b> — shu haftadagi muhim yangiliklar (kunlik va haftalik), natijalar tarixi va AI taxmini\n"
    "💎 <b>Obuna</b> — signal tariflari (Start, Pro, VIP) va to‘lov\n"
    "👥 <b>Referal</b> — 5 ta do‘st = +1 oy Start bonus\n"
    "💬 <b>Admin bilan bog‘lanish</b> — savol, to‘lov va chek bo‘yicha aloqa\n\n"
    "Yangi signal chiqsa, sizga avtomatik yuboriladi."
)
HELP_TEXT = (
    "ℹ️ <b>Bot qanday ishlaydi</b>\n\n"
    "🥇 <b>Gold Signal</b> — oltin (XAU/USD) bo‘yicha oxirgi signal: BUY/SELL, kirish zonasi, SL va TP.\n"
    "Bot bozorni kuzatadi: narx kuchli harakatdan keyin o‘sha harakat boshlangan zonaga qaytib burilsa, signal avtomatik keladi. "
    "Zonaga yetganda oldindan ogohlantirish yuboriladi.\n\n"
    "📅 <b>Kunlik hisobot</b> — kun davomida nechta TP, SL, bez ubitka bo‘lgani va pip natijasi.\n\n"
    "🗓 <b>Haftalik newslar</b> — bugungi va shu haftadagi muhim iqtisodiy yangiliklar kalendari (🔴 juda muhim, 🟠 muhim), "
    "shuningdek yangilikdan keyin oltin qanday yurgani va AI taxmini. "
    "Yangilikdan bir necha daqiqa oldin news signal yuboriladi.\n\n"
    "💎 <b>Obuna</b> — avtomatik signallar uchun 3 ta tarif: Start, Pro, VIP. To‘lovdan keyin chekni yuborasiz, admin tasdiqlaydi.\n"
    "👥 <b>Referal</b> — /ref yoki tugma orqali havolangizni oling; 5 ta tasdiqlangan do‘stga +1 oy Start bonus beriladi.\n\n"
    "To‘xtatish: /stop, qayta yoqish: /start.\n"
    "Savolingiz bo‘lsa, shunchaki yozing, AI javob beradi.\n\n"
    "💬 Admin bilan bog‘lanish: menyudagi «Admin bilan bog‘lanish» tugmasi orqali.\n\n"
    "⚠️ Bu moliyaviy maslahat emas. Risk o‘zingizda: SL ni doim qo‘ying."
)


def news_label(code: str) -> str:
    return dict(NEWS_TYPES)[code]


def news_list_kb() -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(text=label, callback_data=f"nw:{code}") for code, label in NEWS_TYPES]
    rows = [btns[i : i + 2] for i in range(0, len(btns), 2)]
    if WEBAPP_URL:
        rows.append(
            [InlineKeyboardButton(text="🌐 Jadval va PDF (mini ilova)", web_app=WebAppInfo(url=WEBAPP_URL + "?tab=history"))]
        )
    rows.append(
        [
            InlineKeyboardButton(text="📄 Hammasi PDF (1 yil)", callback_data="pdf:all:1"),
            InlineKeyboardButton(text="📄 Hammasi PDF (5 yil)", callback_data="pdf:all:5"),
        ]
    )
    rows.append([InlineKeyboardButton(text="⬅️ Orqaga", callback_data="cal:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def news_card_text(code: str) -> str:
    return (
        f"<b>{html.escape(news_label(code))}</b>\n"
        f"<i>{html.escape(NEWS_HELP[code])}</i>\n\n"
        "📜 <b>O‘tgan natijalar</b> — davrni tanlang: oltin shu yangilikdan keyin qancha yurgan.\n"
        "🔮 <b>AI signal</b> — keyingi shu yangilik uchun taxmin."
    )


def news_card_kb(code: str) -> InlineKeyboardMarkup:
    def hist(text: str, yrs: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=f"yrs:{code}:{yrs}")

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔮 AI signal (keyingi yangilik)", callback_data=f"fc:{code}")],
            [hist("📜 1 yil", "1"), hist("📜 2 yil", "2"), hist("📜 3 yil", "3"), hist("📜 5 yil", "5")],
            [hist("🗂 Barcha tarix", "all")],
            [
                InlineKeyboardButton(text="📄 PDF (1 yil)", callback_data=f"pdf:{code}:1"),
                InlineKeyboardButton(text="📄 PDF (5 yil)", callback_data=f"pdf:{code}:5"),
            ],
            [InlineKeyboardButton(text="⬅️ Orqaga", callback_data="nw:menu")],
        ]
    )


def news_back_kb(code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"⬅️ {code}", callback_data=f"nw:{code}"),
                InlineKeyboardButton(text="📰 Boshqa yangilik", callback_data="nw:menu"),
            ]
        ]
    )


async def edit_or_send(message: Message, text: str, kb: InlineKeyboardMarkup):
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception as e:
        if "not modified" in str(e):
            return
        await message.answer(text, parse_mode="HTML", reply_markup=kb)


# "/" menyusida faqat /start ko'rinadi; qolgan buyruqlar yozilsa ishlayveradi.
PUBLIC_COMMANDS = [
    BotCommand(command="start", description="Botni boshlash / asosiy menyu"),
]


async def setup_commands():
    try:
        await bot.set_my_commands(PUBLIC_COMMANDS)
        # Adminlarga oldin alohida ro'yxat berilgan, u o'chirilmasa turib qoladi.
        for admin in ADMIN_IDS:
            await bot.delete_my_commands(scope=BotCommandScopeChat(chat_id=admin))
    except Exception:
        log.exception("Buyruqlar menyusi o'rnatilmadi")


def is_admin(message: Message) -> bool:
    return bool(message.from_user) and message.from_user.id in ADMIN_IDS


@dp.message(CommandStart())
async def cmd_start(message: Message):
    uid = message.from_user.id
    await upsert_user(uid, 1)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2:
        payload = parts[1].strip()
        if payload.lower().startswith("ref_"):
            raw_id = payload[4:]
            if raw_id.isdigit():
                await register_referral(uid, int(raw_id))
    await send_safe_html(message, START_TEXT, reply_markup=menu_for(message))


@dp.message(Command("menu"))
async def cmd_menu(message: Message):
    await send_safe_html(message, "Asosiy menyu 👇", reply_markup=menu_for(message))


@dp.message(Command("help"))
@dp.message(F.text == HELP_LABEL)
async def cmd_help(message: Message):
    await send_safe_html(message, HELP_TEXT, reply_markup=menu_for(message))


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
    await send_safe_html(message, "✅ CPI uchun 2 ta test yozuv qo‘shildi (▲ va ▼). O‘chirish: /cleartest")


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
async def legacy_news_button(message: Message):
    code = {label: c for c, label in NEWS_TYPES}[message.text]
    await message.answer("Menyu yangilandi 👇", reply_markup=menu_for(message))
    await send_safe_html(message, news_card_text(code), reply_markup=news_card_kb(code))


@dp.callback_query(F.data.startswith("nw:"))
async def news_nav(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    key = callback.data.split(":", 1)[1]
    if key == "menu":
        await edit_or_send(callback.message, NEWS_LIST_TEXT, news_list_kb())
    elif key in VALID_CODES:
        await edit_or_send(callback.message, news_card_text(key), news_card_kb(key))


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
            f"<b>{html.escape(code)}</b> ({period_lbl}) bo‘yicha hali ma’lumot yo‘q. "
            "Ma’lumot kelgach, shu yerda ko‘rinadi.",
            reply_markup=news_back_kb(code),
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
    await send_safe_html(callback.message, header + "\n".join(items), reply_markup=news_back_kb(code))


@dp.message(F.text.in_([NEWS_LABEL, *OLD_NEWS_LABELS]))
async def news_menu(message: Message):
    if message.text in OLD_NEWS_LABELS:
        await message.answer("Menyu yangilandi 👇", reply_markup=menu_for(message))
    await send_safe_html(message, CAL_MENU_TEXT, reply_markup=cal_menu_kb())


LEGACY_LABELS = {
    "📰 Yangiliklar tarixi": "cal",
    "🔮 Yangilik taxmini": "list",
    "🥇 Gold signal": "gold",
    "💎 Tariflar / Obuna": "plans",
}


@dp.message(F.text.in_(list(LEGACY_LABELS)))
async def legacy_other_menu(message: Message):
    await message.answer("Menyu yangilandi 👇", reply_markup=menu_for(message))
    kind = LEGACY_LABELS[message.text]
    if kind == "cal":
        await send_safe_html(message, CAL_MENU_TEXT, reply_markup=cal_menu_kb())
    elif kind == "list":
        await send_safe_html(message, NEWS_LIST_TEXT, reply_markup=news_list_kb())
    elif kind == "gold":
        await gold_latest(message)
    else:
        await send_safe_html(message, await plans_text(message.from_user.id), reply_markup=plans_kb())


@dp.message(F.text == FORECAST_LABEL)
async def legacy_forecast_button(message: Message):
    await message.answer("Menyu yangilandi 👇", reply_markup=menu_for(message))
    await send_safe_html(message, NEWS_LIST_TEXT, reply_markup=news_list_kb())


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
        await wait.edit_text(sig["text"], parse_mode="HTML", reply_markup=news_back_kb(code))
    except Exception:
        try:
            await wait.delete()
        except Exception:
            pass
        await send_safe_html(callback.message, sig["text"])


@dp.message(F.text.in_([GOLD_LABEL, "Gold Signal"]))
async def gold_latest(message: Message):
    sig = await latest_gold_signal()
    if not sig:
        await send_safe_html(message, "Hozircha gold signal berilmagan.")
        return
    if not await can_see_signals(message.from_user.id):
        pips = f" ({sig['result_pips']:+.0f} pip)" if sig.get("result_pips") is not None else ""
        await send_safe_html(
            message,
            "🔒 <b>Signallar faqat obunachilar uchun.</b>\n"
            f"Oxirgi signal holati: {GOLD_STATUS_LABEL[sig['status']]}{pips}\n\n"
            "💎 Obuna bo‘lsangiz, kirish zonasi, SL va TP darajalarini avtomatik olasiz.",
            reply_markup=plans_kb(),
        )
        return
    await send_safe_html(message, "<b>Oxirgi signal:</b>\n\n" + await render_gold_signal(sig))


def report_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Bugun", callback_data="rep:0"),
                InlineKeyboardButton(text="Kecha", callback_data="rep:1"),
                InlineKeyboardButton(text="2 kun oldin", callback_data="rep:2"),
            ]
        ]
    )


async def gold_report_for(day: date, user_id: int) -> str:
    """Hamma uchun jonli hisobot; adminga sinov rejimi signallari ham qo‘shiladi."""
    text = await gold_report_text(day)
    if user_id in ADMIN_IDS and await gold_signals_for_day(day, paper=1):
        paper = await gold_report_text(day, scope="paper")
        text = f"{text}\n\n{paper}" if await gold_signals_for_day(day, paper=0) else paper
    return text[:4000]


@dp.message(F.text.in_([REPORT_LABEL, "Kunlik hisobot"]))
async def gold_report_menu(message: Message):
    text = await gold_report_for(local_now().date(), message.from_user.id)
    await send_safe_html(message, text, reply_markup=report_kb())


@dp.callback_query(F.data.startswith("rep:"))
async def gold_report_cb(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    try:
        back = int(callback.data.split(":", 1)[1])
    except ValueError:
        return
    if not 0 <= back <= 30:
        return
    day = local_now().date() - timedelta(days=back)
    await send_safe_html(message=callback.message, text=await gold_report_for(day, callback.from_user.id))


@dp.message(Command("report"))
async def cmd_report(message: Message):
    parts = (message.text or "").split()
    try:
        day = datetime.strptime(parts[1], "%Y-%m-%d").date() if len(parts) > 1 else local_now().date()
    except ValueError:
        await send_safe_html(message, "Foydalanish: <code>/report 2026-12-16</code>")
        return
    await send_safe_html(message, await gold_report_for(day, message.from_user.id), reply_markup=report_kb())


@dp.message(Command("signal"))
async def cmd_signal(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    usage = (
        "Foydalanish: <code>/signal BUY 2650 2640 2660 2670</code>\n"
        "(yo‘nalish, kirish, SL, TP1, TP2; oxiriga izoh yozish mumkin)"
    )
    parts = (message.text or "").split(maxsplit=6)
    if len(parts) < 6:
        await send_safe_html(message, usage)
        return
    side = normalize_side(parts[1])
    try:
        entry, sl, tp1, tp2 = (float(x.replace(",", ".")) for x in parts[2:6])
    except ValueError:
        side = None
    if side is None:
        await send_safe_html(message, usage)
        return
    err = validate_levels(side, entry, sl, tp1, tp2)
    if err:
        await send_safe_html(message, "⚠️ " + html.escape(err))
        return
    sig, created = await create_gold_signal(side, entry, sl, tp1, tp2, parts[6][:200] if len(parts) > 6 else "")
    if not created:
        await send_safe_html(message, f"⚠️ Xuddi shunday signal 2 daqiqa ichida allaqachon berilgan (#{sig['id']}).")
        return
    gold_text = await render_gold_signal(sig)
    sent, failed = await broadcast(gold_text, "gold", markup=chart_kb(sig))
    await send_safe_html(
        message,
        f"✅ Signal #{sig['id']} yuborildi: {sent} ta, xato: {failed} ta.\n"
        "Natija chiqqach, pastdagi tugmalardan birini bosing:",
        reply_markup=result_kb(sig["id"], bool(sig.get("tp3"))),
    )


@dp.message(Command("open"))
async def cmd_open(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    rows = await open_gold_signals()
    if not rows:
        await send_safe_html(message, "Ochiq signal yo‘q.")
        return
    for sig in reversed(rows):
        await send_safe_html(message, await render_gold_signal(sig), reply_markup=result_kb(sig["id"], bool(sig.get("tp3"))))


@dp.message(Command("result"))
async def cmd_result(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    parts = (message.text or "").split()
    try:
        sid, status = int(parts[1]), parts[2].upper()
    except (IndexError, ValueError):
        status, sid = "", 0
    if status not in GOLD_RESULT_KEYS:
        await send_safe_html(message, "Foydalanish: <code>/result 12 tp1</code> (tp1, tp2, be, sl, cancel)")
        return
    sig, changed = await set_gold_result(sid, status)
    if not sig:
        await send_safe_html(message, "Bunday signal topilmadi.")
    elif not changed:
        await send_safe_html(message, "Bu natija allaqachon kiritilgan.")
    else:
        sent, _failed = await broadcast(render_result_update(sig), "result")
        await send_safe_html(message, f"✅ #{sid}: natija saqlandi va yuborildi ({sent} ta).")


@dp.callback_query(F.data.startswith("gres:"))
async def gold_result_cb(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Faqat admin.", show_alert=True)
        return
    await callback.answer()
    if not callback.message:
        return
    try:
        _, sid, status = callback.data.split(":")
        sid = int(sid)
    except ValueError:
        return
    if status not in GOLD_RESULT_KEYS:
        return
    sig, changed = await set_gold_result(sid, status)
    if not sig:
        await callback.message.answer("Bunday signal topilmadi.")
    elif not changed:
        await callback.message.answer("Bu natija allaqachon kiritilgan.")
    else:
        _spawn(broadcast(render_result_update(sig), "result"))
        await callback.message.answer(
            f"✅ #{sid}: {GOLD_STATUS_LABEL[status]} saqlandi, obunachilarga yuborilmoqda."
        )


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
    d = normalize_direction(payload.get("direction") or payload.get("side") or payload.get("action"))
    if d:
        return d
    if raw_move:
        return "▲" if raw_move > 0 else "▼"
    o, c = payload.get("open"), payload.get("close")
    if o is not None and c is not None:
        diff = float(c) - float(o)
        if diff:
            return "▲" if diff > 0 else "▼"
    return None


async def health_check(request: web.Request):
    return web.json_response({"ok": True, "status": "running"})


async def _wh_bar(payload: dict) -> web.Response:
    try:
        def pick(*keys):
            for k in keys:
                if payload.get(k) is not None:
                    return float(payload[k])
            raise KeyError(keys[0])

        o, h, l, c = pick("o", "open"), pick("h", "high"), pick("l", "low"), pick("c", "close")
    except (KeyError, ValueError, TypeError):
        return web.json_response({"ok": False, "error": "o, h, l, c kerak"}, status=400)
    if min(o, h, l, c) <= 0 or h < max(o, c, l) or l > min(o, c, h):
        return web.json_response({"ok": False, "error": "noto'g'ri sham ma'lumoti"}, status=400)
    bar = {"ts": utc_now().strftime(TS_FMT), "o": o, "h": h, "l": l, "c": c}
    await store_bar(bar)
    _spawn(process_bar(bar))
    return web.json_response({"ok": True})


async def _wh_gold_signal(payload: dict) -> web.Response:
    try:
        side = normalize_side(payload.get("side") or payload.get("direction") or payload.get("action"))
        entry, sl, tp1, tp2 = (float(payload[k]) for k in ("entry", "sl", "tp1", "tp2"))
    except (KeyError, ValueError, TypeError):
        return web.json_response({"ok": False, "error": "side, entry, sl, tp1, tp2 kerak"}, status=400)
    if side is None:
        return web.json_response({"ok": False, "error": "side: buy yoki sell bo'lishi kerak"}, status=400)
    err = validate_levels(side, entry, sl, tp1, tp2)
    if err:
        return web.json_response({"ok": False, "error": err}, status=400)
    sig, created = await create_gold_signal(side, entry, sl, tp1, tp2, str(payload.get("note") or "")[:200])
    if created and payload.get("broadcast", True):
        async def _send_gold_signal_task(s: dict):
            text = await render_gold_signal(s)
            await broadcast(text, "gold", markup=chart_kb(s))

        _spawn(_send_gold_signal_task(sig))
    return web.json_response({"ok": True, "id": sig["id"], "duplicate": not created})


async def _wh_gold_result(payload: dict) -> web.Response:
    try:
        sid = int(payload["id"])
    except (KeyError, ValueError, TypeError):
        return web.json_response({"ok": False, "error": "id kerak"}, status=400)
    status = str(payload.get("status", "")).upper().strip()
    if status not in GOLD_RESULT_KEYS:
        return web.json_response({"ok": False, "error": "status: tp1, tp2, be, sl, cancel"}, status=400)
    sig, changed = await set_gold_result(sid, status)
    if not sig:
        return web.json_response({"ok": False, "error": "signal topilmadi"}, status=404)
    if changed and payload.get("broadcast", True):
        _spawn(broadcast(render_result_update(sig), "result"))
    return web.json_response({"ok": True, "changed": changed})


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

    kind = str(payload.get("type") or "event").lower().strip()
    if kind == "bar":
        return await _wh_bar(payload)
    if kind == "signal":
        return await _wh_gold_signal(payload)
    if kind == "result":
        return await _wh_gold_result(payload)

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
    app.router.add_get("/", miniapp_page)
    app.router.add_get("/favicon.ico", lambda request: web.Response(status=204))
    app.router.add_get("/health", health_check)
    app.router.add_post("/webhook/tv", tv_webhook)
    app.router.add_get("/app", miniapp_page)
    app.router.add_post("/api/plans", api_plans)
    app.router.add_get("/api/price", api_price)
    app.router.add_post("/api/robot", api_robot)
    app.router.add_post("/api/robot/stats", api_robot_stats)
    app.router.add_post("/api/robot/chat", api_robot_chat)
    app.router.add_post("/api/mt5/register", api_mt5_register)
    app.router.add_post("/api/mt5/file", api_mt5_file)
    app.router.add_get("/api/mt5/signal", api_mt5_signal)
    app.router.add_get("/video/{name}", media_file)
    app.router.add_get("/voice/{robot}", api_robot_hello)
    app.router.add_get("/say/{key}", api_robot_say)
    app.router.add_post("/api/robot/call", api_robot_call)
    app.router.add_post("/api/cloud/connect", api_cloud_connect)
    app.router.add_post("/api/cloud/disconnect", api_cloud_disconnect)
    app.router.add_post("/api/scalp/connect", api_scalp_connect)
    app.router.add_post("/api/scalp/disconnect", api_scalp_disconnect)
    app.router.add_post("/api/subscribe", api_subscribe)
    app.router.add_post("/api/history", api_history)
    app.router.add_post("/api/send_pdf", api_send_pdf)
    app.router.add_post("/api/referral", api_referral)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    return runner


async def main():
    await init_db()
    await mt5_cloud.init(DB_NAME)
    await mt5_scalp.init(DB_NAME)
    await robot_chat.init(DB_NAME)
    await news_demo.init(DB_NAME)
    await channels.init(DB_NAME)
    await shadow.init(
        DB_NAME,
        pip=PIP_SIZE,
        max_min=SIGNAL_MAX_MIN,
        cooldown_min=SIGNAL_COOLDOWN_MIN,
        max_day=MAX_SIGNALS_PER_DAY,
        max_sl_day=MAX_SL_PER_DAY,
        be_arm=BE_ARM_PIPS,
        be_pull=BE_PULLBACK_PIPS,
        utc_offset=LOCAL_TZ.utcoffset(utc_now().replace(tzinfo=None)),
    )
    await load_bars()
    await setup_commands()
    await setup_menu_button()
    runner = await start_web()
    if not ADMIN_IDS:
        log.warning("ADMIN_IDS berilmagan: statistika va admin buyruqlari ishlamaydi.")
    _spawn(news_loop())
    _spawn(price_poll_loop())
    _spawn(backfill_loop())
    _spawn(cloud_loop())
    _spawn(channel_loop())
    _spawn(scalp_loop())
    _spawn(analysis_loop())
    register_support_handlers(
        dp=dp,
        bot=bot,
        admin_ids=ADMIN_IDS,
        db_path=DB_NAME,
        send_safe_html=send_safe_html,
        qa_handler=qa_handler,
    )
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
