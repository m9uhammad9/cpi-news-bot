import asyncio
import logging
import os
import sqlite3
from datetime import datetime

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from dotenv import load_dotenv
from google import genai

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
DB_PATH = os.getenv("DB_PATH", "market_events.db").strip()

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN muhit o'zgaruvchisi topilmadi!")

genai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

NEWS_TYPES = {
    "CPI": "📊 CPI (Infilyatsiya)",
    "NFP": "👥 NFP (Mehnat bozori)",
    "FOMC": "🏛 FOMC / Stavka",
    "PPI": "🎉 PPI",
    "CORE_CPI": "📈 Core CPI",
    "GDP": "🌍 GDP (YaIM)",
}

main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="📊 CPI (Infilyatsiya)"),
            KeyboardButton(text="👥 NFP (Mehnat bozori)"),
        ],
        [
            KeyboardButton(text="🏛 FOMC / Stavka"),
            KeyboardButton(text="🎉 PPI"),
        ],
        [
            KeyboardButton(text="📈 Core CPI"),
            KeyboardButton(text="🌍 GDP (YaIM)"),
        ],
        [
            KeyboardButton(text="🔮 Yangilik Taxmini (AI)"),
        ],
    ],
    resize_keyboard=True,
)


def years_keyboard(news_code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="1 yillik", callback_data=f"hist:{news_code}:1"),
                InlineKeyboardButton(text="2 yillik", callback_data=f"hist:{news_code}:2"),
            ],
            [
                InlineKeyboardButton(text="3 yillik", callback_data=f"hist:{news_code}:3"),
                InlineKeyboardButton(text="5 yillik", callback_data=f"hist:{news_code}:5"),
            ],
            [
                InlineKeyboardButton(text="📁 Barcha tarix", callback_data=f"hist:{news_code}:all"),
            ],
        ]
    )


def ai_news_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="CPI", callback_data="ai:CPI"),
                InlineKeyboardButton(text="NFP", callback_data="ai:NFP"),
                InlineKeyboardButton(text="FOMC", callback_data="ai:FOMC"),
            ],
            [
                InlineKeyboardButton(text="PPI", callback_data="ai:PPI"),
                InlineKeyboardButton(text="CORE_CPI", callback_data="ai:CORE_CPI"),
                InlineKeyboardButton(text="GDP", callback_data="ai:GDP"),
            ],
        ]
    )


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS market_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                news_code TEXT NOT NULL,
                event_date TEXT NOT NULL,
                actual_val TEXT NOT NULL,
                forecast_val TEXT NOT NULL,
                xau_move TEXT NOT NULL,
                notes TEXT DEFAULT ''
            )
            """
        )
        await db.commit()


async def add_test_record() -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO market_events (news_code, event_date, actual_val, forecast_val, xau_move, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("CPI", today, "2.7%", "2.6%", "+180 pips impuls, 40% otkat", "Test yozuv"),
        )
        await db.commit()
        return cursor.lastrowid


async def get_history(news_code: str, years_param: str):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        if years_param == "all":
            cursor = await db.execute(
                """
                SELECT event_date, actual_val, forecast_val, xau_move, notes
                FROM market_events
                WHERE news_code = ?
                ORDER BY event_date DESC, id DESC
                LIMIT 20
                """,
                (news_code,),
            )
        else:
            years_int = int(years_param)
            cutoff_year = datetime.now().year - years_int
            cutoff_date = f"{cutoff_year:04d}-01-01"
            cursor = await db.execute(
                """
                SELECT event_date, actual_val, forecast_val, xau_move, notes
                FROM market_events
                WHERE news_code = ? AND event_date >= ?
                ORDER BY event_date DESC, id DESC
                LIMIT 20
                """,
                (news_code, cutoff_date),
            )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def generate_ai_forecast(news_code: str) -> str:
    if not genai_client:
        return "⚠️ GEMINI_API_KEY sozlanmagan. Railway Variables bo'limiga kalitni kiriting."

    records = await get_history(news_code, "all")
    if records:
        history_text = "\n".join(
            [
                f"- Sana: {r['event_date']} | Fakt: {r['actual_val']} | Kutilma: {r['forecast_val']} | XAUUSD: {r['xau_move']} ({r['notes']})"
                for r in records
            ]
        )
    else:
        history_text = "Bazadagi tarixiy yozuvlar hozircha bo'sh."

    prompt = (
        f"Siz XAU/USD (Oltin) bozori bo'yicha tahlilchisiz. "
        f"{news_code} yangiligi uchun qisqa, tushunarli o'zbekcha tahlil va ehtimoliy ssenariylar bering.\n"
        f"Bazadagi ma'lumotlar:\n{history_text}\n\n"
        f"Javobda quyidagilarni yozing:\n"
        f"1. Bazadagi holat (yozuv bor yoki yo'qligi)\n"
        f"2. Yangilik kutilganidan yuqori/past chiqsa XAU/USD ssenariysi\n"
        f"3. Risk ogohlantirishi (bu moliyaviy maslahat emas)."
    )

    response = await asyncio.to_thread(
        genai_client.models.generate_content,
        model=GEMINI_MODEL,
        contents=prompt,
    )
    text = (getattr(response, "text", None) or "").strip()
    if not text:
        return "⚠️ AI bo'sh javob qaytardi. Qayta urinib ko'ring."
    return text


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Assalomu alaykum! XAU/USD yangiliklar tarixi va AI taxmin botiga xush kelibsiz.\n"
        "Kerakli yangilikni tanlang:",
        reply_markup=main_keyboard,
    )


@dp.message(Command("addtest"))
async def cmd_addtest(message: Message) -> None:
    row_id = await add_test_record()
    await message.answer(
        f"✅ Test yozuv qo'shildi (ID: {row_id}, Yangilik: CPI).\n"
        f"Endi <b>📊 CPI (Infilyatsiya)</b> → <b>📁 Barcha tarix</b> ni bosing.",
        parse_mode="HTML",
        reply_markup=main_keyboard,
    )


@dp.message(F.text == "🔮 Yangilik Taxmini (AI)")
async def menu_ai(message: Message) -> None:
    await message.answer(
        "Qaysi yangilik bo'yicha AI taxmin chiqaray?",
        reply_markup=ai_news_keyboard(),
    )


@dp.message(F.text.in_(NEWS_TYPES.values()))
async def menu_news_history(message: Message) -> None:
    matched_code = None
    for code, label in NEWS_TYPES.items():
        if label == message.text:
            matched_code = code
            break

    if not matched_code:
        return

    await message.answer(
        f"{NEWS_TYPES[matched_code]} bo'yicha <b>necha yillik tarixni</b> ko'rmoqchisiz?",
        parse_mode="HTML",
        reply_markup=years_keyboard(matched_code),
    )


@dp.callback_query(F.data.startswith("hist:"))
async def cb_history(callback: CallbackQuery) -> None:
    await callback.answer()
    _, news_code, years_param = callback.data.split(":", 2)
    label = NEWS_TYPES.get(news_code, news_code)
    period_text = "barcha" if years_param == "all" else f"{years_param} yillik"

    rows = await get_history(news_code, years_param)
    if not rows:
        await callback.message.answer(f"{news_code} ({period_text}) bo'yicha hali yozuv yo'q.")
        return

    lines = [f"📊 <b>{label}</b> ({period_text}) tarixi:\n"]
    for r in rows:
        lines.append(
            f"• <b>{r['event_date']}</b> — Fakt: <code>{r['actual_val']}</code> | "
            f"Kutilma: <code>{r['forecast_val']}</code> | XAU: <b>{r['xau_move']}</b>"
        )
    await callback.message.answer("\n".join(lines), parse_mode="HTML")


@dp.callback_query(F.data.startswith("ai:"))
async def cb_ai_forecast(callback: CallbackQuery) -> None:
    await callback.answer()
    _, news_code = callback.data.split(":", 1)
    status_msg = await callback.message.answer(
        f"⏳ {news_code} bo'yicha AI taxmin tayyorlanmoqda..."
    )
    try:
        forecast = await generate_ai_forecast(news_code)
        await status_msg.edit_text(forecast)
    except Exception as exc:
        logger.exception("AI forecast error: %s", exc)
        await status_msg.edit_text(f"⚠️ AI xatosi: {exc}")


@dp.message()
async def fallback_message(message: Message) -> None:
    await message.answer(
        "Pastdagi menyudan bo'limni tanlang yoki test uchun <code>/addtest</code> yuboring.",
        parse_mode="HTML",
        reply_markup=main_keyboard,
    )


async def main() -> None:
    await init_db()
    bot = Bot(token=BOT_TOKEN)
    await bot.delete_webhook(drop_pending_updates=False)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
