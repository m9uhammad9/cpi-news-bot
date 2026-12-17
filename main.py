import asyncio
import csv
import html
import io
import logging
import os
import re
from datetime import datetime

import aiosqlite
from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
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

import billing
import history_pdf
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
NEWS_LABELS = dict(NEWS_TYPES)

BTN_NEWS = "📰 Yangiliklar tarixi"
BTN_FORECAST = "🔮 Yangilik taxmini"
BTN_GOLD = "🥇 Gold signal"
BTN_TARIFF = "💎 Tariflar / Obuna"

if not BOT_TOKEN or not WEBHOOK_SECRET:
    raise SystemExit("BOT_TOKEN va WEBHOOK_SECRET Railway Variables ichida bo'lishi shart.")

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


class TrackUsers(BaseMiddleware):
    """Botga yozgan har bir foydalanuvchini avtomatik bazaga yozadi (statistika uchun)."""

    async def __call__(self, handler, event, data):
        u = data.get("event_from_user")
        if u and not u.is_bot:
            try:
                await sm.register_user(u.id)
            except Exception:
                logging.exception("register_user")
        return await handler(event, data)


dp.update.outer_middleware(TrackUsers())


# ------------------------------------------------------------------ yordamchilar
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


# ------------------------------------------------------------------ baza (tarix)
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


async def get_history(news_code: str, years_back: int | None, current_year: int, limit: int = 30):
    """Faqat haqiqiy yozuvlar (test yozuvlar chiqarib tashlanadi)."""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        if years_back is None:
            cursor = await db.execute(
                """
                SELECT * FROM cpi_events
                WHERE news_code = ? AND extra_info != 'Test yozuv'
                ORDER BY event_date DESC, id DESC
                LIMIT ?
                """,
                (news_code.upper(), limit),
            )
        else:
            min_year = current_year - years_back + 1
            cursor = await db.execute(
                """
                SELECT * FROM cpi_events
                WHERE news_code = ? AND year >= ? AND extra_info != 'Test yozuv'
                ORDER BY event_date DESC, id DESC
                LIMIT ?
                """,
                (news_code.upper(), min_year, limit),
            )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


# ------------------------------------------------------------------ AI
def _ai_client():
    if not GEMINI_API_KEY:
        return None
    return genai.Client(api_key=GEMINI_API_KEY)


async def gemini_ask(prompt: str) -> str:
    """Xom matn qaytaradi (xatoda bo'sh satr). Xato sababi gemini_ask.last_error da (/diag ko'rsatadi)."""
    client = _ai_client()
    if not client:
        gemini_ask.last_error = "GEMINI_API_KEY kiritilmagan"
        return ""
    try:
        resp = await asyncio.to_thread(
            client.models.generate_content, model=GEMINI_MODEL, contents=prompt
        )
        text = (resp.text or "").strip()
        gemini_ask.last_error = None if text else "bo'sh javob"
        return text
    except Exception as e:
        logging.exception("Gemini xatosi")
        gemini_ask.last_error = f"{type(e).__name__}: {str(e)[:200]}"
        return ""


gemini_ask.last_error = None


async def _run_gemini(prompt: str) -> str:
    client = _ai_client()
    if not client:
        return "⚠️ Railway Variables bo‘limiga to‘liq <code>GEMINI_API_KEY</code> qo‘shilmagan."
    raw = await gemini_ask(prompt)
    if not raw:
        return "⚠️ AI javob bermadi. Birozdan keyin urinib ko‘ring."
    return to_safe_html(raw)


async def forecast_event(news_code: str, rows: list[dict]) -> str:
    """Aniq BUY / SELL yo'nalishi bilan taxmin."""
    summary = "\n".join(
        f"- {r['event_date']} | Narx: {r['price']} | Yurish {r['direction']}: {r['move_pts']} pt | Otkat: {r['otkat_pts']} pt"
        for r in rows[:15]
    ) or "Bazadagi tarix hali kam."

    prompt = (
        "Siz XAU/USD (Oltin) makro tahlilchisiz. Javobni o‘zbek tilida, qisqa yozing. "
        "Yulduzcha (**) va hashtag (#) ishlatmang.\n"
        f"Yangilik: {news_code}\nTarixiy ma'lumotlar:\n{summary}\n\n"
        f"Kelayotgan {news_code} chiqqanda oltin qaysi tomonga yurishini ayting. "
        "Faqat 'qulaydi' deb qolmang, aniq yo‘nalish bering. "
        "Banklar news oldidan va paytida likvidlik yig‘ish uchun avval soxta harakat (fake move, stop-hunt) "
        "qilishi mumkinligini tanqidiy hisobga oling.\n"
        "Javob formati (aynan shu tartibda):\n"
        "YO'NALISH: BUY yoki SELL yoki NOANIQ\n"
        "ASOS: 2-3 gap, tarixiy ma'lumotga tayanib\n"
        "MANIPULYATSIYA XAVFI: 1-2 gap\n"
        "Oxirida: 'Bu moliyaviy maslahat emas, faqat tahliliy ehtimol.'"
    )
    raw = await gemini_ask(prompt)
    if not raw:
        if not GEMINI_API_KEY:
            return "⚠️ Railway Variables bo‘limiga <code>GEMINI_API_KEY</code> qo‘shilmagan."
        return "⚠️ AI javob bermadi. Birozdan keyin urinib ko‘ring."

    m = re.search(r"YO.{0,2}NALISH\s*:\s*\**\s*(BUY|SELL|NOANIQ)", raw.upper())
    side = m.group(1) if m else None
    if side == "BUY":
        head = "🟢 Kutilayotgan yo‘nalish: <b>BUY</b> (oltin ko‘tariladi)"
    elif side == "SELL":
        head = "🔴 Kutilayotgan yo‘nalish: <b>SELL</b> (oltin tushadi)"
    else:
        head = "⚪️ Aniq yo‘nalish yo‘q — <b>kutish</b> tavsiya etiladi"
    body = "\n".join(
        ln for ln in raw.splitlines() if not re.match(r"\s*\**\s*YO.{0,2}NALISH", ln, re.I)
    )
    return (
        f"📌 <b>{html.escape(NEWS_LABELS.get(news_code, news_code))}</b>\n{head}\n\n"
        f"{to_safe_html(body)}\n\n"
        "🔔 Yangilikdan oldin eslatma olish uchun pastdagi tugmani bosing.\n"
        "🥇 Aniq kirish, SL va TP — Gold signal bo‘limida."
    )


async def ask_question(question: str, rows: list[dict]) -> str:
    summary = "\n".join(
        f"- [{r['news_code']}] {r['event_date']} | Narx: {r['price']} | Yurish {r['direction']}: {r['move_pts']} pt | Otkat: {r['otkat_pts']} pt"
        for r in rows[:12]
    ) or "Hozircha bazada tarixiy yozuvlar yo‘q."

    prompt = (
        "Siz XAU/USD va makro yangiliklar (CPI, NFP, FOMC, PPI, CORE_CPI, GDP) bo‘yicha yordamchisiz. "
        "Javobni o‘zbek tilida, yulduzcha (**) ishlatmasdan yozing.\n"
        f"Oxirgi tarixiy yozuvlar:\n{summary}\n\n"
        f"Foydalanuvchi savoli: {question}\n"
        "Qisqa, aniq va foydali javob bering. Oxirida qisqa risk eslatmasi bering."
    )
    return await _run_gemini(prompt)


# ------------------------------------------------------------------ klaviaturalar
main_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_NEWS), KeyboardButton(text=BTN_FORECAST)],
        [KeyboardButton(text=BTN_GOLD), KeyboardButton(text=BTN_TARIFF)],
    ],
    resize_keyboard=True,
)


def news_kb(prefix: str) -> InlineKeyboardMarkup:
    """prefix: 'news' (tarix) yoki 'fc' (taxmin)."""
    btns = [InlineKeyboardButton(text=label, callback_data=f"{prefix}:{code}") for code, label in NEWS_TYPES]
    return InlineKeyboardMarkup(inline_keyboard=[btns[i : i + 2] for i in range(0, len(btns), 2)])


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
            [InlineKeyboardButton(text="🗂 Barcha tarix", callback_data=f"yrs:{code}:all")],
        ]
    )


def rem_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔔 Yangilikdan oldin eslatilsin", callback_data="rem:toggle")]]
    )


# ------------------------------------------------------------------ /start va menyu
@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await sm.register_user(message.from_user.id)
    await send_safe_html(
        message,
        "Assalomu alaykum! <b>XAU/USD Makro Tarix & Gold Signal Bot</b>iga xush kelibsiz.\n\n"
        "📰 <b>Yangiliklar tarixi</b> — CPI, NFP, FOMC va boshqalar bo‘yicha oltin harakati\n"
        "🔮 <b>Yangilik taxmini</b> — BUY yoki SELL yo‘nalishi va eslatma\n"
        "🥇 <b>Gold signal</b> — news oldidan aniq signal (obuna)\n"
        "💎 <b>Tariflar</b> — Start, Pro, VIP",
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
    await send_safe_html(message, "✅ <b>CPI</b> uchun 1 ta test yozuv qo‘shildi.")


# --- 📰 Yangiliklar tarixi (hamma news bitta tugmada)
@dp.message(F.text == BTN_NEWS)
async def menu_news(message: Message, state: FSMContext):
    await state.clear()
    await send_safe_html(message, "📰 Qaysi yangilik tarixi kerak?", reply_markup=news_kb("news"))


@dp.callback_query(F.data.startswith("news:"))
async def pick_news(callback: CallbackQuery):
    code = callback.data.split(":")[1]
    await callback.answer()
    await send_safe_html(
        callback.message,
        f"<b>{html.escape(NEWS_LABELS.get(code, code))}</b> bo‘yicha <b>necha yillik tarixni</b> ko‘rmoqchisiz?",
        reply_markup=years_kb(code),
    )


@dp.callback_query(F.data.startswith("yrs:"))
async def send_history(callback: CallbackQuery):
    _, code, yrs = callback.data.split(":")
    now_year = datetime.now().year
    years_back = None if yrs == "all" else int(yrs)
    rows = await get_history(code, years_back=years_back, current_year=now_year, limit=1000)
    await callback.answer()

    if not rows:
        period_lbl = "barcha" if years_back is None else f"{years_back} yillik"
        await send_safe_html(
            callback.message,
            f"<b>{html.escape(code)}</b> ({period_lbl}) bo‘yicha hali tarix yo‘q.\n\n"
            "Bot endi har bir muhim news'dan keyin narx harakatini (yurish va otkat) avtomatik yozib boradi, "
            "tarix vaqt o‘tishi bilan to‘planadi.",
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
        f"• O‘rtacha yurish: <b>{avg_move:.2f} pt ({avg_move * 10:.0f} pips)</b> | "
        f"Eng kuchli: <b>{max_move:.2f} pt ({max_move * 10:.0f} pips)</b>\n"
        f"• O‘rtacha otkat: <b>{avg_otkat:.2f} pt ({avg_otkat * 10:.0f} pips, {otkat_pct:.1f}%)</b>\n"
        f"• Yo‘nalish: <b>{up_cnt} ▲ / {dn_cnt} ▼</b>\n\n"
    )

    items = []
    for idx, r in enumerate(rows[:15], start=1):
        items.append(
            f"{idx}. <b>{html.escape(str(r['event_date']))}</b> | Narx (news paytida): <code>{r['price']:.2f}</code> | "
            f"Yurish {html.escape(str(r['direction']))}: <b>{r['move_pts']:.2f} pt ({r['move_pts'] * 10:.0f} pips)</b> | "
            f"Otkat: <b>{r['otkat_pts']:.2f} pt ({r['otkat_pts'] * 10:.0f} pips)</b>"
        )

    pdf_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="📄 PDF yuklab olish", callback_data=f"pdf:{code}:{yrs}")]]
    )
    await send_safe_html(
        callback.message,
        header + "\n".join(items) + "\n\n<i>1 pt = $1 = 10 pips. Oxirgi 15 ta ko‘rsatilgan, to‘liq ro‘yxat PDF da.</i>",
        reply_markup=pdf_kb,
    )


@dp.callback_query(F.data.startswith("pdf:"))
async def send_pdf(callback: CallbackQuery):
    _, code, yrs = callback.data.split(":")
    years_back = None if yrs == "all" else int(yrs)
    await callback.answer("PDF tayyorlanmoqda...")
    rows = await get_history(code, years_back=years_back, current_year=datetime.now().year, limit=1000)
    if not rows:
        return await send_safe_html(callback.message, "Bu davr uchun hali tarix yo‘q, PDF yaratilmadi.")
    period = "barcha tarix" if years_back is None else f"{years_back} yillik"
    pdf = await asyncio.to_thread(history_pdf.build_history_pdf, code, period, rows)
    await callback.message.answer_document(
        BufferedInputFile(pdf, filename=f"XAUUSD_{code}_{yrs}.pdf"),
        caption=f"📄 XAU/USD {NEWS_LABELS.get(code, code)} — {period} ({len(rows)} ta holat)",
    )


# --- 🔮 Yangilik taxmini (BUY / SELL) + eslatma tugmasi
@dp.message(F.text == BTN_FORECAST)
async def menu_forecast(message: Message, state: FSMContext):
    await state.clear()
    await send_safe_html(message, "🔮 Qaysi yangilik bo‘yicha BUY/SELL taxmini kerak?", reply_markup=news_kb("fc"))


@dp.callback_query(F.data.startswith("fc:"))
async def forecast_result(callback: CallbackQuery):
    code = callback.data.split(":")[1]
    await callback.answer()
    wait = await callback.message.answer(f"⏳ {html.escape(code)} bo‘yicha taxmin tayyorlanmoqda...")
    rows = await get_history(code, years_back=5, current_year=datetime.now().year)
    text = await forecast_event(code, rows)
    try:
        await wait.edit_text(text, parse_mode="HTML", reply_markup=rem_kb())
    except Exception:
        await wait.delete()
        await send_safe_html(callback.message, text, reply_markup=rem_kb())


@dp.callback_query(F.data == "rem:toggle")
async def toggle_rem(callback: CallbackQuery):
    on = await sm.toggle_reminder(callback.from_user.id)
    await callback.answer(
        "🔔 Eslatma yoqildi: har bir yangilikdan 5 daqiqa oldin xabar olasiz."
        if on
        else "🔕 Eslatma o‘chirildi.",
        show_alert=True,
    )


# --- 🥇 Gold signal
async def gold_screen(uid: int):
    sub = await billing.get_sub(uid)
    nxt = await sm.next_event()
    parts = ["🥇 <b>Gold (XAU/USD) signallari</b>\n"]
    if nxt:
        name, ts = nxt
        left = max(0, int((ts - datetime.utcnow()).total_seconds() // 60))
        parts.append(
            f"⏰ Keyingi news: <b>{html.escape(name)}</b> — {ts:%Y-%m-%d %H:%M} UTC "
            f"(≈ {left // 60} soat {left % 60} daq)"
        )
    else:
        parts.append("⏰ Hozircha rejalashtirilgan news yo‘q.")
    parts.append("")
    parts.append(html.escape(await sm.build_report(include_users=False)))
    if sub:
        plan = billing.PLANS.get(sub["plan"], {}).get("name", sub["plan"])
        parts.append(
            f"\n✅ Obuna: <b>{plan}</b>, {billing.expiry_text(sub)}.\n"
            f"Yo'nalish news'dan {sm.BIAS_MIN} daqiqa oldin, kirish/SL/TP esa chiqqandan keyin narx tasdiqlasa shu bot ichiga keladi."
        )
        return "\n".join(parts), rem_kb()
    parts.append("\n🔒 Aniq signallar (kirish, SL, TP) faqat obunachilarga yuboriladi.\n")
    parts.append(billing.tariffs_text())
    return "\n".join(parts), billing.tariffs_kb()


@dp.message(F.text == BTN_GOLD)
async def menu_gold(message: Message, state: FSMContext):
    await state.clear()
    text, kb = await gold_screen(message.from_user.id)
    await send_safe_html(message, text, reply_markup=kb)


# --- 💎 Tariflar / Obuna
@dp.message(F.text == BTN_TARIFF)
@dp.message(Command("tariflar"))
async def menu_tariff(message: Message, state: FSMContext):
    await state.clear()
    sub = await billing.get_sub(message.from_user.id)
    head = ""
    if sub:
        plan = billing.PLANS.get(sub["plan"], {}).get("name", sub["plan"])
        head = f"✅ Faol obuna: <b>{plan}</b>, {billing.expiry_text(sub)}.\n\n"
    await send_safe_html(message, head + billing.tariffs_text(), reply_markup=billing.tariffs_kb())


# --- erkin savol (faqat hech qanday holatda bo'lmaganda)
@dp.message(StateFilter(None), F.text & ~F.text.startswith("/"))
async def qa_handler(message: Message):
    wait = await message.answer("⏳ Javob tayyorlanmoqda...")
    rows = await get_history("CPI", years_back=3, current_year=datetime.now().year)
    ans = await ask_question(message.text.strip(), rows)
    try:
        await wait.edit_text(ans, parse_mode="HTML")
    except Exception:
        await wait.delete()
        await send_safe_html(message, ans)


# ------------------------------------------------------------------ admin: diagnostika va tarix import
@dp.message(Command("diag"))
async def cmd_diag(message: Message):
    if message.from_user.id not in sm.ADMIN_IDS:
        return
    async with aiosqlite.connect(DB_NAME) as db:
        n = (await (await db.execute("SELECT COUNT(*) FROM cpi_events")).fetchone())[0]
    txt = await sm.diag_lines()
    txt += (f"\n👑 Admin ID lar: {sorted(sm.ADMIN_IDS)}\n📜 Tarix yozuvlari: {n} ta\n🤖 Model: {GEMINI_MODEL}\n"
            f"🗄 Bazalar: {DB_NAME} | {sm.DB} | {billing.DB}\n"
            "(Railway'da bu yo'llar Volume ichida bo'lmasa, har deployda ma'lumot o'chadi.)")
    await message.answer(txt)


@dp.message(F.document, F.caption.startswith("/import"))
async def import_csv(message: Message):
    """Admin: CSV faylni /import izohi bilan yuboring. Ustunlar: news_code,event_date,price,direction,move_pts,otkat_pts"""
    if message.from_user.id not in sm.ADMIN_IDS:
        return
    if (message.document.file_size or 0) > 1_000_000:
        return await message.answer("Fayl 1 MB dan katta.")
    buf = io.BytesIO()
    await bot.download(message.document, destination=buf)
    text = buf.getvalue().decode("utf-8-sig", errors="replace")
    added = skipped = 0
    for i, raw in enumerate(csv.DictReader(io.StringIO(text))):
        if i >= 5000:
            break
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        code = row.get("news_code", "").upper()
        try:
            if code not in NEWS_LABELS:
                raise ValueError
            date = row["event_date"]
            year = int(date[:4])
            price = float(row.get("price") or 0)
            move = float(row["move_pts"])
            otkat = float(row.get("otkat_pts") or 0)
        except Exception:
            skipped += 1
            continue
        async with aiosqlite.connect(DB_NAME) as db:
            exists = await (await db.execute(
                "SELECT 1 FROM cpi_events WHERE news_code=? AND event_date=?", (code, date))).fetchone()
        if exists:
            skipped += 1
            continue
        d = row.get("direction", "").lower()
        await add_event(
            news_code=code, event_date=date, year=year, price=price,
            direction="▲" if d in ("▲", "up", "buy", "+", "1") else "▼",
            move_pts=move, otkat_pts=otkat, extra_info="import",
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M"))
        added += 1
    await message.answer(f"✅ Import tugadi: {added} ta qo'shildi, {skipped} ta o'tkazib yuborildi.")


@dp.message(Command("import"))
async def import_help(message: Message):
    if message.from_user.id not in sm.ADMIN_IDS:
        return
    await message.answer(
        "Tarixni CSV orqali yuklash: faylni yuboring va izohiga /import yozing.\n\n"
        "Ustunlar (birinchi qator sarlavha):\n"
        "news_code,event_date,price,direction,move_pts,otkat_pts\n"
        "CPI,2025-12-10,2680.5,up,24.5,9.0\n\n"
        "news_code: CPI, NFP, FOMC, PPI, CORE_CPI, GDP. direction: up yoki down. "
        "Faqat haqiqiy o'lchangan ma'lumotni yuklang.")


# ------------------------------------------------------------------ webhooklar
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
    await sm.setup(bot, dp, gemini_ask, record_history=add_event)  # signal moduli + billing router + scheduler
    await start_web()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
