import asyncio
import hmac
import html
import io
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
    BotCommand,
    BotCommandScopeChat,
    BufferedInputFile,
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
from PIL import Image, ImageDraw, ImageFont

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("xauusd-bot")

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
BE_ARM_PIPS = float(os.getenv("BE_ARM_PIPS", "40"))
BE_PULLBACK_PIPS = float(os.getenv("BE_PULLBACK_PIPS", "15"))
PRE_ALERT_PIPS = float(os.getenv("PRE_ALERT_PIPS", "4"))
SL_STEPS = (10, 15, 20)
TP_PIPS = (100, 150, 200)
ZONE_PIPS = 3
TWELVEDATA_API_KEY = os.getenv("TWELVEDATA_API_KEY", "").strip()
PRICE_SYMBOL = os.getenv("PRICE_SYMBOL", "XAU/USD").strip()
FF_WEEK_JSON_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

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
NEWS_LABEL = "📰 News natijalar"
WEEKLY_DAILY_LABEL = "🗓 Haftalik & Kunlik News"
OLD_NEWS_LABEL = "📰 Yangiliklar"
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


def local_now() -> datetime:
    return utc_now().astimezone(LOCAL_TZ)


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


async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("""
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
        """)
        await db.execute("""
            DELETE FROM cpi_events WHERE id NOT IN (
                SELECT MAX(id) FROM cpi_events GROUP BY news_code, event_date
            )
        """)
        await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_event ON cpi_events(news_code, event_date)")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS calendar_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_date TEXT NOT NULL,
                event_time TEXT NOT NULL,
                currency TEXT NOT NULL,
                impact TEXT NOT NULL,
                title TEXT NOT NULL,
                actual TEXT DEFAULT '',
                forecast TEXT DEFAULT '',
                previous TEXT DEFAULT '',
                synced_at TEXT NOT NULL,
                UNIQUE(event_date, event_time, currency, title)
            )
        """)
        await db.commit()


def _parse_ff_datetime(raw_date: str) -> tuple[str, str]:
    if not raw_date:
        now = local_now()
        return now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
    try:
        dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00")).astimezone(LOCAL_TZ)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M")
    except Exception:
        return raw_date[:10], "00:00"


async def sync_ff_calendar(force: bool = False) -> int:
    now_str = utc_now().strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_NAME) as db:
        if not force:
            cur = await db.execute("SELECT MAX(synced_at) FROM calendar_events")
            row = await cur.fetchone()
            if row and row[0]:
                try:
                    last_dt = datetime.strptime(row[0], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
                    if utc_now() - last_dt < timedelta(hours=3):
                        cnt_cur = await db.execute("SELECT COUNT(*) FROM calendar_events")
                        cnt_row = await cnt_cur.fetchone()
                        if cnt_row and cnt_row[0] > 0:
                            return int(cnt_row[0])
                except Exception:
                    pass
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(FF_WEEK_JSON_URL) as resp:
                if resp.status != 200:
                    return 0
                data = await resp.json(content_type=None)
    except Exception:
        log.exception("Forex Factory kalendarini yuklashda xato")
        return 0
    if not isinstance(data, list):
        return 0
    inserted = 0
    async with aiosqlite.connect(DB_NAME) as db:
        for item in data:
            ev_date, ev_time = _parse_ff_datetime(str(item.get("date", "")))
            currency = str(item.get("country", "")).upper().strip()
            impact = str(item.get("impact", "")).strip()
            title = str(item.get("title", "")).strip()
            if not currency or not title:
                continue
            await db.execute(
                """
                INSERT OR REPLACE INTO calendar_events (
                    event_date, event_time, currency, impact, title,
                    actual, forecast, previous, synced_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev_date,
                    ev_time,
                    currency,
                    impact,
                    title,
                    str(item.get("actual") or "").strip(),
                    str(item.get("forecast") or "").strip(),
                    str(item.get("previous") or "").strip(),
                    now_str,
                ),
            )
            inserted += 1
        await db.commit()
    return inserted


async def get_calendar_rows(period: str, only_usd: bool = False) -> list[dict]:
    await sync_ff_calendar(force=False)
    today = local_now().date()
    week_start = (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d")
    week_end = (today + timedelta(days=6 - today.weekday())).strftime("%Y-%m-%d")
    today_str = today.strftime("%Y-%m-%d")
    sql = "SELECT * FROM calendar_events WHERE "
    params: list[object] = []
    if period == "daily":
        sql += "event_date = ?"
        params.append(today_str)
    else:
        sql += "event_date BETWEEN ? AND ?"
        params.extend([week_start, week_end])
    if only_usd:
        sql += " AND currency = 'USD'"
    sql += " ORDER BY event_date ASC, event_time ASC, id ASC LIMIT 80"
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(sql, params)
        rows = [dict(r) for r in await cur.fetchall()]
    if not rows:
        await sync_ff_calendar(force=True)
        async with aiosqlite.connect(DB_NAME) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(sql, params)
            rows = [dict(r) for r in await cur.fetchall()]
    return rows


def _impact_color(impact: str) -> tuple[int, int, int]:
    low = impact.lower()
    if "high" in low or "red" in low:
        return (211, 47, 47)
    if "medium" in low or "orange" in low:
        return (239, 108, 0)
    return (249, 168, 37)


def render_calendar_image(title: str, rows: list[dict]) -> bytes:
    font = ImageFont.load_default()
    row_h = 28
    header_h = 68
    width = 1120
    height = header_h + max(1, len(rows)) * row_h + 24
    img = Image.new("RGB", (width, height), (244, 246, 249))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, width, 40], fill=(38, 50, 56))
    draw.text((16, 13), title[:95], fill=(255, 255, 255), font=font)
    cols = [
        (12, "Date"), (110, "Time"), (185, "Curr"), (265, "Impact"),
        (355, "Event"), (810, "Actual"), (910, "Forecast"), (1010, "Previous"),
    ]
    draw.rectangle([0, 40, width, header_h], fill=(207, 216, 220))
    for x, label in cols:
        draw.text((x, 49), label, fill=(20, 20, 20), font=font)
    for idx, r in enumerate(rows):
        y0 = header_h + idx * row_h
        y1 = y0 + row_h
        bg = (255, 255, 255) if idx % 2 == 0 else (238, 242, 246)
        draw.rectangle([0, y0, width, y1], fill=bg)
        draw.line([0, y1, width, y1], fill=(210, 215, 220), width=1)
        draw.rectangle([268, y0 + 7, 326, y1 - 7], fill=_impact_color(str(r.get("impact", ""))))
        draw.text((12, y0 + 8), str(r.get("event_date", ""))[5:], fill=(30, 30, 30), font=font)
        draw.text((110, y0 + 8), str(r.get("event_time", "")), fill=(30, 30, 30), font=font)
        draw.text((185, y0 + 8), str(r.get("currency", "")), fill=(15, 23, 42), font=font)
        draw.text((355, y0 + 8), str(r.get("title", ""))[:68], fill=(15, 23, 42), font=font)
        draw.text((810, y0 + 8), str(r.get("actual", ""))[:12], fill=(22, 101, 52), font=font)
        draw.text((910, y0 + 8), str(r.get("forecast", ""))[:12], fill=(30, 41, 59), font=font)
        draw.text((1010, y0 + 8), str(r.get("previous", ""))[:12], fill=(153, 27, 27), font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


main_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=GOLD_LABEL), KeyboardButton(text=REPORT_LABEL)],
        [KeyboardButton(text=WEEKLY_DAILY_LABEL), KeyboardButton(text=NEWS_LABEL)],
        [KeyboardButton(text=HELP_LABEL)],
    ],
    resize_keyboard=True,
    input_field_placeholder="Bo‘limni tanlang yoki savol yozing",
)

weekly_daily_kb = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(text="📆 Kunlik News", callback_data="wd:daily"),
            InlineKeyboardButton(text="🗓 Haftalik News", callback_data="wd:weekly"),
        ],
        [
            InlineKeyboardButton(text="🥇 USD/XAUUSD (Bugun)", callback_data="wd:daily_usd"),
            InlineKeyboardButton(text="🔄 Yangilash", callback_data="wd:refresh"),
        ],
    ]
)


@dp.message(CommandStart())
async def cmd_start(message: Message):
    await send_safe_html(
        message,
        "Assalomu alaykum! XAU/USD botiga xush kelibsiz.\n\n"
        "• <b>🗓 Haftalik & Kunlik News</b> — bugungi va haftalik Forex Factory jadvali (matn + rasm).",
        reply_markup=main_menu,
    )


@dp.message(F.text == WEEKLY_DAILY_LABEL)
async def weekly_daily_menu(message: Message):
    await send_safe_html(
        message,
        "Qaysi davr bo‘yicha yangiliklarni ko‘rmoqchisiz?\n"
        "⚠️ <i>Eslatma: XAU/USD yuqori volatillikka ega — muhim relizlarda Stop Loss ishlating.</i>",
        reply_markup=weekly_daily_kb,
    )


@dp.callback_query(F.data.startswith("wd:"))
async def weekly_daily_cb(callback: CallbackQuery):
    mode = callback.data.split(":", 1)[1]
    await callback.answer()
    if not callback.message:
        return
    if mode == "refresh":
        cnt = await sync_ff_calendar(force=True)
        await send_safe_html(
            callback.message,
            f"✅ Forex Factory kalendari yangilandi (<b>{cnt} ta</b> yozuv).",
            reply_markup=weekly_daily_kb,
        )
        return
    only_usd = mode == "daily_usd"
    period = "daily" if mode in ("daily", "daily_usd") else "weekly"
    rows = await get_calendar_rows(period=period, only_usd=only_usd)
    if not rows:
        await send_safe_html(
            callback.message,
            "⚠️ Hozircha kalendar ma’lumotlari topilmadi. <b>🔄 Yangilash</b> tugmasini bosing.",
            reply_markup=weekly_daily_kb,
        )
        return
    high_rows = [r for r in rows if "high" in str(r.get("impact", "")).lower()]
    label = (
        "Bugungi USD / XAUUSD News"
        if mode == "daily_usd"
        else ("Kunlik News" if period == "daily" else "Haftalik News")
    )
    alert_lines = [
        f"🚨 <b>{html.escape(label)}</b> — jami <b>{len(rows)} ta</b> reliz, yuqori ta’sirli: <b>{len(high_rows)} ta</b>.",
        "⚠️ <i>Ogohlantirish: Qizil (High Impact) vaqtlarda spred kengayishi mumkin.</i>",
    ]
    for r in (high_rows or rows)[:8]:
        alert_lines.append(
            f"• <code>{html.escape(r['event_date'][5:])} {html.escape(r['event_time'])}</code> "
            f"<b>{html.escape(r['currency'])}</b> — {html.escape(r['title'])}"
        )
    await send_safe_html(callback.message, "\n".join(alert_lines))
    png_bytes = render_calendar_image(f"Forex Factory — {label}", rows[:40])
    photo = BufferedInputFile(png_bytes, filename=f"{mode}_calendar.png")
    await callback.message.answer_photo(photo=photo, caption=f"📊 {label}")


async def health_check(request: web.Request):
    return web.json_response({"ok": True, "status": "running"})


async def start_web() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/health", health_check)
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
