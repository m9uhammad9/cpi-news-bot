import asyncio
import html
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import aiohttp
import aiosqlite
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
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

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "9159356064:AAEVXETmMRvV0BkWjq9rUJoqjDgma1RODuY").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "my_tv_secret_2026").strip()
PORT = int(os.getenv("PORT", "8080"))
DB_NAME = os.getenv("DB_PATH", "cpi_xauusd.db")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

UZ_TZ = ZoneInfo("Asia/Tashkent")
NY_TZ = ZoneInfo("America/New_York")

NEWS_TYPES = [
    ("CPI", "📊 CPI (Infilyatsiya)"),
    ("CORE_CPI", "📈 Core CPI"),
    ("NFP", "👥 NFP (Mehnat bozori)"),
    ("FOMC", "🏦 FOMC / Stavka"),
    ("PPI", "🏭 PPI"),
    ("GDP", "🌍 GDP (YaIM)"),
]

NEWS_CODE_TO_LABEL = {code: label for code, label in NEWS_TYPES}
NEWS_LABEL_TO_CODE = {label: code for code, label in NEWS_TYPES}

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def to_safe_html(text: str) -> str:
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    cleaned = cleaned.replace("*", "").replace("#", "").replace("`", "")
    return html.escape(cleaned)


async def send_safe_html(target_message: Message, text: str, reply_markup=None):
    chunk_size = 3800
    for i in range(0, len(text), chunk_size):
        part = text[i : i + chunk_size]
        try:
            await target_message.answer(
                part,
                parse_mode="HTML",
                reply_markup=reply_markup if i == 0 else None,
            )
        except Exception:
            plain = re.sub(r"<[^>]+>", "", part)
            await target_message.answer(
                plain,
                reply_markup=reply_markup if i == 0 else None,
            )


async def send_to_chat(chat_id: int, text: str, reply_markup=None):
    chunk_size = 3800
    for i in range(0, len(text), chunk_size):
        part = text[i : i + chunk_size]
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=part,
                parse_mode="HTML",
                reply_markup=reply_markup if i == 0 else None,
            )
        except Exception:
            try:
                plain = re.sub(r"<[^>]+>", "", part)
                await bot.send_message(
                    chat_id=chat_id,
                    text=plain,
                    reply_markup=reply_markup if i == 0 else None,
                )
            except Exception:
                pass


# ================= DATABASE =================
async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                full_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                joined_at TEXT NOT NULL
            )
            """
        )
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
            CREATE TABLE IF NOT EXISTS scheduled_news (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_uid TEXT UNIQUE,
                news_code TEXT NOT NULL,
                title TEXT NOT NULL,
                event_dt_uz TEXT NOT NULL,
                forecast_val TEXT DEFAULT '',
                previous_val TEXT DEFAULT '',
                sent_5m INTEGER DEFAULT 0,
                sent_3m INTEGER DEFAULT 0
            )
            """
        )
        await db.commit()


async def register_user(user_id: int, full_name: str = "", username: str = ""):
    now_str = datetime.now(UZ_TZ).strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, full_name, username, joined_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                full_name = excluded.full_name,
                username = excluded.username
            """,
            (user_id, full_name, username or "", now_str),
        )
        await db.commit()


async def get_all_user_ids() -> list[int]:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT user_id FROM users")
        rows = await cursor.fetchall()
        return [int(r[0]) for r in rows]


async def add_event(
    news_code: str,
    event_date: str,
    year: int,
    price: float = 0.0,
    direction: str = "▲",
    move_pts: float = 0.0,
    otkat_pts: float = 0.0,
    extra_info: str = "",
    created_at: str = "",
):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT INTO cpi_events (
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
                move_pts,
                otkat_pts,
                extra_info,
                created_at,
            ),
        )
        await db.commit()


async def get_history(news_code: str, years_back: int | None, current_year: int):
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        if years_back is None:
            cursor = await db.execute(
                """
                SELECT * FROM cpi_events
                WHERE news_code = ?
                ORDER BY id DESC
                LIMIT 50
                """,
                (news_code.upper(),),
            )
        else:
            min_year = current_year - years_back + 1
            cursor = await db.execute(
                """
                SELECT * FROM cpi_events
                WHERE news_code = ? AND year >= ?
                ORDER BY id DESC
                LIMIT 50
                """,
                (news_code.upper(), min_year),
            )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def get_recent_all_history(limit: int = 20) -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM cpi_events ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def add_scheduled_news(
    news_code: str,
    title: str,
    event_dt_uz: str,
    forecast_val: str = "",
    previous_val: str = "",
):
    uid = f"{event_dt_uz}_{news_code.upper()}_{title[:20]}"
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT OR IGNORE INTO scheduled_news (
                event_uid, news_code, title, event_dt_uz, forecast_val, previous_val
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (uid, news_code.upper(), title, event_dt_uz, forecast_val, previous_val),
        )
        await db.commit()


async def get_scheduled_news_list(limit: int = 10) -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM scheduled_news ORDER BY event_dt_uz ASC LIMIT ?",
            (limit,),
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


# ================= JONLI NARX (XAU/USD) =================
async def fetch_live_xauusd_price() -> float | None:
    headers = {"User-Agent": "Mozilla/5.0"}
    sources = [
        ("https://query1.finance.yahoo.com/v8/finance/chart/GC=F?interval=1m&range=1d", "yahoo"),
        ("https://api.gold-api.com/price/XAU", "goldapi"),
    ]
    async with aiohttp.ClientSession(headers=headers) as session:
        for url, kind in sources:
            try:
                async with session.get(url, timeout=7) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json(content_type=None)
                    if kind == "yahoo":
                        meta = (
                            data.get("chart", {})
                            .get("result", [{}])[0]
                            .get("meta", {})
                        )
                        price = meta.get("regularMarketPrice")
                        if price and float(price) > 500:
                            return round(float(price), 2)
                    elif kind == "goldapi":
                        price = data.get("price")
                        if price and float(price) > 500:
                            return round(float(price), 2)
            except Exception:
                continue
    return None


async def get_reference_gold_price(rows: list[dict]) -> tuple[float, str]:
    live = await fetch_live_xauusd_price()
    if live and live > 500:
        return live, "Jonli bozor kotirovkasi"
    for r in rows:
        p = float(r.get("price") or 0.0)
        if p > 500:
            return round(p, 2), "Bazadagi oxirgi qayd etilgan narx"
    return 3000.00, "Boshlang‘ich zaxira narx"


# ================= AI / GEMINI TAHLIL =================
def _ai_client():
    if not GEMINI_API_KEY:
        return None
    return genai.Client(api_key=GEMINI_API_KEY)


async def _run_gemini(prompt: str) -> str:
    client = _ai_client()
    if not client:
        return "⚠️ Railway Variables bo‘limiga <code>GEMINI_API_KEY</code> qo‘shilmagan."
    try:
        resp = await asyncio.to_thread(
            client.models.generate_content,
            model=GEMINI_MODEL,
            contents=prompt,
        )
        raw = (resp.text or "").strip()
        if not raw:
            return "⚠️ AI bo‘sh javob qaytardi."
        return to_safe_html(raw)
    except Exception as e:
        return f"⚠️ AI xatosi: {html.escape(str(e))}"


async def build_pre_news_zone_message(
    news_code: str,
    title: str,
    minutes_left: int,
    forecast_val: str,
    previous_val: str,
) -> str:
    rows = await get_history(news_code, years_back=5, current_year=datetime.now(UZ_TZ).year)
    ref_price, price_src = await get_reference_gold_price(rows)

    up_cnt = sum(1 for r in rows if r.get("direction") == "▲")
    dn_cnt = len(rows) - up_cnt
    direction = "BUY 🟢" if up_cnt >= dn_cnt else "SELL 🔴"

    # Narx yurib bo'lgandan keyin emas, joriy tayanch narxga nisbatan oldindan kutish zonasini beramiz
    if direction.startswith("BUY"):
        entry_low = round(ref_price - 2.5, 2)
        entry_high = round(ref_price - 1.0, 2)
        sl_price = round(entry_low - 2.5, 2)
        tp1 = round(ref_price + 8.0, 2)
        tp2 = round(ref_price + 15.0, 2)
    else:
        entry_low = round(ref_price + 1.0, 2)
        entry_high = round(ref_price + 2.5, 2)
        sl_price = round(entry_high + 2.5, 2)
        tp1 = round(ref_price - 8.0, 2)
        tp2 = round(ref_price - 15.0, 2)

    avg_move = (sum(float(r.get("move_pts") or 0) for r in rows) / len(rows)) if rows else 15.0
    avg_otkat = (sum(float(r.get("otkat_pts") or 0) for r in rows) / len(rows)) if rows else 6.0

    return (
        f"⏳ <b>OLDINDAN KIRISH ZONASI ({minutes_left} DAQIQA QOLDI)</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• Yangilik: <b>{html.escape(title)}</b> (<code>{html.escape(news_code)}</code>)\n"
        f"• Tayanch narx: <code>{ref_price:.2f}</code> ({html.escape(price_src)})\n"
        f"• Ehtimoliy yo‘nalish: <b>{direction}</b> (Tarix: {up_cnt} ▲ / {dn_cnt} ▼)\n"
        f"• <b>Kirish zonasi:</b> <code>{entry_low:.2f} – {entry_high:.2f}</code>\n"
        f"• Stop-Loss (SL): <code>{sl_price:.2f}</code>\n"
        f"• Maqsad (TP1 / TP2): <code>{tp1:.2f}</code> / <code>{tp2:.2f}</code>\n"
        f"• O‘rtacha yurish / otkat: <b>{avg_move:.1f} pt</b> / <b>{avg_otkat:.1f} pt</b>\n"
        f"• Forecast: <b>{html.escape(forecast_val or '-')}</b> | Previous: <b>{html.escape(previous_val or '-')}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<i>⚠️ Yangilik vaqtida spred kengayadi. Kichik lot va qat'iy SL bilan ishlang.</i>"
    )


async def build_daily_gold_signal_message() -> str:
    rows = await get_recent_all_history(limit=15)
    ref_price, price_src = await get_reference_gold_price(rows)

    up_cnt = sum(1 for r in rows if r.get("direction") == "▲")
    dn_cnt = len(rows) - up_cnt
    direction = "BUY 🟢" if up_cnt >= dn_cnt else "SELL 🔴"

    if direction.startswith("BUY"):
        entry_low = round(ref_price - 2.0, 2)
        entry_high = round(ref_price - 0.8, 2)
        exit_low = round(ref_price + 15.0, 2)
        exit_high = round(ref_price + 20.0, 2)
        sl_low = round(entry_low - 2.5, 2)
        sl_high = round(entry_low - 1.5, 2)
    else:
        entry_low = round(ref_price + 0.8, 2)
        entry_high = round(ref_price + 2.0, 2)
        exit_low = round(ref_price - 20.0, 2)
        exit_high = round(ref_price - 15.0, 2)
        sl_low = round(entry_high + 1.5, 2)
        sl_high = round(entry_high + 2.5, 2)

    reason_text = (
        f"1) Joriy tayanch narx ({ref_price:.2f}, {price_src}) atrofida kutish zonasidan reaksiya kuzatilmoqda.\n"
        f"2) Tarixiy yozuvlarda {up_cnt} ta ▲ va {dn_cnt} ta ▼ harakat qayd etilgan.\n"
        f"3) Kichik Stop-Loss ({sl_low:.2f} – {sl_high:.2f}) bilan bosqichma-bosqich foyda olish tavsiya etiladi."
    )

    if GEMINI_API_KEY:
        prompt = (
            f"Siz XAU/USD (Oltin) tahlilchisiz. Javobni o‘zbek tilida, yulduzcha (**) va hashtag (#) ishlatmasdan, "
            f"3 ta qisqa raqamlangan punktda yozing. Joriy narx: {ref_price:.2f}, yo‘nalish: {direction}, "
            f"kirish zonasi: {entry_low:.2f} - {entry_high:.2f}, maqsad: {exit_low:.2f} - {exit_high:.2f}."
        )
        ai_txt = await _run_gemini(prompt)
        if not ai_txt.startswith("⚠️"):
            reason_text = ai_txt

    return (
        f"🥇 <b>XAU/USD (OLTIN) — KUNLIK SIGNAL (150–200 PIPS)</b> 🚩🚩🚩\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• Bozor tayanch narxi: <code>{ref_price:.2f}</code>\n"
        f"• Yo‘nalish: <b>{direction}</b>\n"
        f"• Kirish zonasi: <code>{entry_low:.2f} - {entry_high:.2f}</code>\n"
        f"• Chiqish zonasi (TP): <code>{exit_low:.2f} - {exit_high:.2f}</code>\n"
        f"• Kichik Stop-Loss (SL): <code>{sl_low:.2f} - {sl_high:.2f}</code>\n"
        f"• Kutilayotgan harakat: <b>150 - 200 pips</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\
