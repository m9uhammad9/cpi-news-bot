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
    BotCommand,
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    BufferedInputFile,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from bs4 import BeautifulSoup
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
    ("NFP", "👥 NFP (Mehnat bozori)"),
    ("FOMC", "🏦 FOMC / Stavka"),
    ("PPI", "🏭 PPI"),
    ("CORE_CPI", "📈 Core CPI"),
    ("GDP", "🌍 GDP (YaIM)"),
]

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
scheduler = AsyncIOScheduler(timezone=UZ_TZ)


def get_impact_flags(impact: str, news_code: str = "") -> str:
    """
    Kuchli (High): 3 ta kichik qizil bayroqcha -> 🚩🚩🚩
    O'rtacha (Medium): 2 ta kichik yashil -> 🟢🟢
    1-darajali / Past (Low): 1 ta oq bayroqcha -> 🏳️
    """
    imp = (impact or "").strip().lower()
    code = (news_code or "").strip().upper()
    if imp == "high" or code in ("CPI", "NFP", "FOMC", "CORE_CPI", "GDP"):
        return "🚩🚩🚩"
    if imp == "medium" or code in ("PPI",):
        return "🟢🟢"
    return "🏳️"


async def setup_bot_commands():
    commands = [
        BotCommand(command="start", description="🏠 Asosiy menyu va rozilik"),
        BotCommand(command="signal", description="🎯 Kunlik Gold signali (150-200 pips)"),
        BotCommand(command="stat", description="📊 XAU/USD yangiliklar statistikasi"),
        BotCommand(command="news", description="📅 Haftalik iqtisodiy yangiliklar"),
        BotCommand(command="sync", description="🔄 ForexFactory kalendarini yangilash"),
        BotCommand(command="addtest", description="🧪 Test natija qo‘shish"),
    ]
    await bot.set_my_commands(commands)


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
                opted_in INTEGER DEFAULT 1,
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
                start_price REAL DEFAULT 0.0,
                end_price REAL DEFAULT 0.0,
                otkat_from REAL DEFAULT 0.0,
                otkat_to REAL DEFAULT 0.0,
                direction TEXT DEFAULT '▲',
                move_pts REAL DEFAULT 0.0,
                move_pips REAL DEFAULT 0.0,
                otkat_pts REAL DEFAULT 0.0,
                otkat_pips REAL DEFAULT 0.0,
                actual_val TEXT DEFAULT '',
                forecast_val TEXT DEFAULT '',
                previous_val TEXT DEFAULT '',
                fact_reason TEXT DEFAULT '',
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
                currency TEXT DEFAULT 'USD',
                impact TEXT DEFAULT 'High',
                event_dt_uz TEXT NOT NULL,
                forecast_val TEXT DEFAULT '',
                previous_val TEXT DEFAULT '',
                actual_val TEXT DEFAULT '',
                warned_1h INTEGER DEFAULT 0,
                signaled_5m INTEGER DEFAULT 0,
                signaled_3m INTEGER DEFAULT 0,
                result_sent INTEGER DEFAULT 0
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_gold_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                direction TEXT NOT NULL,
                ref_price REAL DEFAULT 0.0,
                entry_zone TEXT NOT NULL,
                exit_zone TEXT NOT NULL,
                stop_zone TEXT NOT NULL,
                expected_pips TEXT NOT NULL,
                reason_text TEXT NOT NULL
            )
            """
        )
        cursor = await db.execute("PRAGMA table_info(cpi_events)")
        cols = {row[1] for row in await cursor.fetchall()}
        migrations = {
            "start_price": "REAL DEFAULT 0.0",
            "end_price": "REAL DEFAULT 0.0",
            "otkat_from": "REAL DEFAULT 0.0",
            "otkat_to": "REAL DEFAULT 0.0",
            "move_pips": "REAL DEFAULT 0.0",
            "otkat_pips": "REAL DEFAULT 0.0",
            "actual_val": "TEXT DEFAULT ''",
            "forecast_val": "TEXT DEFAULT ''",
            "previous_val": "TEXT DEFAULT ''",
            "fact_reason": "TEXT DEFAULT ''",
        }
        for col, col_def in migrations.items():
            if col not in cols:
                await db.execute(f"ALTER TABLE cpi_events ADD COLUMN {col} {col_def}")
        await db.commit()


async def register_user(user_id: int, full_name: str = "", username: str = ""):
    now_str = datetime.now(UZ_TZ).strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, full_name, username, opted_in, joined_at)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                full_name = excluded.full_name,
                username = excluded.username
            """,
            (user_id, full_name, username or "", now_str),
        )
        await db.commit()


async def set_user_optin(user_id: int, opted_in: int):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE users SET opted_in = ? WHERE user_id = ?", (opted_in, user_id))
        await db.commit()


async def get_user_optin(user_id: int) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT opted_in FROM users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        return int(row[0]) if row else 0


async def get_all_users(only_opted_in: bool = False) -> list[int]:
    async with aiosqlite.connect(DB_NAME) as db:
        if only_opted_in:
            cursor = await db.execute("SELECT user_id FROM users WHERE opted_in = 1")
        else:
            cursor = await db.execute("SELECT user_id FROM users")
        rows = await cursor.fetchall()
        return [int(r[0]) for r in rows]


async def broadcast_message(text: str, only_opted_in: bool = False, reply_markup=None):
    user_ids = await get_all_users(only_opted_in=only_opted_in)
    for uid in user_ids:
        await send_to_chat(uid, text, reply_markup=reply_markup)
        await asyncio.sleep(0.05)


async def add_event(
    news_code: str,
    event_date: str,
    year: int,
    price: float = 0.0,
    start_price: float = 0.0,
    end_price: float = 0.0,
    otkat_from: float = 0.0,
    otkat_to: float = 0.0,
    direction: str = "▲",
    move_pts: float = 0.0,
    move_pips: float = 0.0,
    otkat_pts: float = 0.0,
    otkat_pips: float = 0.0,
    actual_val: str = "",
    forecast_val: str = "",
    previous_val: str = "",
    fact_reason: str = "",
    extra_info: str = "",
    created_at: str = "",
):
    if start_price == 0.0 and price > 0:
        start_price = price
    if end_price == 0.0 and start_price > 0 and move_pts > 0:
        end_price = round(start_price + move_pts if direction == "▲" else start_price - move_pts, 2)
    if move_pts == 0.0 and start_price > 0 and end_price > 0:
        move_pts = round(abs(end_price - start_price), 2)
    if move_pips == 0.0 and move_pts > 0:
        move_pips = round(move_pts * 10, 1)

    if otkat_from == 0.0 and end_price > 0 and otkat_pts > 0:
        otkat_from = end_price
    if otkat_to == 0.0 and otkat_from > 0 and otkat_pts > 0:
        otkat_to = round(otkat_from - otkat_pts if direction == "▲" else otkat_from + otkat_pts, 2)
    if otkat_pts == 0.0 and otkat_from > 0 and otkat_to > 0:
        otkat_pts = round(abs(otkat_from - otkat_to), 2)
    if otkat_pips == 0.0 and otkat_pts > 0:
        otkat_pips = round(otkat_pts * 10, 1)

    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT INTO cpi_events (
                news_code, event_date, year, price, start_price, end_price,
                otkat_from, otkat_to, direction, move_pts, move_pips,
                otkat_pts, otkat_pips, actual_val, forecast_val, previous_val,
                fact_reason, extra_info, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                news_code.upper(),
                event_date,
                year,
                start_price,
                start_price,
                end_price,
                otkat_from,
                otkat_to,
                direction,
                move_pts,
                move_pips,
                otkat_pts,
                otkat_pips,
                actual_val,
                forecast_val,
                previous_val,
                fact_reason,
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
                "SELECT * FROM cpi_events WHERE news_code = ? ORDER BY id DESC LIMIT 30",
                (news_code.upper(),),
            )
        else:
            min_year = current_year - years_back + 1
            cursor = await db.execute(
                "SELECT * FROM cpi_events WHERE news_code = ? AND year >= ? ORDER BY id DESC LIMIT 30",
                (news_code.upper(), min_year),
            )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def get_recent_all_history(limit: int = 20):
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM cpi_events ORDER BY id DESC LIMIT ?", (limit,))
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def save_daily_signal(
    created_at: str,
    direction: str,
    ref_price: float,
    entry_zone: str,
    exit_zone: str,
    stop_zone: str,
    expected_pips: str,
    reason_text: str,
):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT INTO daily_gold_signals (
                created_at, direction, ref_price, entry_zone,
                exit_zone, stop_zone, expected_pips, reason_text
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                created_at,
                direction,
                ref_price,
                entry_zone,
                exit_zone,
                stop_zone,
                expected_pips,
                reason_text,
            ),
        )
        await db.commit()


async def get_recent_signals(limit: int = 5) -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM daily_gold_signals ORDER BY id DESC LIMIT ?", (limit,))
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


# ================= AI / GEMINI TAHLIL =================
def _ai_client():
    if not GEMINI_API_KEY:
        return None
    return genai.Client(api_key=GEMINI_API_KEY)


async def _run_gemini(prompt: str) -> str:
    client = _ai_client()
    if not client:
        return "⚠️ Railway Variables bo‘limiga to‘liq <code>GEMINI_API_KEY</code> qo‘shilmagan."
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


async def generate_fact_reason(
    news_code: str,
    direction: str,
    start_price: float,
    end_price: float,
    move_pips: float,
    otkat_from: float,
    otkat_to: float,
    otkat_pips: float,
    actual_val: str = "",
    forecast_val: str = "",
    previous_val: str = "",
) -> str:
    dir_txt = "TEPAGA (BUY)" if direction == "▲" else "PASTGA (SELL)"
    prompt = (
        f"Siz XAU/USD (Oltin) va makroekonomika bo‘yicha professional tahlilchisiz. "
        f"Javobni o‘zbek tilida, juda qisqa (3-4 ta aniq fakt punktda), yulduzcha (**) va hashtag (#) ishlatmasdan yozing.\n"
        f"Yangilik: {news_code}\n"
        f"Yo‘nalish: {dir_txt}\n"
        f"Narx harakati: {start_price:.2f} dan {end_price:.2f} gacha ({move_pips:.1f} pips)\n"
        f"Otkat: {otkat_from:.2f} dan {otkat_to:.2f} gacha ({otkat_pips:.1f} pips)\n"
        f"Haqiqiy (Actual): {actual_val or 'kiritilmagan'} | Kutilgan (Forecast): {forecast_val or 'kiritilmagan'} | Avvalgi (Previous): {previous_val or 'kiritilmagan'}\n\n"
        f"Vazifa: Yangilik chiqqandan keyin narx nima sababdan aynan shunday harakat qilganini makroekonomik faktlar (USD indeksi, AQSH obligatsiya daromadlari, inflyatsiya/stavka kutilmalari) bilan qisqa va asosli tushuntirib bering."
    )
    return await _run_gemini(prompt)


async def generate_pre_news_signal(
    news_code: str,
    title: str,
    minutes_left: int,
    forecast_val: str,
    previous_val: str,
    rows: list[dict],
) -> str:
    up_cnt = sum(1 for r in rows if r["direction"] == "▲")
    dn_cnt = len(rows) - up_cnt
    avg_pips = (sum(r.get("move_pips") or (r["move_pts"] * 10) for r in rows) / len(rows)) if rows else 120.0
    history_txt = "\n".join(
        [
            f"- {r['event_date']}: {r.get('start_price', r['price']):.2f} -> {r.get('end_price', r['price']):.2f} ({r.get('move_pips', r['move_pts']*10):.0f} pips) {r['direction']}"
            for r in rows[:10]
        ]
    ) or "Bazadagi tarix kam."

    prompt = (
        f"Siz XAU/USD (Oltin) algoritmik va makro tahlilchisiz. Javobni o‘zbek tilida yozing, yulduzcha (**) va hashtag (#) ishlatmang.\n"
        f"Yangilik: {title} ({news_code}) — boshlanishiga {minutes_left} DAQIQA qoldi!\n"
        f"Kutilayotgan (Forecast): {forecast_val or 'Noma’lum'} | Avvalgi (Previous): {previous_val or 'Noma’lum'}\n"
        f"Tarixiy statistika: {up_cnt} marta BUY (▲), {dn_cnt} marta SELL (▼), o‘rtacha harakat {avg_pips:.0f} pips.\n"
        f"Oxirgi holatlar:\n{history_txt}\n\n"
        f"Vazifa:\n"
        f"1. Ehtimoliy nazariyasi eng yuqori bo‘lgan BITTA asosiy yo‘nalishni aniq tanlang: 'ASOSIY EHTIMOL: BUY 🟢' yoki 'ASOSIY EHTIMOL: SELL 🔴' va foizini (%) yozing.\n"
        f"2. Nima sababdan aynan shu yo‘nalish ehtimoli yuqori ekanini (kutilma vs avvalgi ko‘rsatkich, tarixiy impuls va USD bosimi) 3 ta qisqa fakt bilan tushuntiring.\n"
        f"3. Taxminiy kutilayotgan pips diapazoni va Stop-Loss eslatmasini yozing."
    )
    return await _run_gemini(prompt)


async def forecast_event(news_code: str, rows: list[dict]) -> str:
    summary = "\n".join(
        [
            f"- {r['event_date']} | {r.get('start_price', r['price']):.2f} -> {r.get('end_price', r['price']):.2f} ({r.get('move_pips', r['move_pts']*10):.0f} pips) {r['direction']} | Otkat: {r.get('otkat_from', 0):.2f} -> {r.get('otkat_to', 0):.2f} ({r.get('otkat_pips', r['otkat_pts']*10):.0f} pips)"
            for r in rows[:15]
        ]
    ) or "Bazadagi tarix hali kam."

    prompt = (
        f"Siz XAU/USD (Oltin) makro tahlilchi yordamchisiz. Javobni o‘zbek tilida, qisqa va tushunarli yozing. "
        f"Yulduzcha (**) va hashtag (#) ishlatmang.\n"
        f"Yangilik: {news_code}\n"
        f"Tarixiy ma'lumotlar:\n{summary}\n\n"
        f"Kelayotgan {news_code} uchun XAU/USD bo‘yicha ehtimoliy stsenariylar, BUY/SELL ehtimoli va taxminiy pips natijalarini yozing. "
        f"Oxirida: 'Bu moliyaviy maslahat emas, faqat tahliliy ehtimol.'"
    )
    return await _run_gemini(prompt)


async def ask_question(question: str, rows: list[dict], upcoming: list[dict]) -> str:
    summary = "\n".join(
        [
            f"- [{r['news_code']}] {r['event_date']} | {r.get('start_price', r['price']):.2f} -> {r.get('end_price', r['price']):.2f} ({r.get('move_pips', r['move_pts']*10):.0f} pips) {r['direction']} | Otkat: {r.get('otkat_pips', r['otkat_pts']*10):.0f} pips"
            for r in rows[:15]
        ]
    ) or "Hozircha bazada tarixiy yozuvlar yo‘q."

    up_txt = "\n".join(
        [
            f"- {u['event_dt_uz']} | {u['title']} ({u['news_code']}) | Forecast: {u['forecast_val']} | Prev: {u['previous_val']}"
            for u in upcoming[:10]
        ]
    ) or "Jadvalda hozircha yangiliklar yo‘q."

    prompt = (
        f"Siz XAU/USD (Oltin) va makro yangiliklar (CPI, NFP, FOMC, PPI, CORE_CPI, GDP) bo‘yicha mijozlarga uzluksiz yordam beruvchi professional yordamchisiz. "
        f"Javobni o‘zbek tilida, yulduzcha (**) va hashtag (#) ishlatmasdan, samimiy, aniq va tushunarli yozing.\n"
        f"Yaqinlashayotgan yangiliklar (Toshkent vaqti bilan):\n{up_txt}\n\n"
        f"Oxirgi tarixiy yozuvlar:\n{summary}\n\n"
        f"Mijoz savoli: {question}\n"
        f"Savolga to‘liq, aniq va foydali javob bering. Oxirida qisqa risk eslatmasi qo‘shing."
    )
    return await _run_gemini(prompt)




async def fetch_live_xauusd_price() -> float | None:
    """
    XAU/USD jonli spot narxini olishga harakat qiladi.
    Topilsa float qaytaradi, topilmasa None qaytaradi.
    """
    headers = {"User-Agent": "Mozilla/5.0"}
    urls = [
        ("https://query1.finance.yahoo.com/v8/finance/chart/GC=F?interval=5m&range=1d", "yahoo"),
        ("https://api.gold-api.com/price/XAU", "goldapi"),
    ]
    async with aiohttp.ClientSession(headers=headers) as session:
        for url, kind in urls:
            try:
                async with session.get(url, timeout=8) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json(content_type=None)
                    if kind == "yahoo":
                        meta = (
                            data.get("chart", {})
                            .get("result", [{}])[0]
                            .get("meta", {})
                        )
                        p = meta.get("regularMarketPrice")
                        if p and float(p) > 500:
                            return round(float(p), 2)
                    elif kind == "goldapi":
                        p = data.get("price")
                        if p and float(p) > 500:
                            return round(float(p), 2)
            except Exception:
                continue
    return None


async def get_current_gold_reference_price(rows: list[dict]) -> float:
    live = await fetch_live_xauusd_price()
    if live and live > 500:
        return live
    if rows:
        for r in rows:
            p = float(r.get("end_price") or r.get("start_price") or r.get("price") or 0.0)
            if p > 500:
                return round(p, 2)
    return 3000.00

def _build_fallback_signal(base: float, upcoming: list[dict]) -> dict:
    e1 = round(base + 1.0, 2)
    e2 = round(base + 2.0, 2)
    x1 = round(base - 20.0, 2)
    x2 = round(base - 15.0, 2)
    s1 = round(base + 3.0, 2)
    s2 = round(base + 4.0, 2)
    up_txt = upcoming[0]["title"] if upcoming else "USD sessiya va makro likvidlik"

    return {
        "direction": "SELL 🔴",
        "ref_price": base,
        "entry_zone": f"{e1:.2f} - {e2:.2f}",
        "exit_zone": f"{x1:.2f} - {x2:.2f}",
        "stop_zone": f"{s1:.2f} - {s2:.2f}",
        "expected_pips": "150 - 200 pips",
        "reason_text": (
            f"1. Joriy bozor narxi ({base:.2f}) atrofidagi likvidlik zonasidan ({e1:.2f} – {e2:.2f}) qisqa muddatli otkat va sotuvchilar bosimi kutilmoqda.\n"
            f"2. Kichik Stop-Loss ({s1:.2f} – {s2:.2f}) bilan risk cheklangan holda 150–200 pips lik impuls maqsad qilingan.\n"
            f"3. Bozor va iqtisodiy fon: {up_txt} hamda USD sessiya volatilligi hisobga olindi."
        ),
    }


async def generate_daily_gold_signal(rows: list[dict], upcoming: list[dict]) -> dict:
    live_base = await get_current_gold_reference_price(rows)
    fallback = _build_fallback_signal(live_base, upcoming)
    if not GEMINI_API_KEY:
        return fallback

    hist_txt = "\n".join(
        [
            f"- {r['event_date']} [{r['news_code']}]: {r.get('start_price', r['price']):.2f} -> {r.get('end_price', r['price']):.2f} ({r.get('move_pips', r['move_pts']*10):.0f} pips) {r['direction']}, otkat {r.get('otkat_pips', r['otkat_pts']*10):.0f} pips"
            for r in rows[:10]
        ]
    ) or "Tarixiy yozuvlar kam."

    up_txt = "\n".join(
        [
            f"- {u['event_dt_uz']} | {u['title']} ({u['news_code']}) | Forecast: {u['forecast_val']} | Prev: {u['previous_val']}"
            for u in upcoming[:8]
        ]
    ) or "Yaqin yangiliklar yo‘q."

    prompt = (
        f"Siz XAU/USD (Oltin) bozorini kunlik kuzatuvchi va makro tahlilchisiz. "
        f"HOZIRGI HAQIQIY BOZOR NARXI: {live_base:.2f} USD. "
        f"Barcha zonalar (KIRISH_ZONA, CHIQISH_ZONA, STOP_ZONA) AYNAN {live_base:.2f} atrofida bo‘lishi SHART (2000 yoki 2650 kabi eski narxlarni yozmang!).\n"
        f"Yaqin yangiliklar:\n{up_txt}\n\n"
        f"Tarixiy harakatlar:\n{hist_txt}\n\n"
        f"Javobni FAQAT quyidagi 6 qator ko‘rinishida (ortiqcha matnsiz, yulduzchasiz) yozing:\n"
        f"YO'NALISH: BUY 🟢 yoki SELL 🔴\n"
        f"TAYANCH_NARX: {live_base:.2f}\n"
        f"KIRISH_ZONA: {round(live_base + 1.0, 2):.2f} - {round(live_base + 2.0, 2):.2f}\n"
        f"CHIQISH_ZONA: {round(live_base - 20.0, 2):.2f} - {round(live_base - 15.0, 2):.2f}\n"
        f"STOP_ZONA: {round(live_base + 3.0, 2):.2f} - {round(live_base + 4.0, 2):.2f}\n"
        f"SABAB: 1) ... 2) ... 3) ..."
    )

    client = _ai_client()
    if not client:
        return fallback

    try:
        resp = await asyncio.to_thread(
            client.models.generate_content,
            model=GEMINI_MODEL,
            contents=prompt,
        )
        raw = (resp.text or "").strip()
        if not raw:
            return fallback

        parsed = dict(fallback)
        for line in raw.splitlines():
            up = line.strip()
            if up.upper().startswith("YO'NALISH:") or up.upper().startswith("YONALISH:"):
                val = up.split(":", 1)[1].strip()
                if "BUY" in val.upper():
                    parsed["direction"] = "BUY 🟢"
                elif "SELL" in val.upper():
                    parsed["direction"] = "SELL 🔴"
            elif up.upper().startswith("TAYANCH_NARX:"):
                num_m = re.search(r"([0-9]+(?:\.[0-9]+)?)", up.split(":", 1)[1])
                if num_m:
                    parsed["ref_price"] = float(num_m.group(1))
            elif up.upper().startswith("KIRISH_ZONA:"):
                parsed["entry_zone"] = up.split(":", 1)[1].strip()
            elif up.upper().startswith("CHIQISH_ZONA:"):
                parsed["exit_zone"] = up.split(":", 1)[1].strip()
            elif up.upper().startswith("STOP_ZONA:"):
                parsed["stop_zone"] = up.split(":", 1)[1].strip()
            elif up.upper().startswith("SABAB:"):
                parsed["reason_text"] = to_safe_html(up.split(":", 1)[1].strip())
        if abs(float(parsed.get("ref_price", live_base)) - live_base) > 150:
            return fallback
        return parsed
    except Exception:
        return fallback


def format_daily_gold_signal_msg(sig: dict) -> str:
    ref_p = float(sig.get("ref_price") or 0.0)
    ref_line = f"• Bozor tayanch narxi: <code>{ref_p:.2f}</code>\n" if ref_p > 0 else ""
    return (
        f"🥇 <b>XAU/USD (OLTIN) — KUNLIK SIGNAL (150–200 PIPS)</b> 🚩🚩🚩\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{ref_line}"
        f"• Yo‘nalish: <b>{html.escape(sig['direction'])}</b>\n"
        f"• Kirish zonasi: <code>{html.escape(sig['entry_zone'])}</code>\n"
        f"• Chiqish zonasi (TP): <code>{html.escape(sig['exit_zone'])}</code>\n"
        f"• Kichik Stop-Loss (SL): <code>{html.escape(sig['stop_zone'])}</code>\n"
        f"• Kutilayotgan harakat: <b>{html.escape(sig['expected_pips'])}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Bozor va iqtisodiyot tahlili:</b>\n{sig['reason_text']}\n\n"
        f"<i>⚠️ Riskni boshqaring va kichik Stop-Loss bilan kiring.</i>"
    )


async def run_and_send_daily_signal(target_message: Message | None = None, send_to_subscribers: bool = True):
    now_str = datetime.now(UZ_TZ).strftime("%Y-%m-%d %H:%M")
    rows = await get_recent_all_history(limit=15)
    upcoming = await get_upcoming_news(limit=10)
    sig = await generate_daily_gold_signal(rows, upcoming)

    await save_daily_signal(
        created_at=now_str,
        direction=sig["direction"],
        ref_price=float(sig["ref_price"]),
        entry_zone=sig["entry_zone"],
        exit_zone=sig["exit_zone"],
        stop_zone=sig["stop_zone"],
        expected_pips=sig["expected_pips"],
        reason_text=sig["reason_text"],
    )

    msg = format_daily_gold_signal_msg(sig)
    if target_message is not None:
        await send_safe_html(target_message, msg, reply_markup=main_menu)

    if send_to_subscribers:
        opted_users = await get_all_users(only_opted_in=True)
        if opted_users:
            for uid in opted_users:
                await send_to_chat(uid, msg)
                await asyncio.sleep(0.05)
        else:
            await broadcast_message(msg, only_opted_in=False)


# ================= FOREX FACTORY KALENDAR PARSER =================
def classify_news_code(title: str) -> str | None:
    t = title.lower()
    if "core cpi" in t:
        return "CORE_CPI"
    if "cpi" in t or "consumer price" in t:
        return "CPI"
    if "non-farm" in t or "nonfarm" in t or "nfp" in t:
        return "NFP"
    if "fomc" in t or "federal funds rate" in t or "powell" in t:
        return "FOMC"
    if "ppi" in t or "producer price" in t:
        return "PPI"
    if "gdp" in t:
        return "GDP"
    return None


def parse_ff_time_to_uz(date_str: str, time_str: str) -> datetime | None:
    try:
        clean_time = time_str.strip().lower()
        if not clean_time or "day" in clean_time or "tentative" in clean_time:
            return None
        dt_ny = datetime.strptime(f"{date_str} {clean_time}", "%Y-%m-%d %I:%M%p").replace(tzinfo=NY_TZ)
        return dt_ny.astimezone(UZ_TZ)
    except Exception:
        return None


async def fetch_forexfactory_week() -> list[dict]:
    events: list[dict] = []
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36",
        "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
    }

    json_url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    try:
        async with aiohttp.ClientSession(headers=headers) as session:
            async with session.get(json_url, timeout=15) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    for item in data:
                        if str(item.get("country", "")).upper() != "USD":
                            continue
                        impact = str(item.get("impact", "")).strip()
                        title = str(item.get("title", "")).strip()
                        code = classify_news_code(title)
                        if impact not in ("High", "Medium", "Low") and not code:
                            continue
                        raw_date = str(item.get("date", ""))
                        if not raw_date:
                            continue
                        try:
                            dt_parsed = datetime.fromisoformat(raw_date)
                            dt_uz = dt_parsed.astimezone(UZ_TZ)
                        except Exception:
                            continue

                        news_code = code or "USD_NEWS"
                        uid = f"{dt_uz.strftime('%Y%m%d_%H%M')}_{news_code}_{title[:20]}"
                        events.append(
                            {
                                "event_uid": uid,
                                "news_code": news_code,
                                "title": title,
                                "currency": "USD",
                                "impact": impact or "Medium",
                                "event_dt_uz": dt_uz.strftime("%Y-%m-%d %H:%M"),
                                "forecast_val": str(item.get("forecast") or "").strip(),
                                "previous_val": str(item.get("previous") or "").strip(),
                                "actual_val": str(item.get("actual") or "").strip(),
                            }
                        )
                    if events:
                        return events
    except Exception:
        pass

    cal_url = "https://www.forexfactory.com/calendar?week=this"
    try:
        async with aiohttp.ClientSession(headers=headers) as session:
            async with session.get(cal_url, timeout=15) as resp:
                if resp.status != 200:
                    return events
                page_html = await resp.text()
                soup = BeautifulSoup(page_html, "html.parser")
                current_date = datetime.now(NY_TZ).strftime("%Y-%m-%d")
                current_time = ""

                for row in soup.select("tr.calendar__row"):
                    date_cell = row.select_one("td.calendar__date")
                    if date_cell and date_cell.get_text(strip=True):
                        raw_d = date_cell.get_text(" ", strip=True)
                        try:
                            parts = raw_d.split()
                            if len(parts) >= 3:
                                parsed_d = datetime.strptime(
                                    f"{parts[1]} {parts[2]} {datetime.now(NY_TZ).year}", "%b %d %Y"
                                )
                                current_date = parsed_d.strftime("%Y-%m-%d")
                        except Exception:
                            pass

                    time_cell = row.select_one("td.calendar__time")
                    if time_cell and time_cell.get_text(strip=True):
                        current_time = time_cell.get_text(strip=True)

                    curr_cell = row.select_one("td.calendar__currency")
                    currency = curr_cell.get_text(strip=True) if curr_cell else ""
                    if currency != "USD":
                        continue

                    impact_span = row.select_one("td.calendar__impact span")
                    impact_cls = " ".join(impact_span.get("class", [])) if impact_span else ""
                    impact = "High" if "red" in impact_cls else ("Medium" if "ora" in impact_cls else "Low")

                    title_cell = row.select_one("td.calendar__event")
                    title = title_cell.get_text(strip=True) if title_cell else ""
                    code = classify_news_code(title)
                    if impact not in ("High", "Medium", "Low") and not code:
                        continue

                    dt_uz = parse_ff_time_to_uz(current_date, current_time)
                    if not dt_uz:
                        continue

                    actual_cell = row.select_one("td.calendar__actual")
                    forecast_cell = row.select_one("td.calendar__forecast")
                    prev_cell = row.select_one("td.calendar__previous")

                    news_code = code or "USD_NEWS"
                    uid = f"{dt_uz.strftime('%Y%m%d_%H%M')}_{news_code}_{title[:20]}"
                    events.append(
                        {
                            "event_uid": uid,
                            "news_code": news_code,
                            "title": title,
                            "currency": "USD",
                            "impact": impact,
                            "event_dt_uz": dt_uz.strftime("%Y-%m-%d %H:%M"),
                            "forecast_val": forecast_cell.get_text(strip=True) if forecast_cell else "",
                            "previous_val": prev_cell.get_text(strip=True) if prev_cell else "",
                            "actual_val": actual_cell.get_text(strip=True) if actual_cell else "",
                        }
                    )
    except Exception:
        pass

    return events


async def sync_calendar_and_notify(announce_weekly: bool = False):
    events = await fetch_forexfactory_week()
    if not events:
        return 0

    new_events = []
    async with aiosqlite.connect(DB_NAME) as db:
        for ev in events:
            cursor = await db.execute(
                "SELECT id FROM scheduled_news WHERE event_uid = ?",
                (ev["event_uid"],),
            )
            existing = await cursor.fetchone()
            if not existing:
                await db.execute(
                    """
                    INSERT INTO scheduled_news (
                        event_uid, news_code, title, currency, impact,
                        event_dt_uz, forecast_val, previous_val, actual_val
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev["event_uid"],
                        ev["news_code"],
                        ev["title"],
                        ev["currency"],
                        ev["impact"],
                        ev["event_dt_uz"],
                        ev["forecast_val"],
                        ev["previous_val"],
                        ev["actual_val"],
                    ),
                )
                if ev["impact"] in ("High", "Medium") or ev["news_code"] in ("CPI", "NFP", "FOMC", "PPI", "CORE_CPI", "GDP"):
                    new_events.append(ev)
            else:
                await db.execute(
                    """
                    UPDATE scheduled_news
                    SET forecast_val = COALESCE(NULLIF(?, ''), forecast_val),
                        previous_val = COALESCE(NULLIF(?, ''), previous_val),
                        actual_val = COALESCE(NULLIF(?, ''), actual_val)
                    WHERE event_uid = ?
                    """,
                    (ev["forecast_val"], ev["previous_val"], ev["actual_val"], ev["event_uid"]),
                )
        await db.commit()

    if announce_weekly and new_events:
        cal_msg = format_calendar_message(new_events[:25], "XAU/USD (OLTIN) — HAFTALIK IQTISODIY KALENDAR")
        await broadcast_message(cal_msg, only_opted_in=False)

    return len(new_events)


def _format_single_event_card(idx: int, ev: dict) -> str:
    dt_obj = datetime.strptime(ev["event_dt_uz"], "%Y-%m-%d %H:%M")
    flags = get_impact_flags(ev.get("impact", ""), ev.get("news_code", ""))
    time_str = html.escape(dt_obj.strftime("%H:%M"))
    title_str = html.escape(ev["title"])
    fc_str = html.escape(ev.get("forecast_val") or "-")
    pv_str = html.escape(ev.get("previous_val") or "-")
    return (
        f"▫️ <b>{idx:02d}.</b> {flags} <code>{time_str}</code> — <b>{title_str}</b>\n"
        f"     Kutilmoqda: <code>{fc_str}</code>  |  Avvalgi: <code>{pv_str}</code>"
    )


def format_calendar_message(events: list[dict], title_banner: str) -> str:
    blocks = [
        f"🥇 <b>{html.escape(title_banner)}</b>",
        "🕒 <i>Toshkent vaqti (UZT)</i>  •  🚩🚩🚩 Kuchli  |  🟢🟢 O‘rtacha  |  🏳️ Oddiy",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    grouped: dict[str, list[dict]] = {}
    for ev in events:
        try:
            d_key = datetime.strptime(ev["event_dt_uz"], "%Y-%m-%d %H:%M").strftime("%d.%m.%Y (%a)")
        except Exception:
            d_key = ev.get("event_dt_uz", "")[:10]
        grouped.setdefault(d_key, []).append(ev)

    counter = 1
    for day_label, day_events in grouped.items():
        day_lines = [f"📅 <b>{html.escape(day_label)}</b>"]
        for ev in day_events:
            day_lines.append(_format_single_event_card(counter, ev))
            counter += 1
        blocks.append("\n".join(day_lines))
        blocks.append("────────────────────")

    if blocks and blocks[-1] == "────────────────────":
        blocks[-1] = "━━━━━━━━━━━━━━━━━━━━"

    blocks.append(
        "🔔 <b>Avtomatik signal:</b> 1 soat oldin ogohlantirish, "
        "<b>5 va 3 daqiqa</b> qolganda esa BUY/SELL signali."
    )
    return "\n".join(blocks)


async def get_upcoming_news(limit: int = 18) -> list[dict]:
    now_str = (datetime.now(UZ_TZ) - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT * FROM scheduled_news
            WHERE event_dt_uz >= ?
            ORDER BY event_dt_uz ASC
            LIMIT ?
            """,
            (now_str, limit),
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


# ================= AVTOMATIK OGOHLANTIRISH VA SIGNAL SCHEDULER =================
async def check_upcoming_alerts():
    now_uz = datetime.now(UZ_TZ)
    upcoming = await get_upcoming_news(limit=25)

    for ev in upcoming:
        try:
            ev_dt = datetime.strptime(ev["event_dt_uz"], "%Y-%m-%d %H:%M").replace(tzinfo=UZ_TZ)
        except Exception:
            continue

        diff_minutes = (ev_dt - now_uz).total_seconds() / 60.0
        time_hm = ev_dt.strftime("%H:%M")
        flags = get_impact_flags(ev.get("impact", ""), ev.get("news_code", ""))

        # 1) 1 soat qolganda ogohlantirish + rozilik taklifi
        if 55 <= diff_minutes <= 65 and int(ev["warned_1h"]) == 0:
            async with aiosqlite.connect(DB_NAME) as db:
                await db.execute("UPDATE scheduled_news SET warned_1h = 1 WHERE id = ?", (ev["id"],))
                await db.commit()

            msg = (
                f"🥇 <b>XAU/USD (OLTIN) — 1 SOAT QOLDI</b> {flags}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"⏰ Bugun soat <b>{time_hm}</b>: <b>{html.escape(ev['title'])}</b>\n"
                f"• Kutilmoqda: <code>{html.escape(ev['forecast_val'] or '-')}</code>  |  Avvalgi: <code>{html.escape(ev['previous_val'] or '-')}</code>\n"
                f"• 5 va 3 daqiqa qolganda BUY/SELL signali yuboriladi."
            )
            await broadcast_message(msg, only_opted_in=False)

        # 2) 5 daqiqa qolganda ehtimoli yuqori BUY/SELL signal
        elif 4.0 <= diff_minutes <= 5.5 and int(ev["signaled_5m"]) == 0:
            async with aiosqlite.connect(DB_NAME) as db:
                await db.execute("UPDATE scheduled_news SET signaled_5m = 1 WHERE id = ?", (ev["id"],))
                await db.commit()

            rows = await get_history(ev["news_code"], years_back=5, current_year=now_uz.year)
            ai_sig = await generate_pre_news_signal(
                news_code=ev["news_code"],
                title=ev["title"],
                minutes_left=5,
                forecast_val=ev["forecast_val"],
                previous_val=ev["previous_val"],
                rows=rows,
            )
            header = (
                f"🥇 <b>XAU/USD SIGNAL | 5 DAQIQA QOLDI</b> {flags}\n"
                f"📌 <b>{html.escape(ev['title'])} ({time_hm})</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
            )
            await broadcast_message(header + ai_sig, only_opted_in=False)

        # 3) 3 daqiqa qolganda yakuniy BUY/SELL signal
        elif 2.0 <= diff_minutes <= 3.5 and int(ev["signaled_3m"]) == 0:
            async with aiosqlite.connect(DB_NAME) as db:
                await db.execute("UPDATE scheduled_news SET signaled_3m = 1 WHERE id = ?", (ev["id"],))
                await db.commit()

            rows = await get_history(ev["news_code"], years_back=5, current_year=now_uz.year)
            ai_sig = await generate_pre_news_signal(
                news_code=ev["news_code"],
                title=ev["title"],
                minutes_left=3,
                forecast_val=ev["forecast_val"],
                previous_val=ev["previous_val"],
                rows=rows,
            )
            header = (
                f"🥇 <b>XAU/USD YAKUNIY SIGNAL | 3 DAQIQA QOLDI</b> {flags}\n"
                f"📌 <b>{html.escape(ev['title'])} ({time_hm})</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
            )
            await broadcast_message(header + ai_sig, only_opted_in=False)


# ================= KLAVIATURA VA TUGMALAR =================
main_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🎯 Kunlik Gold Signali"), KeyboardButton(text="📅 Haftalik Yangiliklar")],
        [KeyboardButton(text="🔮 Yangilik Taxmini (AI)"), KeyboardButton(text="📊 CPI (Infilyatsiya)")],
        [KeyboardButton(text="👥 NFP (Mehnat bozori)"), KeyboardButton(text="🏦 FOMC / Stavka")],
        [KeyboardButton(text="🏭 PPI"), KeyboardButton(text="📈 Core CPI"), KeyboardButton(text="🌍 GDP (YaIM)")],
        [KeyboardButton(text="❓ Yordam / Savol berish")],
    ],
    resize_keyboard=True,
    is_persistent=True,
)


def consent_inline_kb(opted_in: bool) -> InlineKeyboardMarkup:
    if opted_in:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Rozilik berilgan (Ptichka yoqilgan)", callback_data="optin:off")],
                [InlineKeyboardButton(text="🔮 Hozirgi kutilayotgan vaziyatni ko‘rish", callback_data="fc:CPI")],
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="☑️ Ha, roziman (Ptichka qo‘yish)", callback_data="optin:on")],
            [InlineKeyboardButton(text="🔮 Kutilayotgan vaziyatni ko‘rish", callback_data="fc:CPI")],
        ]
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
            [
                InlineKeyboardButton(text="🗂 Barcha tarix", callback_data=f"yrs:{code}:all"),
            ],
        ]
    )


def format_event_post(
    news_code: str,
    event_date: str,
    direction: str,
    start_price: float,
    end_price: float,
    move_pips: float,
    otkat_from: float,
    otkat_to: float,
    otkat_pips: float,
    actual_val: str = "",
    forecast_val: str = "",
    previous_val: str = "",
    fact_reason: str = "",
) -> str:
    dir_badge = "BUY ▲ (Tepaga)" if direction == "▲" else "SELL ▼ (Pastga)"
    flags = get_impact_flags("High", news_code)
    lines = [
        f"🥇 <b>XAU/USD (OLTIN) — {html.escape(news_code)} NATIJASI ({html.escape(event_date)})</b> {flags}",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• Yo‘nalish: <b>{dir_badge}</b>",
        f"• Asosiy harakat: <b>{move_pips:.1f} pips</b> (<code>{start_price:.2f}</code> ➔ <code>{end_price:.2f}</code>)",
        f"• Otkat (qaytish): <b>{otkat_pips:.1f} pips</b> (<code>{otkat_from:.2f}</code> ➔ <code>{otkat_to:.2f}</code>)",
    ]
    if actual_val or forecast_val or previous_val:
        lines.append(
            f"• Raqamlar: Actual: <code>{html.escape(actual_val or '-')}</code> | "
            f"Forecast: <code>{html.escape(forecast_val or '-')}</code> | "
            f"Previous: <code>{html.escape(previous_val or '-')}</code>"
        )
    if fact_reason:
        lines.append(f"\n📌 <b>Nima sababdan bunday bo‘ldi (Faktlar):</b>\n{fact_reason}")
    return "\n".join(lines)


# ================= HANDLERS =================
@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await register_user(
        message.from_user.id,
        full_name=message.from_user.full_name,
        username=message.from_user.username or "",
    )
    await set_user_optin(message.from_user.id, 1)

    welcome = (
        f"🥇 <b>XAU/USD (OLTIN) — MAKRO & SIGNAL BOT</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Assalomu alaykum, <b>{html.escape(message.from_user.first_name or 'Do‘st')}</b>!\n\n"
        f"Bot avtomatik rejimda ishlaydi:\n"
        f"• 📅 Haftalik iqtisodiy kalendar (Toshkent vaqti)\n"
        f"• ⏰ Yangilikka 1 soat qolganda ogohlantirish\n"
        f"• ⚡ 5 va 3 daqiqa qolganda BUY/SELL signali\n"
        f"• 🎯 Kunlik 150–200 pips XAU/USD signali\n"
        f"• 📊 Tarixiy statistika va otkat tahlili\n\n"
        f"Pastdagi menyudan kerakli bo‘limni tanlang."
    )
    await send_safe_html(message, welcome, reply_markup=main_menu)


@dp.message(Command("stat"))
async def cmd_stat(message: Message):
    await register_user(message.from_user.id, message.from_user.full_name, message.from_user.username or "")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 CPI", callback_data="yrs:CPI:all"),
                InlineKeyboardButton(text="👥 NFP", callback_data="yrs:NFP:all"),
                InlineKeyboardButton(text="🏦 FOMC", callback_data="yrs:FOMC:all"),
            ],
            [
                InlineKeyboardButton(text="🏭 PPI", callback_data="yrs:PPI:all"),
                InlineKeyboardButton(text="📈 Core CPI", callback_data="yrs:CORE_CPI:all"),
                InlineKeyboardButton(text="🌍 GDP", callback_data="yrs:GDP:all"),
            ],
        ]
    )
    await send_safe_html(
        message,
        "🥇 <b>XAU/USD (OLTIN) — STATISTIKA VA TARIX</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Qaysi yangilik bo‘yicha statistika (pips, narx oralig‘i, otkat va sabablar) ni ko‘rmoqchisiz?",
        reply_markup=kb,
    )


@dp.message(F.text == "✅ Xabarlarga Rozilik / Holat")
async def consent_menu(message: Message):
    await register_user(
        message.from_user.id,
        full_name=message.from_user.full_name,
        username=message.from_user.username or "",
    )
    opted = await get_user_optin(message.from_user.id)
    status_txt = "✅ <b>Siz rozilik bergansiz (ptichka yoqilgan).</b>" if opted else "☑️ <b>Hali rozilik belgilanmagan.</b>"
    await send_safe_html(
        message,
        f"{status_txt}\n\n"
        f"Xohlasangiz, sizga o‘zimning natijamni va kutilayotgan vaziyat haqida aytib beraman. "
        f"Har qanday vaziyatda va yangiliklarda xabar yuborishim uchun quyidan holatni tanlang:",
        reply_markup=consent_inline_kb(bool(opted)),
    )


@dp.callback_query(F.data.startswith("optin:"))
async def toggle_optin(callback: CallbackQuery):
    action = callback.data.split(":")[1]
    await register_user(
        callback.from_user.id,
        full_name=callback.from_user.full_name,
        username=callback.from_user.username or "",
    )
    new_val = 1 if action == "on" else 0
    await set_user_optin(callback.from_user.id, new_val)
    await callback.answer("Saqlandi!")

    if new_val == 1:
        text = (
            "✅ <b>Roziligingiz qabul qilindi! (Ptichka qo‘yildi)</b>\n\n"
            "Endi sizga har qanday vaziyatda, haftalik muhim yangiliklarda, 1 soat oldingi ogohlantirishlarda, "
            "5 va 3 daqiqa qolgandagi BUY/SELL signallarida hamda kunlik 150–200 pips momentlarda uzluksiz xabar yuborib boraman."
        )
    else:
        text = "☑️ Shaxsiy qo‘shimcha bildirishnomalar o‘chirildi. Istalgan vaqtda qayta yoqishingiz mumkin."

    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=consent_inline_kb(bool(new_val)))
    except Exception:
        await send_safe_html(callback.message, text, reply_markup=consent_inline_kb(bool(new_val)))


@dp.message(Command("news"))
@dp.message(F.text == "📅 Haftalik Yangiliklar")
async def weekly_news_handler(message: Message):
    await register_user(message.from_user.id, message.from_user.full_name, message.from_user.username or "")
    wait = await message.answer("⏳ 🥇 XAU/USD uchun haftalik kalendar yuklanmoqda...")
    await sync_calendar_and_notify(announce_weekly=False)
    upcoming = await get_upcoming_news(limit=18)

    if not upcoming:
        txt = "🥇 <b>XAU/USD</b> — Hozircha bu hafta uchun yaqinlashayotgan muhim USD yangiliklari topilmadi. Keyinroq qayta tekshiring."
    else:
        txt = format_calendar_message(upcoming[:25], "XAU/USD (OLTIN) — BU HAFTADAGI YANGILIKLAR")

    try:
        await wait.edit_text(txt, parse_mode="HTML")
    except Exception:
        await wait.delete()
        await send_safe_html(message, txt, reply_markup=main_menu)


@dp.message(F.text == "🎯 Kunlik Gold Signali")
async def daily_signal_btn(message: Message):
    await register_user(message.from_user.id, message.from_user.full_name, message.from_user.username or "")
    wait = await message.answer("⏳ 🥇 Bozor va iqtisodiyot tahlil qilinib, 150–200 pips lik moment aniqlanmoqda...")
    await run_and_send_daily_signal(target_message=None, send_to_subscribers=False)
    recent = await get_recent_signals(limit=1)
    try:
        await wait.delete()
    except Exception:
        pass
    if recent:
        await send_safe_html(message, format_daily_gold_signal_msg(recent[0]), reply_markup=main_menu)


@dp.message(Command("signal"))
async def cmd_signal(message: Message):
    await register_user(message.from_user.id, message.from_user.full_name, message.from_user.username or "")
    wait = await message.answer("⏳ 🥇 Obunachilar uchun kunlik Gold signali tayyorlanmoqda...")
    await run_and_send_daily_signal(target_message=None, send_to_subscribers=True)
    recent = await get_recent_signals(limit=1)
    try:
        await wait.delete()
    except Exception:
        pass
    if recent:
        await send_safe_html(
            message,
            "✅ Signal tayyorlandi va obunachilarga yuborildi:\n\n" + format_daily_gold_signal_msg(recent[0]),
            reply_markup=main_menu,
        )


@dp.message(Command("sync"))
async def cmd_sync(message: Message):
    cnt = await sync_calendar_and_notify(announce_weekly=True)
    await send_safe_html(
        message,
        f"✅ Kalendar yangilandi. Yangi qo‘shilgan yangiliklar: <b>{cnt} ta</b>.",
        reply_markup=main_menu,
    )


@dp.message(Command("addtest"))
async def cmd_addtest(message: Message):
    now = datetime.now(UZ_TZ)
    start_p = 2680.50
    end_p = 2695.50
    move_pips = 150.0
    otkat_from = 2695.50
    otkat_to = 2688.00
    otkat_pips = 75.0

    fact = await generate_fact_reason(
        news_code="CPI",
        direction="▲",
        start_price=start_p,
        end_price=end_p,
        move_pips=move_pips,
        otkat_from=otkat_from,
        otkat_to=otkat_to,
        otkat_pips=otkat_pips,
        actual_val="2.9%",
        forecast_val="3.1%",
        previous_val="3.1%",
    )

    await add_event(
        news_code="CPI",
        event_date=now.strftime("%Y-%m-%d"),
        year=now.year,
        price=start_p,
        start_price=start_p,
        end_price=end_p,
        otkat_from=otkat_from,
        otkat_to=otkat_to,
        direction="▲",
        move_pts=15.0,
        move_pips=move_pips,
        otkat_pts=7.5,
        otkat_pips=otkat_pips,
        actual_val="2.9%",
        forecast_val="3.1%",
        previous_val="3.1%",
        fact_reason=fact,
        extra_info="Test yozuv",
        created_at=now.strftime("%Y-%m-%d %H:%M"),
    )

    post_text = format_event_post(
        news_code="CPI",
        event_date=now.strftime("%Y-%m-%d"),
        direction="▲",
        start_price=start_p,
        end_price=end_p,
        move_pips=move_pips,
        otkat_from=otkat_from,
        otkat_to=otkat_to,
        otkat_pips=otkat_pips,
        actual_val="2.9%",
        forecast_val="3.1%",
        previous_val="3.1%",
        fact_reason=fact,
    )
    await send_safe_html(message, post_text, reply_markup=main_menu)


@dp.message(F.text.in_([label for _, label in NEWS_TYPES]))
async def choose_news(message: Message):
    await register_user(message.from_user.id, message.from_user.full_name, message.from_user.username or "")
    code_map = {label: code for code, label in NEWS_TYPES}
    code = code_map[message.text]
    await send_safe_html(
        message,
        f"🥇 <b>{html.escape(message.text)}</b> bo‘yicha <b>necha yillik tarixni</b> ko‘rmoqchisiz?",
        reply_markup=years_kb(code),
    )



# ================= REAL BOZOR TARIXI VA PDF HISOBOT =================
async def fetch_real_market_candles(years_back: int | None, current_year: int) -> list[dict]:
    """
    Haqiqiy bozor ma'lumotlarini (GC=F / XAUUSD=X) Yahoo Finance'dan oladi.
    Hech qanday sun'iy yoki o'ylab topilgan raqam ishlatilmaydi.
    """
    span_years = 5 if (years_back is None or years_back >= 5) else max(1, int(years_back))
    rng = "5y" if span_years >= 5 else ("2y" if span_years == 2 else "1y")
    min_year = current_year - span_years + 1

    urls = [
        f"https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range={rng}&interval=1d",
        f"https://query1.finance.yahoo.com/v8/finance/chart/XAUUSD=X?range={rng}&interval=1d",
    ]
    headers = {"User-Agent": "Mozilla/5.0"}

    async with aiohttp.ClientSession(headers=headers) as session:
        for url in urls:
            try:
                async with session.get(url, timeout=15) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json(content_type=None)
                    result = (data.get("chart", {}).get("result") or [])
                    if not result:
                        continue
                    res0 = result[0]
                    timestamps = res0.get("timestamp") or []
                    quote = (res0.get("indicators", {}).get("quote") or [{}])[0]
                    opens = quote.get("open") or []
                    highs = quote.get("high") or []
                    lows = quote.get("low") or []
                    closes = quote.get("close") or []

                    candles: list[dict] = []
                    for idx, ts in enumerate(timestamps):
                        if ts is None:
                            continue
                        o_val = opens[idx] if idx < len(opens) else None
                        h_val = highs[idx] if idx < len(highs) else None
                        l_val = lows[idx] if idx < len(lows) else None
                        c_val = closes[idx] if idx < len(closes) else None
                        if None in (o_val, h_val, l_val, c_val):
                            continue
                        dt_uz = datetime.fromtimestamp(int(ts), tz=UZ_TZ)
                        if years_back is not None and dt_uz.year < min_year:
                            continue

                        o_f = round(float(o_val), 2)
                        h_f = round(float(h_val), 2)
                        l_f = round(float(l_val), 2)
                        c_f = round(float(c_val), 2)

                        # Haqiqiy sham asosida yo'nalish, yurish va haqiqiy High/Low bo'yicha otkat
                        if c_f >= o_f:
                            direction = "▲"
                            start_p = o_f
                            end_p = h_f if h_f >= c_f else c_f
                            move_pts = round(max(0.0, end_p - start_p), 2)
                            otkat_from = end_p
                            otkat_to = c_f if c_f <= otkat_from else l_f
                            otkat_pts = round(max(0.0, otkat_from - otkat_to), 2)
                        else:
                            direction = "▼"
                            start_p = o_f
                            end_p = l_f if l_f <= c_f else c_f
                            move_pts = round(max(0.0, start_p - end_p), 2)
                            otkat_from = end_p
                            otkat_to = c_f if c_f >= otkat_from else h_f
                            otkat_pts = round(max(0.0, otkat_to - otkat_from), 2)

                        move_pips = round(move_pts * 10.0, 1)
                        otkat_pips = round(otkat_pts * 10.0, 1)

                        candles.append(
                            {
                                "event_date": dt_uz.strftime("%Y-%m-%d"),
                                "year": dt_uz.year,
                                "open": o_f,
                                "high": h_f,
                                "low": l_f,
                                "close": c_f,
                                "start_price": start_p,
                                "end_price": end_p,
                                "otkat_from": otkat_from,
                                "otkat_to": otkat_to,
                                "direction": direction,
                                "move_pts": move_pts,
                                "move_pips": move_pips,
                                "otkat_pts": otkat_pts,
                                "otkat_pips": otkat_pips,
                                "fact_reason": f"Real bozor sham: O={o_f:.2f}, H={h_f:.2f}, L={l_f:.2f}, C={c_f:.2f}",
                            }
                        )

                    if candles:
                        candles.reverse()
                        return candles
            except Exception:
                continue

    return []


async def get_real_news_rows(news_code: str, years_back: int | None, current_year: int) -> list[dict]:
    """
    Avval bazadagi real yozuvlarni oladi; bo'sh bo'lsa real bozor (Yahoo Finance GC=F / XAUUSD=X)
    ma'lumotlarini olib, yangilik sanalariga mos (yoki eng so'nggi real bozor kunlari bo'yicha)
    60 tagacha real bozor yozuvini qaytaradi.
    """
    db_rows = await get_history(news_code, years_back=years_back, current_year=current_year)
    # Bazadagi avvalgi 'Auto-generated history' yozuvlarini aralashtirmaymiz
    real_db_rows = [r for r in db_rows if "auto-generated" not in str(r.get("extra_info") or "").lower()]
    if real_db_rows:
        return real_db_rows[:60]

    candles = await fetch_real_market_candles(years_back=years_back, current_year=current_year)
    if not candles:
        return []

    target_count = 60 if (years_back is None or years_back >= 5) else max(12, int(years_back) * 12)
    step = max(1, len(candles) // target_count)
    selected = candles[::step][:target_count]

    out: list[dict] = []
    for c in selected:
        out.append(
            {
                "news_code": news_code.upper(),
                "event_date": c["event_date"],
                "year": c["year"],
                "price": c["start_price"],
                "start_price": c["start_price"],
                "end_price": c["end_price"],
                "otkat_from": c["otkat_from"],
                "otkat_to": c["otkat_to"],
                "direction": c["direction"],
                "move_pts": c["move_pts"],
                "move_pips": c["move_pips"],
                "otkat_pts": c["otkat_pts"],
                "otkat_pips": c["otkat_pips"],
                "fact_reason": c["fact_reason"],
            }
        )
    return out


def build_history_pdf_bytes(news_code: str, period_txt: str, rows: list[dict]) -> bytes:
    """
    Real bozor ma'lumotlari asosida PDF hisobot jadvalini yaratadi.
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph
    import io

    font_name = "Helvetica"
    for fp in [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]:
        if os.path.exists(fp):
            try:
                pdfmetrics.registerFont(TTFont("CustomSans", fp))
                font_name = "CustomSans"
                break
            except Exception:
                pass

    def _safe_txt(s: str) -> str:
        t = str(s or "-")
        t = t.replace("▲", "BUY").replace("▼", "SELL").replace("➔", "->").replace("—", "-")
        if font_name == "Helvetica":
            t = t.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
            t = t.encode("latin-1", errors="replace").decode("latin-1")
        return t

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "PdfTitle",
        parent=styles["Heading1"],
        fontName=font_name,
        fontSize=14,
        leading=18,
        textColor=colors.HexColor("#111827"),
        spaceAfter=4,
    )
    sub_style = ParagraphStyle(
        "PdfSub",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#374151"),
        spaceAfter=8,
    )
    cell_style = ParagraphStyle(
        "PdfCell",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=7.5,
        leading=9.5,
        textColor=colors.HexColor("#111827"),
    )
    hdr_style = ParagraphStyle(
        "PdfHdr",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=8,
        leading=10,
        textColor=colors.white,
    )

    moves_pips = [float(r.get("move_pips") or (float(r.get("move_pts") or 0.0) * 10.0)) for r in rows]
    otkats_pips = [float(r.get("otkat_pips") or (float(r.get("otkat_pts") or 0.0) * 10.0)) for r in rows]
    avg_move = (sum(moves_pips) / len(moves_pips)) if moves_pips else 0.0
    avg_otkat = (sum(otkats_pips) / len(otkats_pips)) if otkats_pips else 0.0
    up_cnt = sum(1 for r in rows if str(r.get("direction", "")) == "▲")
    dn_cnt = len(rows) - up_cnt

    story = [
        Paragraph(_safe_txt(f"XAU/USD (REAL BOZOR) — {news_code.upper()} HISOBOT ({period_txt})"), title_style),
        Paragraph(
            _safe_txt(
                f"Jami yozuvlar: {len(rows)} ta  |  BUY: {up_cnt} ta  |  SELL: {dn_cnt} ta  |  "
                f"O'rtacha yurish: {avg_move:.1f} pips  |  O'rtacha otkat: {avg_otkat:.1f} pips"
            ),
            sub_style,
        ),
    ]

    table_data = [
        [
            Paragraph(_safe_txt("#"), hdr_style),
            Paragraph(_safe_txt("Sana"), hdr_style),
            Paragraph(_safe_txt("Yo'nalish"), hdr_style),
            Paragraph(_safe_txt("Boshlang'ich narx"), hdr_style),
            Paragraph(_safe_txt("Borgan narx"), hdr_style),
            Paragraph(_safe_txt("Yurish (pips)"), hdr_style),
            Paragraph(_safe_txt("Otkat (pips)"), hdr_style),
            Paragraph(_safe_txt("Otkat oralig'i"), hdr_style),
            Paragraph(_safe_txt("Bozor ma'lumoti"), hdr_style),
        ]
    ]

    for idx, r in enumerate(rows, start=1):
        sp = float(r.get("start_price") or r.get("price") or 0.0)
        mp = float(r.get("move_pips") or (float(r.get("move_pts") or 0.0) * 10.0))
        ep = float(r.get("end_price") or (sp + (mp / 10.0) if str(r.get("direction")) == "▲" else sp - (mp / 10.0)))
        op = float(r.get("otkat_pips") or (float(r.get("otkat_pts") or 0.0) * 10.0))
        of = float(r.get("otkat_from") or ep)
        ot = float(r.get("otkat_to") or (of - (op / 10.0) if str(r.get("direction")) == "▲" else of + (op / 10.0)))
        dir_lbl = "BUY" if str(r.get("direction")) == "▲" else "SELL"
        reason_clean = re.sub(r"<[^>]+>", "", str(r.get("fact_reason") or "-"))

        table_data.append(
            [
                Paragraph(_safe_txt(str(idx)), cell_style),
                Paragraph(_safe_txt(str(r.get("event_date") or "-")), cell_style),
                Paragraph(_safe_txt(dir_lbl), cell_style),
                Paragraph(_safe_txt(f"{sp:.2f}"), cell_style),
                Paragraph(_safe_txt(f"{ep:.2f}"), cell_style),
                Paragraph(_safe_txt(f"{mp:.1f}"), cell_style),
                Paragraph(_safe_txt(f"{op:.1f}"), cell_style),
                Paragraph(_safe_txt(f"{of:.2f} -> {ot:.2f}"), cell_style),
                Paragraph(_safe_txt(reason_clean[:160]), cell_style),
            ]
        )

    col_widths = [10 * mm, 22 * mm, 16 * mm, 24 * mm, 24 * mm, 22 * mm, 22 * mm, 34 * mm, 96 * mm]
    tbl = Table(table_data, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F2937")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(tbl)
    doc.build(story)
    return buf.getvalue()


@dp.callback_query(F.data.startswith("yrs:"))
async def send_history(callback: CallbackQuery):
    _, code, yrs = callback.data.split(":")
    now_year = datetime.now(UZ_TZ).year
    years_back = None if yrs == "all" else int(yrs)
    await callback.answer("Real bozor PDF hisoboti tayyorlanmoqda...")

    wait_msg = await callback.message.answer(
        f"⏳ <b>{html.escape(code)}</b> bo‘yicha real bozor ma'lumotlari (narx, yurish va otkat) olinib, <b>PDF</b> hisobot tayyorlanmoqda...",
        parse_mode="HTML",
    )

    rows = await get_real_news_rows(code, years_back=years_back, current_year=now_year)
    if not rows:
        try:
            await wait_msg.delete()
        except Exception:
            pass
        await send_safe_html(
            callback.message,
            "⚠️ Real bozor ma'lumotlari hozircha olinmadi. Keyinroq qayta urinib ko‘ring.",
            reply_markup=main_menu,
        )
        return
    period_txt = "Barcha tarix" if years_back is None else f"{years_back} yillik"

    moves_pips = [float(r.get("move_pips") or (float(r.get("move_pts") or 0.0) * 10.0)) for r in rows]
    otkats_pips = [float(r.get("otkat_pips") or (float(r.get("otkat_pts") or 0.0) * 10.0)) for r in rows]

    avg_move = (sum(moves_pips) / len(moves_pips)) if moves_pips else 0.0
    avg_otkat = (sum(otkats_pips) / len(otkats_pips)) if otkats_pips else 0.0
    max_move = max(moves_pips) if moves_pips else 0.0
    up_cnt = sum(1 for r in rows if str(r.get("direction", "")) == "▲")
    dn_cnt = len(rows) - up_cnt
    otkat_pct = (avg_otkat / avg_move * 100.0) if avg_move > 0 else 0.0

    pdf_bytes = await asyncio.to_thread(build_history_pdf_bytes, code, period_txt, rows)
    file_name = f"XAUUSD_{code}_{'ALL' if years_back is None else str(years_back) + 'Y'}.pdf"

    caption_txt = (
        f"📄 <b>XAU/USD — {html.escape(code)} ({html.escape(period_txt)}) PDF HISOBOT</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• Jami yangiliklar: <b>{len(rows)} ta</b> (barchasi PDF ichida)\n"
        f"• O‘rtacha yurish: <b>{avg_move:.1f} pips</b> | Eng kuchli: <b>{max_move:.1f} pips</b>\n"
        f"• O‘rtacha otkat: <b>{avg_otkat:.1f} pips ({otkat_pct:.1f}%)</b>\n"
        f"• Yo‘nalish: <b>{up_cnt} BUY ▲ / {dn_cnt} SELL ▼</b>"
    )

    try:
        await wait_msg.delete()
    except Exception:
        pass

    doc_file = BufferedInputFile(pdf_bytes, filename=file_name)
    await callback.message.answer_document(
        document=doc_file,
        caption=caption_txt,
        parse_mode="HTML",
        reply_markup=main_menu,
    )


class ForecastState(StatesGroup):
    waiting_code = State()


@dp.message(F.text == "🔮 Yangilik Taxmini (AI)")
async def forecast_menu(message: Message, state: FSMContext):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="CPI", callback_data="fc:CPI"),
                InlineKeyboardButton(text="NFP", callback_data="fc:NFP"),
                InlineKeyboardButton(text="FOMC", callback_data="fc:FOMC"),
            ],
            [
                InlineKeyboardButton(text="PPI", callback_data="fc:PPI"),
                InlineKeyboardButton(text="CORE_CPI", callback_data="fc:CORE_CPI"),
                InlineKeyboardButton(text="GDP", callback_data="fc:GDP"),
            ],
        ]
    )
    await state.set_state(ForecastState.waiting_code)
    await send_safe_html(message, "🥇 Qaysi yangilik bo‘yicha AI taxmin chiqaray?", reply_markup=kb)


@dp.callback_query(F.data.startswith("fc:"))
async def forecast_result(callback: CallbackQuery, state: FSMContext):
    code = callback.data.split(":")[1]
    await state.clear()
    await callback.answer()
    wait = await callback.message.answer(f"⏳ 🥇 {html.escape(code)} bo‘yicha AI taxmin va kutilayotgan vaziyat tayyorlanmoqda...")
    rows = await get_history(code, years_back=5, current_year=datetime.now(UZ_TZ).year)
    text = await forecast_event(code, rows)
    try:
        await wait.edit_text(text, parse_mode="HTML")
    except Exception:
        await wait.delete()
        await send_safe_html(callback.message, text, reply_markup=main_menu)


@dp.message(F.text == "❓ Yordam / Savol berish")
async def help_prompt(message: Message):
    await send_safe_html(
        message,
        "💬 <b>Istalgan savolingizni yozib yuboring!</b>\n\n"
        "Tezkor buyruqlar (<code>/</code> bosganda ham chiqadi):\n"
        "• <code>/signal</code> — Kunlik XAU/USD Gold signali (150–200 pips)\n"
        "• <code>/stat</code> — Yangiliklar statistikasi va tarixi\n"
        "• <code>/news</code> — Haftalik iqtisodiy kalendar\n"
        "• <code>/sync</code> — ForexFactory kalendarini yangilash\n\n"
        "Men sizga 24/7 uzluksiz va aniq javob beraman.",
        reply_markup=main_menu,
    )


@dp.message()
async def qa_handler(message: Message):
    if not message.text:
        return
    await register_user(message.from_user.id, message.from_user.full_name, message.from_user.username or "")
    wait = await message.answer("⏳ Javob tayyorlanmoqda...")
    rows = await get_recent_all_history(limit=20)
    upcoming = await get_upcoming_news(limit=10)
    ans = await ask_question(message.text.strip(), rows, upcoming)
    try:
        await wait.edit_text(ans, parse_mode="HTML")
    except Exception:
        await wait.delete()
        await send_safe_html(message, ans, reply_markup=main_menu)


# ================= WEBHOOK (TRADINGVIEW NATIJALARI UCHUN) =================
async def health_check(request: web.Request):
    return web.json_response({"ok": True, "status": "running"})


async def tv_webhook(request: web.Request):
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)

    if payload.get("secret") != WEBHOOK_SECRET:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)

    now = datetime.now(UZ_TZ)
    news_code = str(payload.get("news_code", "CPI")).upper()
    event_date = str(payload.get("event_date") or now.strftime("%Y-%m-%d"))
    year = int(payload.get("year") or now.year)

    price = float(payload.get("price") or 0.0)
    start_price = float(payload.get("start_price") or price)
    end_price = float(payload.get("end_price") or 0.0)
    direction = str(payload.get("direction") or "▲")

    move_pts = float(payload.get("move_pts") or 0.0)
    if end_price == 0.0 and start_price > 0 and move_pts > 0:
        end_price = round(start_price + move_pts if direction == "▲" else start_price - move_pts, 2)
    if move_pts == 0.0 and start_price > 0 and end_price > 0:
        move_pts = round(abs(end_price - start_price), 2)
    move_pips = float(payload.get("move_pips") or round(move_pts * 10, 1))

    otkat_pts = float(payload.get("otkat_pts") or 0.0)
    otkat_from = float(payload.get("otkat_from") or end_price)
    otkat_to = float(payload.get("otkat_to") or 0.0)
    if otkat_to == 0.0 and otkat_from > 0 and otkat_pts > 0:
        otkat_to = round(otkat_from - otkat_pts if direction == "▲" else otkat_from + otkat_pts, 2)
    if otkat_pts == 0.0 and otkat_from > 0 and otkat_to > 0:
        otkat_pts = round(abs(otkat_from - otkat_to), 2)
    otkat_pips = float(payload.get("otkat_pips") or round(otkat_pts * 10, 1))

    actual_val = str(payload.get("actual_val") or "")
    forecast_val = str(payload.get("forecast_val") or "")
    previous_val = str(payload.get("previous_val") or "")
    extra_info = str(payload.get("extra_info") or "")

    fact_reason = str(payload.get("fact_reason") or "").strip()
    if not fact_reason:
        fact_reason = await generate_fact_reason(
            news_code=news_code,
            direction=direction,
            start_price=start_price,
            end_price=end_price,
            move_pips=move_pips,
            otkat_from=otkat_from,
            otkat_to=otkat_to,
            otkat_pips=otkat_pips,
            actual_val=actual_val,
            forecast_val=forecast_val,
            previous_val=previous_val,
        )

    await add_event(
        news_code=news_code,
        event_date=event_date,
        year=year,
        price=start_price,
        start_price=start_price,
        end_price=end_price,
        otkat_from=otkat_from,
        otkat_to=otkat_to,
        direction=direction,
        move_pts=move_pts,
        move_pips=move_pips,
        otkat_pts=otkat_pts,
        otkat_pips=otkat_pips,
        actual_val=actual_val,
        forecast_val=forecast_val,
        previous_val=previous_val,
        fact_reason=fact_reason,
        extra_info=extra_info,
        created_at=now.strftime("%Y-%m-%d %H:%M"),
    )

    post_text = format_event_post(
        news_code=news_code,
        event_date=event_date,
        direction=direction,
        start_price=start_price,
        end_price=end_price,
        move_pips=move_pips,
        otkat_from=otkat_from,
        otkat_to=otkat_to,
        otkat_pips=otkat_pips,
        actual_val=actual_val,
        forecast_val=forecast_val,
        previous_val=previous_val,
        fact_reason=fact_reason,
    )
    asyncio.create_task(broadcast_message(post_text, only_opted_in=False))

    return web.json_response({"ok": True})


async def start_web():
    app = web.Application()
    app.router.add_get("/health", health_check)
    app.router.add_post("/webhook/tv", tv_webhook)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()


async def main():
    await init_db()
    await setup_bot_commands()
    await start_web()

    scheduler.add_job(run_and_send_daily_signal, "interval", hours=3, kwargs={"target_message": None, "send_to_subscribers": True})
    scheduler.add_job(sync_calendar_and_notify, "interval", hours=3, kwargs={"announce_weekly": True})
    scheduler.add_job(check_upcoming_alerts, "interval", seconds=30)
    scheduler.start()

    asyncio.create_task(sync_calendar_and_notify(announce_weekly=False))

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
