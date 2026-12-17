import asyncio
import html
import os
import re
from datetime import datetime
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

import signals_module as sm

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
PORT = int(os.getenv("PORT", "8080"))
DB_NAME = os.getenv("DB_PATH", "cpi_xauusd.db")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

NEWS_TYPES = [
    ("CPI", "📊 CPI (Infilyatsiya)"),
    ("NFP", "👥 NFP (Mehnat bozori)"),
    ("FOMC", "🏦 FOMC / Stavka"),
    ("PPI", "🏭 PPI"),
    ("CORE_CPI", "📈 Core CPI"),
    ("GDP", "🌍 GDP (YaIM)"),
]

if not BOT_TOKEN or not WEBHOOK_SECRET:
    raise SystemExit("BOT_TOKEN va WEBHOOK_SECRET Railway Variables ichida bo'lishi shart.")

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


async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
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
                LIMIT 30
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
                LIMIT 30
                """,
                (news_code.upper(), min_year),
            )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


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


async def gemini_ask(prompt: str) -> str:
    """Signal moduli uchun: xom matn qaytaradi (HTML ishlov yo'q)."""
    client = _ai_client()
    if not client:
        return ""
    try:
        resp = await asyncio.to_thread(
            client.models.generate_content, model=GEMINI_MODEL, contents=prompt
        )
        return (resp.text or "").strip()
    except Exception:
        return ""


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


class ForecastState(StatesGroup):
    waiting_code = State()


main_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 CPI (Infilyatsiya)"), KeyboardButton(text="👥 NFP (Mehnat bozori)")],
        [KeyboardButton(text="🏦 FOMC / Stavka"), KeyboardButton(text="🏭 PPI")],
        [KeyboardButton(text="📈 Core CPI"), KeyboardButton(text="🌍 GDP (YaIM)")],
        [KeyboardButton(text="🔮 Yangilik Taxmini (AI)")],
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
            [
                InlineKeyboardButton(text="🗂 Barcha tarix", callback_data=f"yrs:{code}:all"),
            ],
        ]
    )


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await sm.register_user(message.from_user.id)
    await send_safe_html(
        message,
        "Assalomu alaykum! <b>XAU/USD CPI & Makro Tarix Bot</b>iga xush kelibsiz.\n\n"
        "• Menyudan <b>CPI</b> yoki boshqa yangilikni tanlang.\n"
        "• Test yozuv qo‘shish uchun: <code>/addtest</code>\n"
        "• <b>🔮 Yangilik Taxmini (AI)</b> ni bosing yoki savol yozing.",
        reply_markup=main_menu,
    )


@dp.message(Command("addtest"))
async def cmd_addtest(message: Message):
    now = datetime.now()
    await add_event(
        news_code="CPI",
        event_date=now.strftime("%Y-%m-%d"),
        year=now.year,
        price=2685.50,
        direction="▲",
        move_pts=24.0,
        otkat_pts=9.5,
        extra_info="Test yozuv",
        created_at=now.strftime("%Y-%m-%d %H:%M"),
    )
    await send_safe_html(
        message,
        "✅ <b>CPI</b> uchun 1 ta test yozuv qo‘shildi. <b>📊 CPI (Infilyatsiya)</b> ni bosib tekshiring.",
    )


@dp.message(F.text.in_([label for _, label in NEWS_TYPES]))
async def choose_news(message: Message):
    code_map = {label: code for code, label in NEWS_TYPES}
    code = code_map[message.text]
    await send_safe_html(
        message,
        f"<b>{html.escape(message.text)}</b> bo‘yicha <b>necha yillik tarixni</b> ko‘rmoqchisiz?",
        reply_markup=years_kb(code),
    )


@dp.callback_query(F.data.startswith("yrs:"))
async def send_history(callback: CallbackQuery):
    _, code, yrs = callback.data.split(":")
    now_year = datetime.now().year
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
    header = (
        f"📜 <b>XAU/USD — {html.escape(code)} ({period_txt})</b>\n"
        f"• Holatlar: <b>{len(rows)} ta</b>\n"
        f"• O‘rtacha yurish: <b>{avg_move:.2f} pt</b> | Eng kuchli: <b>{max_move:.2f} pt</b>\n"
        f"• O‘rtacha otkat: <b>{avg_otkat:.2f} pt ({otkat_pct:.1f}%)</b>\n"
        f"• Yo‘nalish: <b>{up_cnt} ▲ / {dn_cnt} ▼</b>\n\n"
    )

    items = []
    for idx, r in enumerate(rows[:15], start=1):
        items.append(
            f"{idx}. <b>{html.escape(str(r['event_date']))}</b> | Narx: <code>{r['price']:.2f}</code> | "
            f"Yurish {html.escape(str(r['direction']))}: <b>{r['move_pts']:.2f} pt</b> | Otkat: <b>{r['otkat_pts']:.2f} pt</b>"
        )

    await send_safe_html(callback.message, header + "\n".join(items))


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
    await send_safe_html(message, "Qaysi yangilik bo‘yicha AI taxmin chiqaray?", reply_markup=kb)


@dp.callback_query(F.data.startswith("fc:"), ForecastState.waiting_code)
async def forecast_result(callback: CallbackQuery, state: FSMContext):
    code = callback.data.split(":")[1]
    await state.clear()
    await callback.answer()
    wait = await callback.message.answer(f"⏳ {html.escape(code)} bo‘yicha AI taxmin tayyorlanmoqda...")
    rows = await get_history(code, years_back=5, current_year=datetime.now().year)
    text = await forecast_event(code, rows)
    try:
        await wait.edit_text(text, parse_mode="HTML")
    except Exception:
        await wait.delete()
        await send_safe_html(callback.message, text)


@dp.message(F.text & ~F.text.startswith("/"))
async def qa_handler(message: Message):
    if not message.text:
        return
    wait = await message.answer("⏳ Javob tayyorlanmoqda...")
    rows = await get_history("CPI", years_back=3, current_year=datetime.now().year)
    ans = await ask_question(message.text.strip(), rows)
    try:
        await wait.edit_text(ans, parse_mode="HTML")
    except Exception:
        await wait.delete()
        await send_safe_html(message, ans)


async def health_check(request: web.Request):
    return web.json_response({"ok": True, "status": "running"})


async def tv_webhook(request: web.Request):
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)

    if payload.get("secret") != WEBHOOK_SECRET:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)

    now = datetime.now()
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


async def price_webhook(request: web.Request):
    """TradingView: {"secret": "...", "price": {{close}}}"""
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if payload.get("secret") != WEBHOOK_SECRET:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    try:
        price = float(payload.get("price"))
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "error": "bad price"}, status=400)
    await sm.update_price(bot, price)
    return web.json_response({"ok": True})


async def start_web():
    app = web.Application()
    app.router.add_get("/health", health_check)
    app.router.add_post("/webhook/tv", tv_webhook)
    app.router.add_post("/webhook/price", price_webhook)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()


async def main():
    await init_db()
    await sm.setup(bot, dp, gemini_ask)
    await start_web()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
