import asyncio
import html
import io
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import aiosqlite
import aiohttp
from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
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
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("xauusd-bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "dev_secret_change_me").strip()
if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN environment variable sifatida berilishi shart.")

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

TWELVEDATA_API_KEY = os.getenv("TWELVEDATA_API_KEY", "").strip()
PRICE_SYMBOL = os.getenv("PRICE_SYMBOL", "XAU/USD").strip()
FF_WEEK_JSON_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

# Faqat USD, EUR, GBP, JPY valyutalari va o'rta/yuqori ta'sirli yangiliklar
FOREX_CURRENCIES = {"USD", "EUR", "GBP", "JPY"}
ALLOWED_IMPACTS = {"medium", "high"}

WEEKLY_NEWS_LABEL = "📊 Haftalik News"
GOLD_LABEL = "🥇 Gold Signal"
REPORT_LABEL = "📅 Kunlik hisobot"
NEWS_LABEL = "📰 News natijalar"

NEWS_TYPES = [
    ("CPI", "📊 CPI (Infilyatsiya)"),
    ("NFP", "👥 NFP (Mehnat bozori)"),
    ("FOMC", "🏦 FOMC / Stavka"),
    ("PPI", "🏭 PPI"),
    ("CORE_CPI", "📈 Core CPI"),
    ("GDP", "🌍 GDP (YaIM)"),
]
VALID_CODES = {code for code, _ in NEWS_TYPES}

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def local_now() -> datetime:
    return utc_now().astimezone(LOCAL_TZ)


def to_safe_html(text: str) -> str:
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    cleaned = cleaned.replace("*", "").replace("#", "").replace("`", "")
    return html.escape(cleaned)


async def send_safe_html(target: Message, text: str, reply_markup=None):
    for i in range(0, len(text), 3800):
        part = text[i : i + 3800]
        try:
            await target.answer(part, parse_mode="HTML", reply_markup=reply_markup if i == 0 else None)
        except Exception:
            await target.answer(re.sub(r"<[^>]+>", "", part), reply_markup=reply_markup if i == 0 else None)


async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                subscribed INTEGER NOT NULL DEFAULT 1,
                blocked INTEGER NOT NULL DEFAULT 0,
                last_seen TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        await db.execute(
            """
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
                tp3 REAL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                result_pips REAL,
                note TEXT DEFAULT '',
                paper INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                closed_at TEXT
            )
            """
        )
        await db.commit()


async def upsert_user(user_id: int, subscribed: int = 1):
    now = utc_now().strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, subscribed, blocked, last_seen, created_at)
            VALUES (?, ?, 0, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                subscribed = excluded.subscribed,
                blocked = 0,
                last_seen = excluded.last_seen
            """,
            (user_id, subscribed, now, now),
        )
        await db.commit()


class ActivityMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user and not getattr(user, "is_bot", False):
            try:
                await upsert_user(user.id, 1)
            except Exception:
                pass
        return await handler(event, data)


dp.message.outer_middleware(ActivityMiddleware())
dp.callback_query.outer_middleware(ActivityMiddleware())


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
                    if utc_now() - last_dt < timedelta(hours=2):
                        cnt = (await (await db.execute("SELECT COUNT(*) FROM calendar_events")).fetchone())[0]
                        if cnt > 0:
                            return int(cnt)
                except Exception:
                    pass
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get(FF_WEEK_JSON_URL) as resp:
                if resp.status != 200:
                    return 0
                data = await resp.json(content_type=None)
    except Exception:
        log.exception("Forex Factory yuklashda xato")
        return 0
    if not isinstance(data, list):
        return 0

    inserted = 0
    async with aiosqlite.connect(DB_NAME) as db:
        # Boshqa valyutalar qolib ketmasligi uchun eski keshni tozalaymiz
        await db.execute("DELETE FROM calendar_events")
        for item in data:
            currency = str(item.get("country", "")).upper().strip()
            impact = str(item.get("impact", "")).lower().strip()
            title = str(item.get("title", "")).strip()
            if currency not in FOREX_CURRENCIES or impact not in ALLOWED_IMPACTS or not title:
                continue
            ev_date, ev_time = _parse_ff_datetime(str(item.get("date", "")))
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


async def get_forex_calendar_rows(period: str, only_usd: bool = False) -> list[dict]:
    await sync_ff_calendar(force=False)
    today = local_now().date()
    week_start = (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d")
    week_end = (today + timedelta(days=6 - today.weekday())).strftime("%Y-%m-%d")
    today_str = today.strftime("%Y-%m-%d")

    placeholders = ",".join("?" for _ in FOREX_CURRENCIES)
    sql = f"SELECT * FROM calendar_events WHERE currency IN ({placeholders}) AND lower(impact) IN ('medium','high') AND "
    params: list[object] = list(FOREX_CURRENCIES)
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
        rows = [dict(r) for r in await (await db.execute(sql, params)).fetchall()]
    if not rows:
        await sync_ff_calendar(force=True)
        async with aiosqlite.connect(DB_NAME) as db:
            db.row_factory = aiosqlite.Row
            rows = [dict(r) for r in await (await db.execute(sql, params)).fetchall()]
    return rows


def render_calendar_image(title: str, rows: list[dict]) -> bytes:
    font = ImageFont.load_default()
    row_h, header_h, width = 28, 68, 1120
    img = Image.new("RGB", (width, header_h + max(1, len(rows)) * row_h + 24), (244, 246, 249))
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
        draw.rectangle([0, y0, width, y1], fill=(255, 255, 255) if idx % 2 == 0 else (238, 242, 246))
        draw.line([0, y1, width, y1], fill=(210, 215, 220), width=1)
        imp = str(r.get("impact", "")).lower()
        color = (211, 47, 47) if "high" in imp else (239, 108, 0)
        draw.rectangle([268, y0 + 7, 326, y1 - 7], fill=color)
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
        [KeyboardButton(text=WEEKLY_NEWS_LABEL), KeyboardButton(text=GOLD_LABEL)],
        [KeyboardButton(text=REPORT_LABEL), KeyboardButton(text=NEWS_LABEL)],
    ],
    resize_keyboard=True,
    input_field_placeholder="Bo‘limni tanlang yoki savol yozing",
)

period_kb = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(text="📆 Kunlik News", callback_data="fx:daily"),
            InlineKeyboardButton(text="🗓 Haftalik News", callback_data="fx:weekly"),
        ],
        [
            InlineKeyboardButton(text="🥇 USD/XAUUSD (Bugun)", callback_data="fx:daily_usd"),
            InlineKeyboardButton(text="🔄 Yangilash", callback_data="fx:refresh"),
        ],
    ]
)


def is_admin(msg: Message) -> bool:
    return bool(msg.from_user and msg.from_user.id in ADMIN_IDS)


@dp.message(CommandStart())
async def cmd_start(message: Message):
    await send_safe_html(
        message,
        "Assalomu alaykum! <b>Forex & XAU/USD Bot</b>iga xush kelibsiz.\n\n"
        "• <b>📊 Haftalik News</b> — Kunlik yoki Haftalik (USD, EUR, GBP, JPY; O‘rta va Yuqori impact).\n"
        "• <b>🥇 Gold Signal</b> — oxirgi XAU/USD signali.\n"
        "• <b>📅 Kunlik hisobot</b> — kunlik holat.\n"
        "• <b>📰 News natijalar</b> — asosiy makro ko‘rsatkichlar.",
        reply_markup=main_menu,
    )


@dp.message(F.text == WEEKLY_NEWS_LABEL)
async def open_period_choice(message: Message):
    await send_safe_html(
        message,
        "<b>Kunlik</b> yoki <b>Haftalik</b> yangiliklarni tanlang (faqat <b>USD, EUR, GBP, JPY</b> — 🟠 O‘rta va 🔴 Yuqori ta’sirli):",
        reply_markup=period_kb,
    )


@dp.callback_query(F.data.startswith("fx:"))
async def handle_period_choice(callback: CallbackQuery):
    mode = callback.data.split(":", 1)[1]
    await callback.answer()
    if not callback.message:
        return
    if mode == "refresh":
        cnt = await sync_ff_calendar(force=True)
        await send_safe_html(callback.message, f"✅ Forex kalendari yangilandi (USD, EUR, GBP, JPY): <b>{cnt} ta</b> yozuv.", reply_markup=period_kb)
        return

    only_usd = mode == "daily_usd"
    period = "daily" if mode in ("daily", "daily_usd") else "weekly"
    rows = await get_forex_calendar_rows(period=period, only_usd=only_usd)
    if not rows:
        await send_safe_html(callback.message, "⚠️ Tanlangan davr uchun (USD, EUR, GBP, JPY — O‘rta/Yuqori) yangilik topilmadi.", reply_markup=period_kb)
        return

    title = "Bugungi USD/XAUUSD" if mode == "daily_usd" else ("Kunlik News" if period == "daily" else "Haftalik News")
    high_cnt = sum(1 for r in rows if "high" in str(r.get("impact", "")).lower())
    lines = [
        f"🚨 <b>{title} (USD, EUR, GBP, JPY)</b> — <b>{len(rows)} ta</b> (🔴 High: {high_cnt}, 🟠 Medium: {len(rows) - high_cnt})",
        "⚠️ <i>Muhim relizlarda Stop Loss ishlating.</i>",
    ]
    for r in rows[:10]:
        badge = "🔴" if "high" in str(r["impact"]).lower() else "🟠"
        lines.append(f"{badge} <code>{r['event_date'][5:]} {r['event_time']}</code> <b>{r['currency']}</b> — {html.escape(r['title'])}")
    await send_safe_html(callback.message, "\n".join(lines))
    photo = BufferedInputFile(render_calendar_image(f"Forex Factory — {title}", rows[:40]), filename=f"{mode}.png")
    await callback.message.answer_photo(photo=photo, caption=f"📊 {title}")


@dp.message(F.text == GOLD_LABEL)
async def gold_signal_handler(message: Message):
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM gold_signals WHERE status != 'CANCEL' ORDER BY id DESC LIMIT 1")
        row = await cur.fetchone()
    if not row:
        await send_safe_html(
            message,
            "ℹ️ Hozircha <b>Gold Signal</b> berilmagan.\n"
            "• Admin qo‘lda yuborishi mumkin: <code>/signal BUY 2650 2640 2660 2670</code>\n"
            "• Avto-signal uchun <code>TWELVEDATA_API_KEY</code> yoki TradingView webhook ulangan bo‘lishi kerak.",
            reply_markup=main_menu,
        )
        return
    r = dict(row)
    await send_safe_html(
        message,
        f"🥇 <b>XAU/USD Signal #{r['id']}</b>\n"
        f"• Yo‘nalish: <b>{r['side']}</b> @ <code>{r['entry']:.2f}</code>\n"
        f"• SL: <code>{r['sl']:.2f}</code> | TP1: <code>{r['tp1']:.2f}</code> | TP2: <code>{r['tp2']:.2f}</code>\n"
        f"• Holat: <b>{r['status']}</b>",
        reply_markup=main_menu,
    )


@dp.message(Command("signal"))
async def cmd_signal(message: Message):
    if not is_admin(message):
        await send_safe_html(message, "Bu buyruq faqat admin uchun.")
        return
    parts = (message.text or "").split(maxsplit=6)
    if len(parts) < 6:
        await send_safe_html(message, "Foydalanish: <code>/signal BUY 2650 2640 2660 2670</code>")
        return
    side = parts[1].upper()
    entry, sl, tp1, tp2 = (float(x.replace(",", ".")) for x in parts[2:6])
    note = parts[6][:200] if len(parts) > 6 else ""
    now = utc_now().strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "INSERT INTO gold_signals (side, entry, sl, tp1, tp2, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (side, entry, sl, tp1, tp2, note, now),
        )
        await db.commit()
        sid = cur.lastrowid
    await send_safe_html(message, f"✅ Signal #{sid} saqlandi ({side} @ {entry:.2f}).")


@dp.message(F.text == REPORT_LABEL)
async def report_handler(message: Message):
    today = local_now().strftime("%Y-%m-%d")
    await send_safe_html(message, f"📅 <b>Kunlik hisobot — {today}</b>\nBugungi Forex va Gold signallar nazoratda.")


@dp.message(F.text == NEWS_LABEL)
async def news_list_handler(message: Message):
    txt = "\n".join(f"• {label}" for _, label in NEWS_TYPES)
    await send_safe_html(message, f"📰 <b>News natijalar</b>\n{txt}")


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
