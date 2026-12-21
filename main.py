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
    BotCommand,
)
from dotenv import load_dotenv
from google import genai

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "9159356064:AAEVXETmMRvV0BkWjq9rUJoqjDgma1RODuY").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "my_tv_secret_2026").strip()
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
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id INTEGER PRIMARY KEY,
                signals_enabled INTEGER DEFAULT 1,
                updated_at TEXT NOT NULL
            )
            """
        )
        await db.commit()


async def get_signal_status(user_id: int) -> bool:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT signals_enabled FROM user_settings WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return True
        return bool(row[0])


async def set_signal_status(user_id: int, enabled: bool):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """
            INSERT INTO user_settings (user_id, signals_enabled, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                signals_enabled = excluded.signals_enabled,
                updated_at = excluded.updated_at
            """,
            (user_id, 1 if enabled else 0, now_str),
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
        [KeyboardButton(text="📡 Signal boshqaruvi"), KeyboardButton(text="📊 Makro Tarix")],
        [KeyboardButton(text="🔮 Yangilik Taxmini (AI)"), KeyboardButton(text="⚙️ Boshqa (Hisobot / Yordam)")],
    ],
    resize_keyboard=True,
)


def signal_control_kb(enabled: bool) -> InlineKeyboardMarkup:
    status_badge = "🟢 YONIQ" if enabled else "🔴 O‘CHIQ"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔵 Yoqish", callback_data="sig:on"),
                InlineKeyboardButton(text="🔴 O‘chirish", callback_data="sig:off"),
            ],
            [
                InlineKeyboardButton(text=f"📊 Holat: {status_badge}", callback_data="sig:status"),
            ],
            [
                InlineKeyboardButton(text="⬅️ Asosiy menyu", callback_data="nav:home"),
            ],
        ]
    )


def macro_news_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 CPI", callback_data="news:CPI"),
                InlineKeyboardButton(text="👥 NFP", callback_data="news:NFP"),
                InlineKeyboardButton(text="🏦 FOMC", callback_data="news:FOMC"),
            ],
            [
                InlineKeyboardButton(text="🏭 PPI", callback_data="news:PPI"),
                InlineKeyboardButton(text="📈 Core CPI", callback_data="news:CORE_CPI"),
                InlineKeyboardButton(text="🌍 GDP", callback_data="news:GDP"),
            ],
            [
                InlineKeyboardButton(text="⬅️ Asosiy menyu", callback_data="nav:home"),
            ],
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
            [
                InlineKeyboardButton(text="⬅️ Yangiliklar", callback_data="nav:macro"),
                InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="nav:home"),
            ],
        ]
    )


def forecast_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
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
            [
                InlineKeyboardButton(text="⬅️ Asosiy menyu", callback_data="nav:home"),
            ],
        ]
    )


def other_tools_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📄 Kunlik hisobot", callback_data="tool:report"),
                InlineKeyboardButton(text="🧪 Test yozuv (+CPI)", callback_data="tool:addtest"),
            ],
            [
                InlineKeyboardButton(text="❓ Yordam / Qo‘llanma", callback_data="tool:help"),
            ],
            [
                InlineKeyboardButton(text="⬅️ Asosiy menyu", callback_data="nav:home"),
            ],
        ]
    )


async def render_signal_panel(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    enabled = await get_signal_status(user_id)
    state_text = "🔵 YONIQ (signallar keladi)" if enabled else "🔴 O‘CHIQ (signallar to‘xtatilgan)"
    text = (
        "📡 <b>Signal boshqaruvi</b>\n\n"
        f"Joriy holat: <b>{state_text}</b>\n"
        "Pastdagi tugmalar orqali 1 bosishda yoqing yoki o‘chiring."
    )
    return text, signal_control_kb(enabled)


async def build_report_text(user_id: int) -> str:
    now_year = datetime.now().year
    enabled = await get_signal_status(user_id)
    status_lbl = "🔵 YONIQ" if enabled else "🔴 O‘CHIQ"
    lines = [
        "📄 <b>Kunlik hisobot (XAU/USD Makro)</b>",
        f"• Signal holati: <b>{status_lbl}</b>",
        "",
    ]
    for code, _ in NEWS_TYPES:
        rows = await get_history(code, years_back=1, current_year=now_year)
        if rows:
            avg_move = sum(r["move_pts"] for r in rows) / len(rows)
            lines.append(f"• <b>{code}</b>: {len(rows)} ta yozuv | o‘rtacha yurish {avg_move:.2f} pt")
        else:
            lines.append(f"• <b>{code}</b>: yozuv yo‘q")
    return "\n".join(lines)


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await send_safe_html(
        message,
        "Assalomu alaykum! <b>XAU/USD CPI & Makro Tarix Bot</b>iga xush kelibsiz.\n\n"
        "Endi <code>/</code> yozish shart emas — barcha bo‘limlar pastdagi menyu va ichki tugmalar ichida:\n"
        "• <b>📡 Signal boshqaruvi</b> → Yoqish / O‘chirish / Holat\n"
        "• <b>📊 Makro Tarix</b> → CPI, NFP, FOMC, PPI, Core CPI, GDP → yillar\n"
        "• <b>🔮 Yangilik Taxmini (AI)</b> → yangilik tanlash\n"
        "• <b>⚙️ Boshqa (Hisobot / Yordam)</b> → hisobot, test yozuv, yordam",
        reply_markup=main_menu,
    )


@dp.message(Command("stop"))
async def cmd_stop(message: Message):
    await set_signal_status(message.from_user.id, False)
    text, kb = await render_signal_panel(message.from_user.id)
    await send_safe_html(message, text, reply_markup=kb)


@dp.message(Command("report"))
async def cmd_report(message: Message):
    report = await build_report_text(message.from_user.id)
    await send_safe_html(message, report, reply_markup=other_tools_kb())


@dp.message(Command("help"))
async def cmd_help(message: Message):
    help_text = (
        "❓ <b>Yordam / Qo‘llanma</b>\n\n"
        "1. <b>📡 Signal boshqaruvi</b>: 🔵 Yoqish yoki 🔴 O‘chirish.\n"
        "2. <b>📊 Makro Tarix</b>: kerakli yangilikni tanlab 1/2/3/5 yillik yoki barcha tarixni ko‘ring.\n"
        "3. <b>🔮 Yangilik Taxmini (AI)</b>: tanlangan yangilik uchun stsenariylar.\n"
        "4. <b>⚙️ Boshqa</b>: kunlik hisobot, test yozuv qo‘shish va yordam."
    )
    await send_safe_html(message, help_text, reply_markup=other_tools_kb())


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
        "✅ <b>CPI</b> uchun 1 ta test yozuv qo‘shildi. <b>📊 Makro Tarix</b> ichidan tekshiring.",
        reply_markup=macro_news_kb(),
    )


@dp.message(F.text == "📡 Signal boshqaruvi")
async def menu_signals(message: Message, state: FSMContext):
    await state.clear()
    text, kb = await render_signal_panel(message.from_user.id)
    await send_safe_html(message, text, reply_markup=kb)


@dp.message(F.text == "📊 Makro Tarix")
async def menu_macro(message: Message, state: FSMContext):
    await state.clear()
    await send_safe_html(
        message,
        "📊 <b>Makro Tarix</b>\nQaysi yangilikni ko‘rmoqchisiz?",
        reply_markup=macro_news_kb(),
    )


@dp.message(F.text == "🔮 Yangilik Taxmini (AI)")
async def forecast_menu(message: Message, state: FSMContext):
    await state.set_state(ForecastState.waiting_code)
    await send_safe_html(
        message,
        "🔮 <b>Yangilik Taxmini (AI)</b>\nQaysi yangilik bo‘yicha AI taxmin chiqaray?",
        reply_markup=forecast_kb(),
    )


@dp.message(F.text == "⚙️ Boshqa (Hisobot / Yordam)")
async def menu_other(message: Message, state: FSMContext):
    await state.clear()
    await send_safe_html(
        message,
        "⚙️ <b>Boshqa amallar</b>\nKerakli bo‘limni tanlang:",
        reply_markup=other_tools_kb(),
    )


@dp.callback_query(F.data.startswith("nav:"))
async def cb_nav(callback: CallbackQuery, state: FSMContext):
    target = callback.data.split(":")[1]
    await callback.answer()
    if target == "home":
        await state.clear()
        try:
            await callback.message.edit_text(
                "🏠 <b>Asosiy menyu</b>\nPastdagi tugmalardan yoki bo‘limlardan birini tanlang.",
                parse_mode="HTML",
            )
        except Exception:
            await send_safe_html(callback.message, "🏠 <b>Asosiy menyu</b>", reply_markup=main_menu)
    elif target == "macro":
        await state.clear()
        try:
            await callback.message.edit_text(
                "📊 <b>Makro Tarix</b>\nQaysi yangilikni ko‘rmoqchisiz?",
                parse_mode="HTML",
                reply_markup=macro_news_kb(),
            )
        except Exception:
            await send_safe_html(callback.message, "📊 <b>Makro Tarix</b>", reply_markup=macro_news_kb())


@dp.callback_query(F.data.startswith("sig:"))
async def cb_signals(callback: CallbackQuery):
    action = callback.data.split(":")[1]
    user_id = callback.from_user.id

    if action == "on":
        await set_signal_status(user_id, True)
        await callback.answer("🔵 Signallar yoqildi")
    elif action == "off":
        await set_signal_status(user_id, False)
        await callback.answer("🔴 Signallar o‘chirildi")
    else:
        await callback.answer("Holat yangilandi")

    text, kb = await render_signal_panel(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        await send_safe_html(callback.message, text, reply_markup=kb)


@dp.callback_query(F.data.startswith("news:"))
async def cb_news_select(callback: CallbackQuery):
    code = callback.data.split(":")[1]
    label = dict(NEWS_TYPES).get(code, code)
    await callback.answer()
    text = f"<b>{html.escape(label)}</b> bo‘yicha <b>necha yillik tarixni</b> ko‘rmoqchisiz?"
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=years_kb(code))
    except Exception:
        await send_safe_html(callback.message, text, reply_markup=years_kb(code))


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
            f"<b>{html.escape(code)}</b> ({period_lbl}) bo‘yicha hali yozuv yo‘q. "
            "<b>⚙️ Boshqa</b> → <b>🧪 Test yozuv (+CPI)</b> orqali tekshirishingiz mumkin.",
            reply_markup=years_kb(code),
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

    await send_safe_html(callback.message, header + "\n".join(items), reply_markup=years_kb(code))


@dp.callback_query(F.data.startswith("fc:"))
async def forecast_result(callback: CallbackQuery, state: FSMContext):
    code = callback.data.split(":")[1]
    await state.clear()
    await callback.answer()
    wait = await callback.message.answer(f"⏳ {html.escape(code)} bo‘yicha AI taxmin tayyorlanmoqda...")
    rows = await get_history(code, years_back=5, current_year=datetime.now().year)
    text = await forecast_event(code, rows)
    try:
        await wait.edit_text(text, parse_mode="HTML", reply_markup=forecast_kb())
    except Exception:
        await wait.delete()
        await send_safe_html(callback.message, text, reply_markup=forecast_kb())


@dp.callback_query(F.data.startswith("tool:"))
async def cb_tools(callback: CallbackQuery):
    tool = callback.data.split(":")[1]
    await callback.answer()
    if tool == "report":
        report = await build_report_text(callback.from_user.id)
        await send_safe_html(callback.message, report, reply_markup=other_tools_kb())
    elif tool == "addtest":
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
            callback.message,
            "✅ <b>CPI</b> uchun 1 ta test yozuv qo‘shildi. <b>📊 Makro Tarix</b> ichidan tekshiring.",
            reply_markup=macro_news_kb(),
        )
    elif tool == "help":
        help_text = (
            "❓ <b>Yordam / Qo‘llanma</b>\n\n"
            "1. <b>📡 Signal boshqaruvi</b>: 🔵 Yoqish yoki 🔴 O‘chirish.\n"
            "2. <b>📊 Makro Tarix</b>: yangilik → yil (1/2/3/5/barcha).\n"
            "3. <b>🔮 Yangilik Taxmini (AI)</b>: yangilik tanlash.\n"
            "4. <b>⚙️ Boshqa</b>: hisobot, test yozuv, yordam."
        )
        await send_safe_html(callback.message, help_text, reply_markup=other_tools_kb())


@dp.message()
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


async def start_web():
    app = web.Application()
    app.router.add_get("/health", health_check)
    app.router.add_post("/webhook/tv", tv_webhook)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()


async def setup_bot_commands():
    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Asosiy menyu"),
                BotCommand(command="report", description="Kunlik hisobot"),
                BotCommand(command="stop", description="Signallarni o‘chirish"),
                BotCommand(command="help", description="Yordam"),
            ]
        )
    except Exception:
        pass


async def main():
    await init_db()
    await setup_bot_commands()
    await start_web()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
