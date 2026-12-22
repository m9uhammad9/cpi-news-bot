import asyncio
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import aiosqlite
import aiohttp
from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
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

REPORT_HOUR = int(os.getenv("REPORT_HOUR", "23")) % 24
REPORT_MINUTE = int(os.getenv("REPORT_MINUTE", "0")) % 60
STATS_HOUR = int(os.getenv("STATS_HOUR", "23")) % 24
STATS_MINUTE = int(os.getenv("STATS_MINUTE", "30")) % 60

MAX_SIGNALS_PER_DAY = int(os.getenv("MAX_SIGNALS_PER_DAY", "10"))
SIGNAL_COOLDOWN_MIN = int(os.getenv("SIGNAL_COOLDOWN_MIN", "10"))
SIGNAL_MAX_MIN = int(os.getenv("SIGNAL_MAX_MIN", "180"))
DEFAULT_MODE = "live" if os.getenv("SIGNAL_MODE", "paper").strip().lower() == "live" else "paper"
TRADE_START_UTC = int(os.getenv("TRADE_START_UTC", "7")) % 24
TRADE_END_UTC = int(os.getenv("TRADE_END_UTC", "20")) % 24
NEWS_LEAD_MIN = int(os.getenv("NEWS_LEAD_MIN", "5"))
MILESTONE_50_PIPS = float(os.getenv("MILESTONE_50_PIPS", "50"))
BE_ARM_PIPS = float(os.getenv("BE_ARM_PIPS", "40"))
BE_PULLBACK_PIPS = float(os.getenv("BE_PULLBACK_PIPS", "15"))
PRE_ALERT_PIPS = float(os.getenv("PRE_ALERT_PIPS", "8"))
SL_STEPS = (10, 15, 20)
TP_PIPS = (100, 150, 200)
ZONE_PIPS = 3
TWELVEDATA_API_KEY = os.getenv("TWELVEDATA_API_KEY", "").strip()
PRICE_SYMBOL = os.getenv("PRICE_SYMBOL", "XAU/USD").strip()
PAY_DETAILS_ENV = os.getenv("PAY_DETAILS", "").strip()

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
OLD_NEWS_LABELS = ("📰 News natijalar", "📰 Yangiliklar")
SUB_LABEL = "💎 Obuna"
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
dp = Dispatcher()
_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
_signal_locks = {code: asyncio.Lock() for code in VALID_CODES}
_last_ai: dict[int, float] = {}
_bg_tasks: set[asyncio.Task] = set()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _spawn(coro):
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return task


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
        ):
            if name not in gcols:
                await db.execute(f"ALTER TABLE gold_signals ADD COLUMN {name} {ddl}")
        await db.execute(
            "CREATE TABLE IF NOT EXISTS bars (ts TEXT PRIMARY KEY, o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL)"
        )
        await db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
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
):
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


async def broadcast(text: str, kind: str = "other", seq: int = 0) -> tuple[int, int]:
    sent = failed = admin_ok = 0
    for uid in await get_recipients(kind, seq):
        ok = False
        try:
            await bot.send_message(uid, text, parse_mode="HTML")
            ok = True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.send_message(uid, text, parse_mode="HTML")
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
    side, price = pre["side"], pre["price"]
    z = ZONE_PIPS * PIP_SIZE
    zl, zh = (price - z, price) if side == "BUY" else (price, price + z)
    return (
        f"{_time_line()}\n"
        f"⏳ <b>{side} kutilmoqda</b> — narx zonaga yaqinlashdi.\n"
        f"🎯 Kirish zonasi: <code>{zl:.2f} – {zh:.2f}</code>\n"
        f"📍 Likvidlik darajasi: <code>{pre['level']:.2f}</code>\n"
        "Tasdiqlangan signal va SL/TP impuls yopilgach yuboriladi."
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


async def daily_report_loop():
    while True:
        now = local_now()
        target = now.replace(hour=REPORT_HOUR, minute=REPORT_MINUTE, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        delay = (target.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds()
        await asyncio.sleep(max(delay, 1))
        try:
            day = target.date()
            if await gold_signals_for_day(day, paper=0):
                await broadcast((await gold_report_text(day))[:4000], "report")
            if await gold_signals_for_day(day, paper=1):
                await notify_admins((await gold_report_text(day, scope="paper"))[:4000])
        except Exception:
            log.exception("Kunlik hisobotda xato")
        await asyncio.sleep(2)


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


async def daily_stats_loop():
    while True:
        now = local_now()
        target = now.replace(hour=STATS_HOUR, minute=STATS_MINUTE, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        delay = (target.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds()
        await asyncio.sleep(max(delay, 1))
        try:
            day = target.date()
            await notify_admins(await stats_text(day, day, f"Kunlik statistika — {day:%d.%m.%Y}"))
            if (day + timedelta(days=1)).day == 1:
                first, last = month_range(day.replace(day=1))
                await notify_admins(await stats_text(first, last, f"Oylik statistika — {first:%Y-%m}"))
        except Exception:
            log.exception("Statistika yuborishda xato")
        await asyncio.sleep(2)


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
    return await broadcast(text, kind, int(sig.get("seq") or 0))


async def dispatch(text: str, kind: str, seq: int = 0):
    if await signal_mode() == "live":
        return await broadcast(text, kind, seq)
    await notify_admins("🧪 <b>SINOV REJIMI</b> (obunachilarga yuborilmadi)\n" + text)
    return 0, 0


BARS: list[dict] = []
_bar_lock = asyncio.Lock()
_last_prealert: dict[str, float] = {}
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
    cutoff = (utc_now() - timedelta(days=3)).strftime(TS_FMT)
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


def parse_twelve(data: dict, now: datetime) -> list[dict]:
    out = []
    for v in reversed(data.get("values") or []):
        try:
            open_t = datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            o, h, l, c = (float(v[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, ValueError, TypeError):
            continue
        close_t = open_t + timedelta(minutes=1)
        if close_t > now:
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


async def price_poll_loop():
    if not TWELVEDATA_API_KEY:
        return
    log.info("Narx manbai: Twelve Data (%s)", PRICE_SYMBOL)
    while True:
        try:
            now = utc_now()
            if now.weekday() < 5 and TRADE_START_UTC <= now.hour < TRADE_END_UTC:
                await poll_once()
        except Exception:
            log.exception("Narx so'rovida xato")
        await asyncio.sleep(max(63 - utc_now().second, 1))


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


def detect_prealert(bars: list[dict]) -> dict | None:
    if len(bars) < 40:
        return None
    a = atr(bars)
    if not a or a <= 0:
        return None
    last = bars[-1]
    if last["h"] - last["l"] < 0.8 * a:
        return None
    ref = bars[-31:-1]
    sw_hi, sw_lo = max(b["h"] for b in ref), min(b["l"] for b in ref)
    near = PRE_ALERT_PIPS * PIP_SIZE
    if sw_hi - last["c"] <= near and last["c"] >= sw_hi - near:
        return {"side": "SELL", "level": sw_hi, "price": last["c"]}
    if last["c"] - sw_lo <= near and last["c"] <= sw_lo + near:
        return {"side": "BUY", "level": sw_lo, "price": last["c"]}
    return None


async def publish_auto_signal(det: dict) -> dict | None:
    side, entry, s = det["side"], round(det["entry"], 2), det["sl_pips"]
    sgn = 1 if side == "BUY" else -1
    sl = round(entry - sgn * s * PIP_SIZE, 2)
    tp1, tp2, tp3 = (round(entry + sgn * p * PIP_SIZE, 2) for p in TP_PIPS)
    err = validate_levels(side, entry, sl, tp1, tp2)
    if err:
        log.warning("Avto-signal darajalari noto'g'ri: %s", err)
        return None
    z = ZONE_PIPS * PIP_SIZE
    zone_lo, zone_hi = (round(entry - z, 2), entry) if side == "BUY" else (entry, round(entry + z, 2))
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
        await send_event(sig, await render_gold_signal(sig), "gold")
    return sig if created else None


async def live_signals() -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM gold_signals WHERE live = 1 ORDER BY id ASC")
        return [dict(r) for r in await cur.fetchall()]


async def has_open_live() -> bool:
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("SELECT COUNT(*) FROM gold_signals WHERE live = 1 AND status = 'OPEN'")
        return int((await cur.fetchone())[0]) > 0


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

    # 1) Stop (konservativ: bir shamda ham stop, ham TP bo'lsa, stop birinchi)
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

    # 2) TP darajalari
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

    # 3) Vaqt tugadi
    age_min = (utc_now() - _parse_ts(sig["created_at"])).total_seconds() / 60
    if age_min >= SIGNAL_MAX_MIN:
        if status == "OPEN":
            pips = round(((c - entry) if buy else (entry - c)) / PIP_SIZE, 1)
            new, changed = await set_gold_result(sig["id"], "EXP", pips=pips)
            if changed:
                await send_event(new, render_result_update(new), "result")
        else:
            await update_signal_fields(sig["id"], live=0)
        return

    # 4) Bez ubitka ogohlantirishi
    if status == "OPEN" and not sig.get("be_sent"):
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


async def engine_step():
    now = utc_now()
    if now.weekday() >= 5 or not (TRADE_START_UTC <= now.hour < TRADE_END_UTC):
        return
    if not bars_ok(BARS):
        return
    if (now - _parse_ts(BARS[-1]["ts"])).total_seconds() > 180:
        return
    todays = await count_today_auto()
    if len(todays) >= MAX_SIGNALS_PER_DAY or await has_open_live():
        return
    if todays:
        last = max(_parse_ts(s["created_at"]) for s in todays)
        if (now - last).total_seconds() < SIGNAL_COOLDOWN_MIN * 60:
            return
    det = detect_signal(BARS)
    if det:
        await publish_auto_signal(det)
        return
    pre = detect_prealert(BARS)
    if pre:
        key = f"{pre['side']}:{pre['level']:.1f}"
        if time.monotonic() - _last_prealert.get(key, -1e9) >= 900:
            _last_prealert[key] = time.monotonic()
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
    if hist["bias"] in ("BUY", "SELL") and fresh and len(await count_today_auto()) < MAX_SIGNALS_PER_DAY:
        await publish_auto_signal(
            {
                "side": hist["bias"],
                "strategy": "NEWS",
                "entry": BARS[-1]["c"],
                "sl_pips": SL_STEPS[-1],
                "reason": f"{news_label(code)}: tarixiy ustunlik. Yangilik paytida spred kengayadi, shuning uchun SL {SL_STEPS[-1]} pip.",
            }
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
            await record_reactions()
            await subs_tick()
            await feed_watchdog()
        except Exception:
            log.exception("News/watchdog xatosi")
        await asyncio.sleep(15)


# Admin buyruqlari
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
                await db.execute("DELETE FROM news_schedule
