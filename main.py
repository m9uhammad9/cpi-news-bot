import asyncio
import csv
import io
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import aiohttp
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

# FRED rasmiy ochiq CSV seriyalari (kalitsiz ishlaydi)
FRED_SERIES = {
    "CPI": ("CPIAUCSL", "yoy"),       # Consumer Price Index (YoY %)
    "CORE_CPI": ("CPILFESL", "yoy"),  # Core CPI (YoY %)
    "NFP": ("PAYEMS", "diff"),        # Nonfarm Payrolls (ming kishi o'zgarishi)
    "FOMC": ("DFEDTARU", "level"),    # Fed Funds Upper Target Rate (%)
    "PPI": ("PPIACO", "yoy"),         # Producer Price Index (YoY %)
    "GDP": ("A191RL1Q225SBEA", "level"),  # Real GDP Growth (%)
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
            KeyboardButton(text="🔄 Bazani Yangilash"),
        ],
    ],
    resize_keyboard=True,
)


def years_keyboard(news_code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="1 yillik (12 ta)", callback_data=f"hist:{news_code}:1"),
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
                prev_val TEXT NOT NULL,
                start_price REAL DEFAULT 0,
                high_price REAL DEFAULT 0,
                low_price REAL DEFAULT 0,
                close_price REAL DEFAULT 0,
                direction TEXT DEFAULT '',
                pips_move REAL DEFAULT 0,
                otkat_pct REAL DEFAULT 0,
                UNIQUE(news_code, event_date)
            )
            """
        )
        await db.commit()


async def fetch_gold_daily_bars(session: aiohttp.ClientSession) -> dict[str, dict]:
    """Yahoo Finance orqali XAU/USD (GC=F) kunlik narxlarini yuklaydi."""
    url = "https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=6y&interval=1d"
    headers = {"User-Agent": "Mozilla/5.0"}
    bars: dict[str, dict] = {}
    try:
        async with session.get(url, headers=headers, timeout=25) as resp:
            if resp.status != 200:
                logger.warning("Yahoo Finance status: %s", resp.status)
                return bars
            data = await resp.json()
            result = data["chart"]["result"][0]
            timestamps = result.get("timestamp", [])
            quote = result["indicators"]["quote"][0]
            opens = quote.get("open", [])
            highs = quote.get("high", [])
            lows = quote.get("low", [])
            closes = quote.get("close", [])

            for ts, o, h, l, c in zip(timestamps, opens, highs, lows, closes):
                if None in (o, h, l, c):
                    continue
                dt_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                bars[dt_str] = {
                    "open": round(float(o), 2),
                    "high": round(float(h), 2),
                    "low": round(float(l), 2),
                    "close": round(float(c), 2),
                }
    except Exception as exc:
        logger.exception("Gold narxlarini yuklashda xato: %s", exc)
    return bars


def find_nearest_gold_bar(bars: dict[str, dict], target_date_str: str) -> tuple[str, dict | None]:
    """Berilgan sana yoki eng yaqin savdo kunidagi XAU narxini topadi."""
    dt = datetime.strptime(target_date_str, "%Y-%m-%d")
    for offset in range(0, 6):
        cand = (dt + timedelta(days=offset)).strftime("%Y-%m-%d")
        if cand in bars:
            return cand, bars[cand]
    return target_date_str, None


def calc_xau_stats(bar: dict | None) -> tuple[float, float, float, float, str, float, float]:
    if not bar:
        return 0.0, 0.0, 0.0, 0.0, "Ma'lumot yo'q", 0.0, 0.0

    o, h, l, c = bar["open"], bar["high"], bar["low"], bar["close"]
    up_move = h - o
    down_move = o - l

    # 1 dollar = 10 pips (XAU/USD standart o'lchovi bo'yicha)
    if up_move >= down_move:
        direction = "⬆️ TEPAGA (BUY)"
        impulse = up_move
        retracement = h - c
    else:
        direction = "⬇️ PASTGA (SELL)"
        impulse = down_move
        retracement = c - l

    pips_move = round(impulse * 10, 1)
    otkat_pct = round((retracement / impulse) * 100, 1) if impulse > 0 else 0.0
    return o, h, l, c, direction, pips_move, otkat_pct


async def fetch_fred_series(session: aiohttp.ClientSession, series_id: str) -> list[tuple[str, float]]:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    headers = {"User-Agent": "Mozilla/5.0"}
    rows: list[tuple[str, float]] = []
    async with session.get(url, headers=headers, timeout=25) as resp:
        resp.raise_for_status()
        text = await resp.text()
        reader = csv.reader(io.StringIO(text))
        next(reader, None)
        for row in reader:
            if len(row) < 2 or row[1] in (".", "", None):
                continue
            try:
                rows.append((row[0].strip(), float(row[1])))
            except ValueError:
                continue
    return rows


async def sync_all_market_data() -> int:
    """Barcha 6 ta yangilik turi uchun 5 yillik tarix va XAU narxlarini avtomatik yuklaydi."""
    total_saved = 0
    cutoff = (datetime.now() - timedelta(days=365 * 5 + 400)).strftime("%Y-%m-%d")

    async with aiohttp.ClientSession() as session:
        gold_bars = await fetch_gold_daily_bars(session)

        async with aiosqlite.connect(DB_PATH) as db:
            for news_code, (series_id, calc_mode) in FRED_SERIES.items():
                try:
                    raw = await fetch_fred_series(session, series_id)
                except Exception as exc:
                    logger.warning("%s yuklanmadi: %s", news_code, exc)
                    continue

                raw = [r for r in raw if r[0] >= cutoff]
                if len(raw) < 14:
                    continue

                processed: list[tuple[str, str, str]] = []
                if calc_mode == "yoy":
                    for i in range(12, len(raw)):
                        dt_str, val = raw[i]
                        prev_year_val = raw[i - 12][1]
                        prev_month_val = raw[i - 1][1]
                        prev_prev_year_val = raw[i - 13][1]
                        yoy = ((val - prev_year_val) / prev_year_val) * 100
                        prev_yoy = ((prev_month_val - prev_prev_year_val) / prev_prev_year_val) * 100
                        processed.append((dt_str, f"{yoy:.2f}%", f"{prev_yoy:.2f}%"))
                elif calc_mode == "diff":
                    for i in range(1, len(raw)):
                        dt_str, val = raw[i]
                        prev_val = raw[i - 1][1]
                        diff_k = val - prev_val
                        prev_diff_k = (raw[i - 1][1] - raw[i - 2][1]) if i >= 2 else diff_k
                        processed.append((dt_str, f"{diff_k:+.0f}K", f"{prev_diff_k:+.0f}K"))
                else:
                    # FOMC uchun faqat stavka o'zgargan sanalarni olamiz
                    for i in range(1, len(raw)):
                        dt_str, val = raw[i]
                        prev_val = raw[i - 1][1]
                        if news_code == "FOMC" and abs(val - prev_val) < 0.01:
                            continue
                        processed.append((dt_str, f"{val:.2f}%", f"{prev_val:.2f}%"))

                # Oxirgi 60 ta yozuvni (5 yil) saqlaymiz
                for dt_str, actual_s, prev_s in processed[-60:]:
                    # CPI/NFP/PPI odatda keyingi oyning 10-15 sanasida chiqadi
                    if news_code in ("CPI", "CORE_CPI", "PPI"):
                        base_dt = datetime.strptime(dt_str, "%Y-%m-%d") + timedelta(days=42)
                        est_release = base_dt.strftime("%Y-%m-%d")
                    elif news_code == "NFP":
                        base_dt = datetime.strptime(dt_str, "%Y-%m-%d") + timedelta(days=35)
                        est_release = base_dt.strftime("%Y-%m-%d")
                    else:
                        est_release = dt_str

                    rel_date, bar = find_nearest_gold_bar(gold_bars, est_release)
                    o, h, l, c, direction, pips_move, otkat_pct = calc_xau_stats(bar)

                    await db.execute(
                        """
                        INSERT INTO market_events (
                            news_code, event_date, actual_val, prev_val,
                            start_price, high_price, low_price, close_price,
                            direction, pips_move, otkat_pct
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(news_code, event_date) DO UPDATE SET
                            actual_val=excluded.actual_val,
                            prev_val=excluded.prev_val,
                            start_price=excluded.start_price,
                            high_price=excluded.high_price,
                            low_price=excluded.low_price,
                            close_price=excluded.close_price,
                            direction=excluded.direction,
                            pips_move=excluded.pips_move,
                            otkat_pct=excluded.otkat_pct
                        """,
                        (
                            news_code,
                            rel_date,
                            actual_s,
                            prev_s,
                            o,
                            h,
                            l,
                            c,
                            direction,
                            pips_move,
                            otkat_pct,
                        ),
                    )
                    total_saved += 1

            await db.commit()
    return total_saved


async def get_history(news_code: str, years_param: str) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        if years_param == "all":
            cursor = await db.execute(
                """
                SELECT * FROM market_events
                WHERE news_code = ?
                ORDER BY event_date DESC
                LIMIT 60
                """,
                (news_code,),
            )
        else:
            years_int = int(years_param)
            limit_count = 12 * years_int if news_code in ("CPI", "CORE_CPI", "NFP", "PPI") else 8 * years_int
            cutoff_date = (datetime.now() - timedelta(days=365 * years_int + 15)).strftime("%Y-%m-%d")
            cursor = await db.execute(
                """
                SELECT * FROM market_events
                WHERE news_code = ? AND event_date >= ?
                ORDER BY event_date DESC
                LIMIT ?
                """,
                (news_code, cutoff_date, limit_count),
            )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def generate_ai_forecast(news_code: str, user_question: str = "") -> str:
    if not genai_client:
        return "⚠️ GEMINI_API_KEY sozlanmagan. Railway Variables bo'limiga kalitni kiriting."

    records = await get_history(news_code, "1")
    if not records:
        await sync_all_market_data()
        records = await get_history(news_code, "1")

    if records:
        history_text = "\n".join(
            [
                f"- Sana: {r['event_date']} | Fakt: {r['actual_val']} (Oldingi: {r['prev_val']}) | "
                f"XAU ochilish: ${r['start_price']}, Max: ${r['high_price']}, Min: ${r['low_price']}, "
                f"Yo'nalish: {r['direction']}, Harakat: {r['pips_move']} pips, Otkat: {r['otkat_pct']}%"
                for r in records[:12]
            ]
        )
    else:
        history_text = "Ma'lumotlar yuklanmoqda."

    extra_q = f"\nFoydalanuvchi savoli: {user_question}\n" if user_question else ""

    prompt = (
        f"Siz XAU/USD (Oltin) bozori bo'yicha professional tahlilchisiz. "
        f"Quyidagi real 1 yillik (12 ta) {news_code} statistikasi asosida o'zbek tilida aniq, lo'nda tahlil bering.\n"
        f"{extra_q}"
        f"Real statistika:\n{history_text}\n\n"
        f"Javobda albatta yozing:\n"
        f"1. Oxirgi 12 ta yangilikning umumiy xulosasi (o'rtacha necha pips yurgani va o'rtacha otkat foizi)\n"
        f"2. Agar keyingi yangilik kutilganidan YUQORI chiqsa — XAU/USD qaysi tomonga (BUY/SELL) va taxminan necha pips yurishi mumkin\n"
        f"3. Agar keyingi yangilik kutilganidan PAST chiqsa — XAU/USD qaysi tomonga (BUY/SELL) va taxminan necha pips yurishi mumkin\n"
        f"4. Qisqa risk ogohlantirishi."
    )

    response = await asyncio.to_thread(
        genai_client.models.generate_content,
        model=GEMINI_MODEL,
        contents=prompt,
    )
    text = (getattr(response, "text", None) or "").strip()
    if not text:
        return "⚠️ AI bo'sh javob qaytardi. Qayta urinib ko'ring."
    return text[:3900]


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Assalomu alaykum! Bot barcha iqtisodiy yangiliklar (CPI, NFP, FOMC, PPI, Core CPI, GDP) "
        "va XAU/USD narx harakatlarini avtomatik yuklaydi.\n\n"
        "Kerakli bo'limni tanlang:",
        reply_markup=main_keyboard,
    )


@dp.message(F.text == "🔄 Bazani Yangilash")
async def cmd_sync(message: Message) -> None:
    wait_msg = await message.answer("⏳ Internetdan oxirgi 5 yillik CPI, NFP, FOMC, PPI, GDP va XAU/USD narxlari yuklanmoqda...")
    count = await sync_all_market_data()
    await wait_msg.edit_text(
        f"✅ Tayyor! Jami <b>{count}</b> ta yangilik va XAU/USD narx statistikasi avtomatik yangilandi.\n"
        f"Endi pastdagi menyudan istalgan yangilikni bosing.",
        parse_mode="HTML",
    )


@dp.message(F.text == "🔮 Yangilik Taxmini (AI)")
async def menu_ai(message: Message) -> None:
    await message.answer(
        "Qaysi yangilik bo'yicha 12 oylik statistika asosida AI taxmin chiqaray?",
        reply_markup=ai_news_keyboard(),
    )


@dp.message(F.text.in_(NEWS_TYPES.values()))
async def menu_news_history(message: Message) -> None:
    matched_code = next((c for c, l in NEWS_TYPES.items() if l == message.text), None)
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
        wait = await callback.message.answer(f"⏳ {label} tarixi internetdan avtomatik yuklanmoqda...")
        await sync_all_market_data()
        rows = await get_history(news_code, years_param)
        await wait.delete()

    if not rows:
        await callback.message.answer(f"{label} ({period_text}) bo'yicha ma'lumot topilmadi.")
        return

    avg_pips = round(sum(r["pips_move"] for r in rows) / len(rows), 1)
    avg_otkat = round(sum(r["otkat_pct"] for r in rows) / len(rows), 1)

    header = (
        f"📊 <b>{label}</b> ({period_text} — {len(rows)} ta natija)\n"
        f"📈 O'rtacha yurish: <b>{avg_pips} pips</b> | ↩️ O'rtacha otkat: <b>{avg_otkat}%</b>\n"
        f"{'—' * 22}\n"
    )

    chunks: list[str] = [header]
    current = header

    for idx, r in enumerate(rows, 1):
        price_info = (
            f"Narx: <code>${r['start_price']}</code> (Max: <code>${r['high_price']}</code> / Min: <code>${r['low_price']}</code>)"
            if r["start_price"] > 0
            else "Narx: ma'lumot yo'q"
        )
        block = (
            f"<b>{idx}. {r['event_date']}</b> | Fakt: <code>{r['actual_val']}</code> (Oldin: <code>{r['prev_val']}</code>)\n"
            f"   {r['direction']} — <b>{r['pips_move']} pips</b> | Otkat: <b>{r['otkat_pct']}%</b>\n"
            f"   {price_info}\n\n"
        )
        if len(current) + len(block) > 3800:
            chunks.append(current)
            current = block
        else:
            current += block

    if current and current != header:
        chunks.append(current)
    elif len(chunks) == 1 and current == header:
        chunks[0] = current

    # Birinchi bo'lakni dublikat qilmaslik uchun to'g'ri yuboramiz
    final_messages: list[str] = []
    buf = header
    for idx, r in enumerate(rows, 1):
        price_info = (
            f"Narx: <code>${r['start_price']}</code> (Max: <code>${r['high_price']}</code> / Min: <code>${r['low_price']}</code>)"
            if r["start_price"] > 0
            else "Narx: ma'lumot yo'q"
        )
        block = (
            f"<b>{idx}. {r['event_date']}</b> | Fakt: <code>{r['actual_val']}</code> (Oldin: <code>{r['prev_val']}</code>)\n"
            f"   {r['direction']} — <b>{r['pips_move']} pips</b> | Otkat: <b>{r['otkat_pct']}%</b>\n"
            f"   {price_info}\n\n"
        )
        if len(buf) + len(block) > 3800:
            final_messages.append(buf)
            buf = block
        else:
            buf += block
    if buf:
        final_messages.append(buf)

    for msg_text in final_messages:
        await callback.message.answer(msg_text, parse_mode="HTML")


@dp.callback_query(F.data.startswith("ai:"))
async def cb_ai_forecast(callback: CallbackQuery) -> None:
    await callback.answer()
    _, news_code = callback.data.split(":", 1)
    status_msg = await callback.message.answer(
        f"⏳ {news_code} bo'yicha 12 oylik statistika asosida AI taxmin tayyorlanmoqda..."
    )
    try:
        forecast = await generate_ai_forecast(news_code)
        await status_msg.edit_text(forecast)
    except Exception as exc:
        logger.exception("AI forecast error: %s", exc)
        await status_msg.edit_text(f"⚠️ AI xatosi: {exc}")


@dp.message()
async def ai_chat_fallback(message: Message) -> None:
    """Foydalanuvchi erkin savol yozsa (masalan: buy yoki sell), AI CPI statistikasi asosida javob beradi."""
    user_text = (message.text or "").strip()
    if not user_text:
        return
    status_msg = await message.answer("⏳ Bozor statistikasi asosida tahlil qilinmoqda...")
    try:
        answer = await generate_ai_forecast("CPI", user_question=user_text)
        await status_msg.edit_text(answer)
    except Exception as exc:
        logger.exception("AI chat error: %s", exc)
        await status_msg.edit_text(f"⚠️ Xatolik: {exc}")


async def main() -> None:
    await init_db()
    # Bot ishga tushganda bazani avtomatik to'ldiradi
    asyncio.create_task(sync_all_market_data())
    bot = Bot(token=BOT_TOKEN)
    await bot.delete_webhook(drop_pending_updates=False)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
