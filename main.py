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
    return 3703.20, "Boshlang‘ich zaxira narx"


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

    lines = [
        f"⏳ <b>OLDINDAN KIRISH ZONASI ({minutes_left} DAQIQA QOLDI)</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• Yangilik: <b>{html.escape(title)}</b> (<code>{html.escape(news_code)}</code>)",
        f"• Tayanch narx: <code>{ref_price:.2f}</code> ({html.escape(price_src)})",
        f"• Ehtimoliy yo‘nalish: <b>{direction}</b> (Tarix: {up_cnt} ▲ / {dn_cnt} ▼)",
        f"• <b>Kirish zonasi:</b> <code>{entry_low:.2f} – {entry_high:.2f}</code>",
        f"• Stop-Loss (SL): <code>{sl_price:.2f}</code>",
        f"• Maqsad (TP1 / TP2): <code>{tp1:.2f}</code> / <code>{tp2:.2f}</code>",
        f"• O‘rtacha yurish / otkat: <b>{avg_move:.1f} pt</b> / <b>{avg_otkat:.1f} pt</b>",
        f"• Forecast: <b>{html.escape(forecast_val or '-')}</b> | Previous: <b>{html.escape(previous_val or '-')}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        "<i>⚠️ Yangilik vaqtida spred kengayadi. Kichik lot va qat'iy SL bilan ishlang.</i>",
    ]
    return "\n".join(lines)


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

    reason_text = "\n".join(
        [
            f"1) Joriy tayanch narx ({ref_price:.2f}, {price_src}) atrofida kutish zonasidan reaksiya kuzatilmoqda.",
            f"2) Tarixiy yozuvlarda {up_cnt} ta ▲ va {dn_cnt} ta ▼ harakat qayd etilgan.",
            f"3) Kichik Stop-Loss ({sl_low:.2f} – {sl_high:.2f}) bilan bosqichma-bosqich foyda olish tavsiya etiladi.",
        ]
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

    lines = [
        "🥇 <b>XAU/USD (OLTIN) — KUNLIK SIGNAL (150–200 PIPS)</b> 🚩🚩🚩",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• Bozor tayanch narxi: <code>{ref_price:.2f}</code>",
        f"• Yo‘nalish: <b>{direction}</b>",
        f"• Kirish zonasi: <code>{entry_low:.2f} - {entry_high:.2f}</code>",
        f"• Chiqish zonasi (TP): <code>{exit_low:.2f} - {exit_high:.2f}</code>",
        f"• Kichik Stop-Loss (SL): <code>{sl_low:.2f} - {sl_high:.2f}</code>",
        "• Kutilayotgan harakat: <b>150 - 200 pips</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📌 <b>Bozor va iqtisodiyot tahlili:</b>\n{reason_text}",
        "",
        "<i>⚠️ Riskni boshqaring va kichik Stop-Loss bilan kiring.</i>",
    ]
    return "\n".join(lines)


async def forecast_event(news_code: str, rows: list[dict]) -> str:
    summary = "\n".join(
        [
            f"- {r['event_date']} | Narx: {r['price']} | Yurish {r['direction']}: {r['move_pts']} pt | Otkat: {r['otkat_pts']} pt"
            for r in rows[:15]
        ]
    ) or "Bazadagi tarix hali kam."

    prompt = (
        f"Siz XAU/USD (Oltin) makro tahlilchi yordamchisiz. Javobni o‘zbek tilida, qisqa va tushunarli yozing. "
        f"Yulduzcha (**) va hashtag (#) ishlatmang.\n"
        f"Yangilik: {news_code}\n"
        f"Tarixiy ma'lumotlar:\n{summary}\n\n"
        f"Kelayotgan {news_code} uchun XAU/USD bo‘yicha ehtimoliy stsenariylar va taxminiy natijalarni yozing. "
        f"Oxirida: 'Bu moliyaviy maslahat emas, faqat tahliliy ehtimol.'"
    )
    return await _run_gemini(prompt)


async def ask_question(question: str, rows: list[dict]) -> str:
    summary = "\n".join(
        [
            f"- [{r['news_code']}] {r['event_date']} | Narx: {r['price']} | Yurish {r['direction']}: {r['move_pts']} pt | Otkat: {r['otkat_pts']} pt"
            for r in rows[:12]
        ]
    ) or "Hozircha bazada tarixiy yozuvlar yo‘q."

    prompt = (
        f"Siz XAU/USD va makro yangiliklar (CPI, NFP, FOMC, PPI, CORE_CPI, GDP) bo‘yicha yordamchisiz. "
        f"Javobni o‘zbek tilida, yulduzcha (**) ishlatmasdan yozing.\n"
        f"Oxirgi tarixiy yozuvlar:\n{summary}\n\n"
        f"Foydalanuvchi savoli: {question}\n"
        f"Qisqa, aniq va foydali javob bering. Oxirida qisqa risk eslatmasi bering."
    )
    return await _run_gemini(prompt)


# ================= MENYU VA KLAVIATURALAR =================
class ForecastState(StatesGroup):
    waiting_code = State()


main_menu = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="🎯 Kunlik Gold Signali"),
            KeyboardButton(text="📚 Tarixiy yangiliklar"),
        ],
        [
            KeyboardButton(text="🔮 Yangilik Taxmini (AI)"),
            KeyboardButton(text="📅 Yaqin yangiliklar"),
        ],
    ],
    resize_keyboard=True,
)

historical_menu = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="📊 CPI (Infilyatsiya)"),
            KeyboardButton(text="📈 Core CPI"),
            KeyboardButton(text="👥 NFP (Mehnat bozori)"),
        ],
        [
            KeyboardButton(text="🏦 FOMC / Stavka"),
            KeyboardButton(text="🏭 PPI"),
            KeyboardButton(text="🌍 GDP (YaIM)"),
        ],
        [
            KeyboardButton(text="⬅️ Asosiy menyu"),
        ],
    ],
    resize_keyboard=True,
)


def years_kb(code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="1 yillik", callback_data=f"yrs:{code}:1"),
                InlineKeyboardButton(text="3 yillik", callback_data=f"yrs:{code}:3"),
                InlineKeyboardButton(text="5 yillik", callback_data=f"yrs:{code}:5"),
            ],
            [
                InlineKeyboardButton(text="10 yillik", callback_data=f"yrs:{code}:10"),
                InlineKeyboardButton(text="🗂 Barcha tarix", callback_data=f"yrs:{code}:all"),
            ],
        ]
    )


# ================= HANDLERLAR =================
@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    u = message.from_user
    if u:
        await register_user(u.id, u.full_name or "", u.username or "")
    welcome_lines = [
        "Assalomu alaykum! <b>XAU/USD Makro &amp; Signal Bot</b>iga xush kelibsiz.",
        "",
        "• <b>🎯 Kunlik Gold Signali</b> — joriy tayanch narx asosida signal.",
        "• <b>📚 Tarixiy yangiliklar</b> — CPI, Core CPI, NFP, FOMC, PPI, GDP bo‘yicha 1–10 yillik tarix.",
        "• <b>🔮 Yangilik Taxmini (AI)</b> — yangilik bo‘yicha AI tahlili.",
        "• Test yangilik (5 daqiqadan keyinga): <code>/testnews</code>",
        "• Test tarixiy yozuv: <code>/addtest</code>",
    ]
    await send_safe_html(message, "\n".join(welcome_lines), reply_markup=main_menu)


@dp.message(Command("addtest"))
async def cmd_addtest(message: Message):
    now = datetime.now(UZ_TZ)
    await add_event(
        news_code="CPI",
        event_date=now.strftime("%Y-%m-%d"),
        year=now.year,
        price=3703.20,
        direction="▲",
        move_pts=22.0,
        otkat_pts=8.0,
        extra_info="Test yozuv",
        created_at=now.strftime("%Y-%m-%d %H:%M"),
    )
    await send_safe_html(
        message,
        "✅ <b>CPI</b> uchun 1 ta test yozuv qo‘shildi. <b>📚 Tarixiy yangiliklar</b> -&gt; <b>📊 CPI (Infilyatsiya)</b> ni bosing.",
    )


@dp.message(Command("testnews"))
async def cmd_testnews(message: Message):
    dt_target = (datetime.now(UZ_TZ) + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")
    await add_scheduled_news(
        news_code="CPI",
        title="CPI m/m (Test)",
        event_dt_uz=dt_target,
        forecast_val="0.3%",
        previous_val="0.2%",
    )
    await send_safe_html(
        message,
        f"✅ Test yangilik <code>{html.escape(dt_target)}</code> (UZ) ga qo‘shildi. 5 va 3 daqiqa qolganda kirish zonasi yuboriladi.",
    )


@dp.message(F.text == "📚 Tarixiy yangiliklar")
async def open_historical_menu(message: Message):
    await send_safe_html(
        message,
        "📚 <b>Tarixiy yangiliklar</b> bo‘limi. Kerakli yangilikni tanlang:",
        reply_markup=historical_menu,
    )


@dp.message(F.text == "⬅️ Asosiy menyu")
async def back_to_main_menu(message: Message):
    await send_safe_html(message, "🏠 Asosiy menyu:", reply_markup=main_menu)


@dp.message(F.text == "🎯 Kunlik Gold Signali")
async def cmd_daily_signal(message: Message):
    wait = await message.answer("⏳ Kunlik Gold signali hisoblanmoqda...")
    msg = await build_daily_gold_signal_message()
    try:
        await wait.edit_text(msg, parse_mode="HTML")
    except Exception:
        await wait.delete()
        await send_safe_html(message, msg)


@dp.message(F.text == "📅 Yaqin yangiliklar")
async def cmd_upcoming_news(message: Message):
    items = await get_scheduled_news_list(limit=10)
    if not items:
        await send_safe_html(
            message,
            "📅 Rejalashtirilgan yangiliklar ro‘yxati hozircha bo‘sh.\n"
            "Test qo‘shish uchun <code>/testnews</code> yuboring yoki webhook orqali yangilik kiriting.",
        )
        return
    lines = ["📅 <b>Rejalashtirilgan muhim yangiliklar (UZ):</b>", ""]
    for idx, it in enumerate(items, start=1):
        lines.append(
            f"{idx}. <b>{html.escape(it['event_dt_uz'])}</b> | <code>{html.escape(it['news_code'])}</code> — "
            f"{html.escape(it['title'])} (F: {html.escape(it['forecast_val'] or '-')} / P: {html.escape(it['previous_val'] or '-')})"
        )
    await send_safe_html(message, "\n".join(lines))


@dp.message(F.text.in_(list(NEWS_LABEL_TO_CODE.keys())))
async def choose_news(message: Message):
    code = NEWS_LABEL_TO_CODE[message.text]
    await send_safe_html(
        message,
        f"<b>{html.escape(message.text)}</b> bo‘yicha <b>necha yillik tarixni</b> ko‘rmoqchisiz?",
        reply_markup=years_kb(code),
    )


@dp.callback_query(F.data.startswith("yrs:"))
async def send_history(callback: CallbackQuery):
    _, code, yrs = callback.data.split(":")
    now_year = datetime.now(UZ_TZ).year
    years_back = None if yrs == "all" else int(yrs)
    rows = await get_history(code, years_back=years_back, current_year=now_year)
    await callback.answer()

    if not rows:
        period_lbl = "barcha" if years_back is None else f"{years_back} yillik"
        await send_safe_html(
            callback.message,
            f"<b>{html.escape(code)}</b> ({period_lbl}) bo‘yicha hali yozuv yo‘q. Tekshirish uchun <code>/addtest</code> bosing.",
        )
        return

    avg_move = sum(r["move_pts"] for r in rows) / len(rows)
    avg_otkat = sum(r["otkat_pts"] for r in rows) / len(rows)
    max_move = max(r["move_pts"] for r in rows)
    up_cnt = sum(1 for r in rows if r["direction"] == "▲")
    dn_cnt = len(rows) - up_cnt
    otkat_pct = (avg_otkat / avg_move * 100.0) if avg_move > 0 else 0.0

    period_txt = "barcha tarix" if years_back is None else f"{years_back} yillik tarix"
    header_lines = [
        f"📜 <b>XAU/USD — {html.escape(code)} ({period_txt})</b>",
        f"• Holatlar: <b>{len(rows)} ta</b>",
        f"• O‘rtacha yurish: <b>{avg_move:.2f} pt</b> | Eng kuchli: <b>{max_move:.2f} pt</b>",
        f"• O‘rtacha otkat: <b>{avg_otkat:.2f} pt ({otkat_pct:.1f}%)</b>",
        f"• Yo‘nalish: <b>{up_cnt} ▲ / {dn_cnt} ▼</b>",
        "",
    ]

    items = []
    for idx, r in enumerate(rows[:15], start=1):
        items.append(
            f"{idx}. <b>{html.escape(str(r['event_date']))}</b> | Narx: <code>{r['price']:.2f}</code> | "
            f"Yurish {html.escape(str(r['direction']))}: <b>{r['move_pts']:.2f} pt</b> | Otkat: <b>{r['otkat_pts']:.2f} pt</b>"
        )

    await send_safe_html(callback.message, "\n".join(header_lines + items))


@dp.message(F.text == "🔮 Yangilik Taxmini (AI)")
async def forecast_menu(message: Message, state: FSMContext):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="CPI", callback_data="fc:CPI"),
                InlineKeyboardButton(text="CORE_CPI", callback_data="fc:CORE_CPI"),
                InlineKeyboardButton(text="NFP", callback_data="fc:NFP"),
            ],
            [
                InlineKeyboardButton(text="FOMC", callback_data="fc:FOMC"),
                InlineKeyboardButton(text="PPI", callback_data="fc:PPI"),
                InlineKeyboardButton(text="GDP", callback_data="fc:GDP"),
            ],
        ]
    )
    await state.set_state(ForecastState.waiting_code)
    await send_safe_html(message, "Qaysi yangilik bo‘yicha AI taxmin chiqaray?", reply_markup=kb)


@dp.callback_query(F.data.startswith("fc:"), ForecastState.waiting_code)
async def forecast_result(callback: CallbackQuery, state: FSMContext):
    code = callback.data.split(":")[1]
    await state.clear()
    await callback.answer()
    wait = await callback.message.answer(f"⏳ {html.escape(code)} bo‘yicha AI taxmin tayyorlanmoqda...")
    rows = await get_history(code, years_back=5, current_year=datetime.now(UZ_TZ).year)
    text = await forecast_event(code, rows)
    try:
        await wait.edit_text(text, parse_mode="HTML")
    except Exception:
        await wait.delete()
        await send_safe_html(callback.message, text)


@dp.message()
async def qa_handler(message: Message):
    if not message.text:
        return
    u = message.from_user
    if u:
        await register_user(u.id, u.full_name or "", u.username or "")
    wait = await message.answer("⏳ Javob tayyorlanmoqda...")
    rows = await get_history("CPI", years_back=3, current_year=datetime.now(UZ_TZ).year)
    ans = await ask_question(message.text.strip(), rows)
    try:
        await wait.edit_text(ans, parse_mode="HTML")
    except Exception:
        await wait.delete()
        await send_safe_html(message, ans)


# ================= 5 VA 3 DAQIQA OLDIN MONITOR =================
async def pre_news_monitor_loop():
    while True:
        try:
            now_uz = datetime.now(UZ_TZ)
            async with aiosqlite.connect(DB_NAME) as db:
                db.row_factory = aiosqlite.Row
                cursor = await db.execute(
                    "SELECT * FROM scheduled_news WHERE sent_5m = 0 OR sent_3m = 0"
                )
                rows = [dict(r) for r in await cursor.fetchall()]

            user_ids = await get_all_user_ids()
            for item in rows:
                try:
                    ev_dt = datetime.strptime(item["event_dt_uz"], "%Y-%m-%d %H:%M").replace(tzinfo=UZ_TZ)
                except Exception:
                    continue

                diff_sec = (ev_dt - now_uz).total_seconds()

                if 0 < diff_sec <= 180 and item.get("sent_3m") == 0:
                    msg = await build_pre_news_zone_message(
                        news_code=item["news_code"],
                        title=item["title"],
                        minutes_left=3,
                        forecast_val=item.get("forecast_val", ""),
                        previous_val=item.get("previous_val", ""),
                    )
                    for uid in user_ids:
                        await send_to_chat(uid, msg)
                        await asyncio.sleep(0.05)
                    async with aiosqlite.connect(DB_NAME) as db:
                        await db.execute(
                            "UPDATE scheduled_news SET sent_3m = 1, sent_5m = 1 WHERE id = ?",
                            (item["id"],),
                        )
                        await db.commit()

                elif 180 < diff_sec <= 300 and item.get("sent_5m") == 0:
                    msg = await build_pre_news_zone_message(
                        news_code=item["news_code"],
                        title=item["title"],
                        minutes_left=5,
                        forecast_val=item.get("forecast_val", ""),
                        previous_val=item.get("previous_val", ""),
                    )
                    for uid in user_ids:
                        await send_to_chat(uid, msg)
                        await asyncio.sleep(0.05)
                    async with aiosqlite.connect(DB_NAME) as db:
                        await db.execute(
                            "UPDATE scheduled_news SET sent_5m = 1 WHERE id = ?",
                            (item["id"],),
                        )
                        await db.commit()
        except Exception:
            pass
        await asyncio.sleep(20)


# ================= WEBHOOK & SERVER =================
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
    direction = str(payload.get("direction") or "▲")
    move_pts = float(payload.get("move_pts") or 0.0)
    otkat_pts = float(payload.get("otkat_pts") or 0.0)
    extra_info = str(payload.get("extra_info") or "")

    await add_event(
        news_code=news_code,
        event_date=event_date,
        year=year,
        price=price,
        direction=direction,
        move_pts=move_pts,
        otkat_pts=otkat_pts,
        extra_info=extra_info,
        created_at=now.strftime("%Y-%m-%d %H:%M"),
    )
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
    await start_web()
    asyncio.create_task(pre_news_monitor_loop())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
