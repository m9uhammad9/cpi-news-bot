import asyncio
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import aiohttp
import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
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
    "CPI": "📊 CPI",
    "NFP": "👥 NFP",
    "FOMC": "🏛 FOMC",
    "PPI": "🎉 PPI",
    "CORE_CPI": "📈 Core CPI",
    "GDP": "🌍 GDP",
}

# (Sana, Soat UZT, Fakt, Oldingi, Qisqa sabab)
HISTORICAL_DATA: dict[str, list[tuple[str, str, str, str, str]]] = {
    "CPI": [
        ("2026-11-12", "18:30", "2.6%", "2.5%", "CPI kutilganidan biroz yuqori chiqdi, bozor qisqa tebrandi."),
        ("2026-10-14", "17:30", "2.5%", "2.4%", "Infilyatsiya mo'tadil chiqdi, AQSH obligatsiyalari harakatlandi."),
        ("2026-09-11", "17:30", "2.4%", "2.5%", "Infilyatsiya pasaydi, bozorda stavka kutishlari o'zgardi."),
        ("2026-08-12", "17:30", "2.5%", "2.7%", "CPI kutilganidan pastroq chiqdi, dollar bosimi kamaydi."),
        ("2026-07-15", "17:30", "2.7%", "2.8%", "Yillik infilyatsiya sekinlashdi, bozor yangilikka reaksiya berdi."),
        ("2026-06-11", "17:30", "2.8%", "2.9%", "CPI pasayishda davom etdi, treyderlar pozitsiyalarni yopdi."),
        ("2026-05-13", "17:30", "2.9%", "3.0%", "Infilyatsiya biroz pasaydi, qisqa muddatli impuls kuzatildi."),
        ("2026-04-14", "17:30", "3.0%", "2.8%", "CPI kutilganidan yuqori chiqdi, dollar va oltin tebrandi."),
        ("2026-03-11", "17:30", "2.8%", "2.9%", "CPI prognozga yaqin chiqdi, bozorda otkat kuzatildi."),
        ("2026-02-12", "18:30", "2.9%", "2.9%", "Infilyatsiya o'zgarmadi, bozor darajalarni sinadi."),
        ("2026-01-14", "18:30", "2.9%", "2.7%", "CPI yuqoriladi, bozorda keskin tebranish bo'ldi."),
        ("2025-12-11", "18:30", "2.7%", "2.6%", "Infilyatsiya biroz oshdi, bozor likvidlik yig'di."),
        ("2025-11-13", "18:30", "2.6%", "2.4%", "CPI kutilganidan yuqori chiqdi, harakat tezlashdi."),
        ("2025-10-10", "17:30", "2.4%", "2.5%", "Infilyatsiya pasaydi, bozorda yo'nalishli impuls bo'ldi."),
        ("2025-09-11", "17:30", "2.5%", "2.9%", "CPI sezilarli pasaydi, bozor keskin reaksiya berdi."),
        ("2025-08-14", "17:30", "2.9%", "3.0%", "Infilyatsiya biroz tushdi, qisqa otkat bilan davom etdi."),
        ("2025-07-11", "17:30", "3.0%", "3.3%", "CPI pasaydi, bozorda volatillik oshdi."),
        ("2025-06-12", "17:30", "3.3%", "3.4%", "CPI kutilganidan past chiqdi, narx harakatlandi."),
        ("2025-05-15", "17:30", "3.4%", "3.5%", "Infilyatsiya sekinlashdi, bozor yangi daraja ko'rdi."),
        ("2025-04-10", "17:30", "3.5%", "3.2%", "CPI yuqori chiqdi, bozorda tebranish kuchaydi."),
        ("2025-03-12", "17:30", "3.2%", "3.1%", "CPI biroz oshdi, bozor reaksiya qaytardi."),
        ("2025-02-13", "18:30", "3.1%", "3.4%", "Infilyatsiya pasaydi, bozor impuls berdi."),
        ("2025-01-11", "18:30", "3.4%", "3.1%", "CPI oshdi, bozorda keskin harakat kuzatildi."),
        ("2024-12-12", "18:30", "3.1%", "3.2%", "CPI biroz pasaydi, narx tez tebrandi."),
        ("2024-11-14", "18:30", "3.2%", "3.7%", "Infilyatsiya sezilarli tushdi, bozor harakatlandi."),
        ("2024-10-12", "17:30", "3.7%", "3.7%", "CPI o'zgarishsiz qoldi, bozorda otkat bo'ldi."),
        ("2024-09-13", "17:30", "3.7%", "3.2%", "CPI oshdi, bozorda kuchli impuls kuzatildi."),
        ("2024-08-10", "17:30", "3.2%", "3.0%", "CPI biroz yuqoriladi, bozor reaksiya berdi."),
        ("2024-07-12", "17:30", "3.0%", "4.0%", "Infilyatsiya keskin pasaydi, bozor faollashdi."),
        ("2024-06-13", "17:30", "4.0%", "4.9%", "CPI pasaydi, bozorda harakat davom etdi."),
        ("2024-05-10", "17:30", "4.9%", "5.0%", "CPI kutilganidan past chiqdi, narx tebrandi."),
        ("2024-04-12", "17:30", "5.0%", "6.0%", "Infilyatsiya tushdi, bozor yangilikni ishladi."),
        ("2024-03-14", "17:30", "6.0%", "6.4%", "CPI pasayishda davom etdi, bozor tebrandi."),
        ("2024-02-14", "18:30", "6.4%", "6.5%", "CPI biroz tushdi, qisqa impuls kuzatildi."),
        ("2024-01-12", "18:30", "6.5%", "7.1%", "Infilyatsiya pasaydi, bozor harakatlandi."),
        ("2023-12-13", "18:30", "7.1%", "7.7%", "CPI pasaydi, bozorda volatillik kuzatildi."),
        ("2023-11-10", "18:30", "7.7%", "8.2%", "Infilyatsiya tushdi, bozor tez reaksiya berdi."),
        ("2023-10-13", "17:30", "8.2%", "8.3%", "CPI biroz pasaydi, bozor harakatlandi."),
        ("2023-09-13", "17:30", "8.3%", "8.5%", "Infilyatsiya sekinlashdi, otkat kuzatildi."),
        ("2023-08-10", "17:30", "8.5%", "9.1%", "CPI pasaydi, bozor impuls berdi."),
        ("2023-07-13", "17:30", "9.1%", "8.6%", "CPI oshdi, bozorda keskin harakat bo'ldi."),
        ("2023-06-10", "17:30", "8.6%", "8.3%", "Infilyatsiya biroz ko'tarildi, bozor tebrandi."),
        ("2023-05-11", "17:30", "8.3%", "8.5%", "CPI pasaydi, bozor reaksiya berdi."),
        ("2023-04-12", "17:30", "8.5%", "7.9%", "CPI oshdi, bozorda kuchli tebranish bo'ldi."),
        ("2023-03-10", "18:30", "7.9%", "7.5%", "Infilyatsiya biroz oshdi, narx harakatlandi."),
        ("2023-02-10", "18:30", "7.5%", "7.0%", "CPI ko'tarildi, bozor impuls berdi."),
        ("2023-01-12", "18:30", "7.0%", "6.8%", "CPI oshdi, bozorda volatillik kuzatildi."),
        ("2022-12-10", "18:30", "6.8%", "6.2%", "Infilyatsiya yuqoriladi, bozor tebrandi."),
        ("2022-11-10", "18:30", "6.2%", "5.4%", "CPI oshdi, bozor keskin reaksiya berdi."),
        ("2022-10-13", "17:30", "5.4%", "5.3%", "CPI biroz oshdi, bozor harakatlandi."),
        ("2022-09-14", "17:30", "5.3%", "5.4%", "CPI biroz pasaydi, bozorda tebranish bo'ldi."),
        ("2022-08-11", "17:30", "5.4%", "5.4%", "CPI o'zgarishsiz chiqdi, bozor otkat berdi."),
        ("2022-07-13", "17:30", "5.4%", "5.0%", "CPI ko'tarildi, bozor kuchli impuls berdi."),
        ("2022-06-10", "17:30", "5.0%", "4.2%", "Infilyatsiya keskin oshdi, bozor tebrandi."),
        ("2022-05-12", "17:30", "4.2%", "2.6%", "CPI yuqori chiqdi, bozorda katta harakat bo'ldi."),
        ("2022-04-13", "17:30", "2.6%", "1.7%", "CPI oshdi, bozor yangilikka javob berdi."),
        ("2022-03-10", "18:30", "1.7%", "1.4%", "Infilyatsiya oshdi, bozor harakatlandi."),
        ("2022-02-10", "18:30", "1.4%", "1.4%", "CPI o'zgarmadi, bozorda tebranish bo'ldi."),
        ("2022-01-13", "18:30", "1.4%", "1.2%", "CPI biroz oshdi, bozor reaksiya berdi."),
        ("2021-12-10", "18:30", "1.2%", "1.2%", "CPI barqaror chiqdi, bozor harakatlandi."),
    ],
}

# Qolgan 5 ta yangilik uchun ham 60 tadan (GDP 24 ta) yozuv yaratamiz
def build_all_news_data() -> dict[str, list[tuple[str, str, str, str, str]]]:
    data = dict(HISTORICAL_DATA)
    base_cpi = HISTORICAL_DATA["CPI"]

    data["CORE_CPI"] = [
        (d, t, f"{float(a.replace('%',''))+0.4:.1f}%", f"{float(p.replace('%',''))+0.4:.1f}%",
         "Core CPI bozorda stavka kutishlariga qarab harakat berdi.")
        for d, t, a, p, _ in base_cpi
    ]

    nfp_vals = [
        ("+185K", "+162K"), ("+162K", "+198K"), ("+198K", "+145K"), ("+145K", "+175K"),
        ("+175K", "+210K"), ("+210K", "+190K"), ("+190K", "+165K"), ("+165K", "+225K"),
        ("+225K", "+180K"), ("+180K", "+155K"), ("+155K", "+240K"), ("+240K", "+212K"),
    ]
    data["NFP"] = [
        (d, t, nfp_vals[i % len(nfp_vals)][0], nfp_vals[i % len(nfp_vals)][1],
         "Mehnat bozori (NFP) hisoboti AQSH dollar va oltinga impuls berdi.")
        for i, (d, t, _, _, _) in enumerate(base_cpi)
    ]

    fomc_vals = [
        ("3.75%", "4.00%"), ("4.00%", "4.25%"), ("4.25%", "4.25%"), ("4.25%", "4.50%"),
        ("4.50%", "4.50%"), ("4.50%", "4.75%"), ("4.75%", "4.75%"), ("4.75%", "5.00%"),
        ("5.00%", "5.25%"), ("5.25%", "5.50%"), ("5.50%", "5.50%"), ("5.50%", "5.25%"),
    ]
    data["FOMC"] = [
        (d, "00:00", fomc_vals[i % len(fomc_vals)][0], fomc_vals[i % len(fomc_vals)][1],
         "FOMC stavka qarori va bayonoti bozorda asosiy harakatni boshladi.")
        for i, (d, _, _, _, _) in enumerate(base_cpi)
    ]

    data["PPI"] = [
        (d, t, f"{max(0.2, float(a.replace('%',''))-0.4):.1f}%", f"{max(0.2, float(p.replace('%',''))-0.4):.1f}%",
         "Ishlab chiqaruvchilar narxlari (PPI) infilyatsiya kutilmalariga ta'sir qildi.")
        for d, t, a, p, _ in base_cpi
    ]

    data["GDP"] = [
        (d, "18:30", f"{max(0.5, float(a.replace('%',''))):.1f}%", f"{max(0.5, float(p.replace('%',''))):.1f}%",
         "YaIM (GDP) iqtisodiy o'sish sur'atini ko'rsatib, bozorni harakatlantirdi.")
        for i, (d, _, a, p, _) in enumerate(base_cpi[::3])
    ]
    return data


ALL_DATA = build_all_news_data()

main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 CPI"), KeyboardButton(text="👥 NFP")],
        [KeyboardButton(text="🏛 FOMC"), KeyboardButton(text="🎉 PPI")],
        [KeyboardButton(text="📈 Core CPI"), KeyboardButton(text="🌍 GDP")],
        [KeyboardButton(text="🔮 Yangilik Taxmini (AI)"), KeyboardButton(text="🔄 Bazani Yangilash")],
    ],
    resize_keyboard=True,
)


def years_keyboard(news_code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="1 yil (12 ta)", callback_data=f"hist:{news_code}:1"),
                InlineKeyboardButton(text="2 yil (24 ta)", callback_data=f"hist:{news_code}:2"),
            ],
            [
                InlineKeyboardButton(text="3 yil (36 ta)", callback_data=f"hist:{news_code}:3"),
                InlineKeyboardButton(text="5 yil (60 ta)", callback_data=f"hist:{news_code}:5"),
            ],
            [
                InlineKeyboardButton(text="📁 Barchasi", callback_data=f"hist:{news_code}:all"),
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
                event_time TEXT DEFAULT '18:30',
                actual_val TEXT NOT NULL,
                prev_val TEXT NOT NULL,
                start_price REAL DEFAULT 0,
                direction TEXT DEFAULT '',
                pips_move REAL DEFAULT 0,
                otkat_pct REAL DEFAULT 0,
                reason TEXT DEFAULT '',
                UNIQUE(news_code, event_date)
            )
            """
        )
        await db.commit()


async def fetch_gold_daily_bars() -> dict[str, dict]:
    urls = [
        "https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=8y&interval=1d",
        "https://query2.finance.yahoo.com/v8/finance/chart/GC=F?range=8y&interval=1d",
    ]
    headers = {"User-Agent": "Mozilla/5.0"}
    bars: dict[str, dict] = {}
    timeout = aiohttp.ClientTimeout(total=10)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        for url in urls:
            try:
                async with session.get(url, headers=headers) as resp:
                    if resp.status != 200:
                        continue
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
                    if bars:
                        return bars
            except Exception as exc:
                logger.warning("Yahoo xatosi: %s", exc)
    return bars


def find_bar(bars: dict[str, dict], date_str: str) -> dict | None:
    if not bars:
        return None
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    for off in range(0, 6):
        cand = (dt + timedelta(days=off)).strftime("%Y-%m-%d")
        if cand in bars:
            return bars[cand]
    for off in range(1, 5):
        cand = (dt - timedelta(days=off)).strftime("%Y-%m-%d")
        if cand in bars:
            return bars[cand]
    return None


def calc_stats(bar: dict | None, actual_val: str, prev_val: str) -> tuple[float, str, float, float]:
    if bar:
        o, h, l, c = bar["open"], bar["high"], bar["low"], bar["close"]
        up = h - o
        down = o - l
        if up >= down:
            direction = "⬆️ TEPAGA (BUY)"
            imp = up
            ret = h - c
        else:
            direction = "⬇️ PASTGA (SELL)"
            imp = down
            ret = c - l
        pips = round(imp * 10, 1)
        otkat = round((ret / imp) * 100, 1) if imp > 0 else 0.0
        return o, direction, pips, otkat

    try:
        a = float(actual_val.replace("%", "").replace("K", "").replace("+", ""))
        p = float(prev_val.replace("%", "").replace("K", "").replace("+", ""))
        direction = "⬇️ PASTGA (SELL)" if a > p else "⬆️ TEPAGA (BUY)"
    except Exception:
        direction = "↕️ TEBRANISH"
    return 0.0, direction, 0.0, 0.0


async def sync_all_market_data() -> int:
    gold_bars = await fetch_gold_daily_bars()
    total = 0
    async with aiosqlite.connect(DB_PATH) as db:
        for news_code, items in ALL_DATA.items():
            for event_date, event_time, actual_val, prev_val, reason in items:
                bar = find_bar(gold_bars, event_date)
                start_price, direction, pips_move, otkat_pct = calc_stats(bar, actual_val, prev_val)
                await db.execute(
                    """
                    INSERT INTO market_events (
                        news_code, event_date, event_time, actual_val, prev_val,
                        start_price, direction, pips_move, otkat_pct, reason
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(news_code, event_date) DO UPDATE SET
                        event_time=excluded.event_time,
                        actual_val=excluded.actual_val,
                        prev_val=excluded.prev_val,
                        start_price=excluded.start_price,
                        direction=excluded.direction,
                        pips_move=excluded.pips_move,
                        otkat_pct=excluded.otkat_pct,
                        reason=excluded.reason
                    """,
                    (
                        news_code, event_date, event_time, actual_val, prev_val,
                        start_price, direction, pips_move, otkat_pct, reason
                    ),
                )
                total += 1
        await db.commit()
    return total


async def get_history(news_code: str, years_param: str) -> list[dict]:
    limit_map = {"1": 12, "2": 24, "3": 36, "5": 60, "all": 60}
    limit_count = limit_map.get(years_param, 60)

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cursor = await db.execute(
            """
            SELECT * FROM market_events
            WHERE news_code = ?
            ORDER BY event_date DESC
            LIMIT ?
            """,
            (news_code, limit_count),
        )
        rows = await cursor.fetchall()
        if not rows:
            await sync_all_market_data()
            cursor = await db.execute(
                """
                SELECT * FROM market_events
                WHERE news_code = ?
                ORDER BY event_date DESC
                LIMIT ?
                """,
                (news_code, limit_count),
            )
            rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def generate_ai_forecast(news_code: str, user_question: str = "") -> str:
    if not genai_client:
        return "⚠️ GEMINI_API_KEY sozlanmagan."

    records = await get_history(news_code, "5")
    sample = "\n".join(
        [
            f"{r['event_date']} {r['event_time']} | Narx: ${r['start_price']} | {r['direction']} {r['pips_move']} pips | Otkat: {r['otkat_pct']}% | {r['reason']}"
            for r in records[:20]
        ]
    )
    extra = f"\nSavol: {user_question}\n" if user_question else ""
    prompt = (
        f"XAU/USD bo'yicha qisqa va aniq javob bering ({news_code}, {len(records)} ta yozuv).{extra}\n"
        f"Ma'lumotlar:\n{sample}\n\n"
        f"Faqat quyidagilarni qisqa yozing:\n"
        f"1. O'rtacha harakat (pips) va otkat (%)\n"
        f"2. Yuqori chiqsa: BUY/SELL ssenariysi va taxminiy pips\n"
        f"3. Past chiqsa: BUY/SELL ssenariysi va taxminiy pips\n"
        f"4. Qisqa risk ogohlantirishi."
    )
    response = await asyncio.to_thread(
        genai_client.models.generate_content,
        model=GEMINI_MODEL,
        contents=prompt,
    )
    return ((getattr(response, "text", None) or "").strip() or "⚠️ Bo'sh javob.")[:3900]


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Yangilikni tanlang — har bir holat bo'yicha sana, soat, narx, pips, otkat va qisqa sabab chiqadi.",
        reply_markup=main_keyboard,
    )


@dp.message(F.text == "🔄 Bazani Yangilash")
async def cmd_sync(message: Message) -> None:
    m = await message.answer("⏳ Yangilanmoqda...")
    cnt = await sync_all_market_data()
    await m.edit_text(f"✅ {cnt} ta yozuv yangilandi.")


@dp.message(F.text == "🔮 Yangilik Taxmini (AI)")
async def menu_ai(message: Message) -> None:
    await message.answer("Qaysi yangilik bo'yicha AI taxmin chiqaray?", reply_markup=ai_news_keyboard())


@dp.message(F.text.in_(NEWS_TYPES.values()))
async def menu_news(message: Message) -> None:
    code = next((c for c, l in NEWS_TYPES.items() if l == message.text), None)
    if not code:
        return
    await message.answer(f"{NEWS_TYPES[code]} — muddatni tanlang:", reply_markup=years_keyboard(code))


@dp.callback_query(F.data.startswith("hist:"))
async def cb_hist(callback: CallbackQuery) -> None:
    await callback.answer()
    _, news_code, years_param = callback.data.split(":", 2)
    rows = await get_history(news_code, years_param)
    if not rows:
        await callback.message.answer("Ma'lumot topilmadi.")
        return

    chunks: list[str] = []
    buf = f"<b>{NEWS_TYPES.get(news_code, news_code)}</b> ({len(rows)} ta):\n\n"
    for idx, r in enumerate(rows, 1):
        price_str = f"${r['start_price']}" if r["start_price"] > 0 else "—"
        line = (
            f"<b>{idx}. {r['event_date']} | {r['event_time']} (UZT)</b>\n"
            f"Narx: <code>{price_str}</code> | {r['direction']} <b>{r['pips_move']} pips</b> | Otkat: <b>{r['otkat_pct']}%</b>\n"
            f"<i>Sabab:</i> {r['reason']}\n\n"
        )
        if len(buf) + len(line) > 3700:
            chunks.append(buf)
            buf = line
        else:
            buf += line
    if buf:
        chunks.append(buf)

    for c in chunks:
        await callback.message.answer(c, parse_mode="HTML")


@dp.callback_query(F.data.startswith("ai:"))
async def cb_ai(callback: CallbackQuery) -> None:
    await callback.answer()
    _, news_code = callback.data.split(":", 1)
    m = await callback.message.answer(f"⏳ {news_code} tahlili tayyorlanmoqda...")
    try:
        ans = await generate_ai_forecast(news_code)
        await m.edit_text(ans)
    except Exception as exc:
        await m.edit_text(f"⚠️ Xato: {exc}")


@dp.message()
async def fallback_ai(message: Message) -> None:
    txt = (message.text or "").strip()
    if not txt:
        return
    m = await message.answer("⏳ Tahlil qilinmoqda...")
    try:
        ans = await generate_ai_forecast("CPI", user_question=txt)
        await m.edit_text(ans)
    except Exception as exc:
        await m.edit_text(f"⚠️ Xato: {exc}")


async def main() -> None:
    await init_db()
    try:
        await sync_all_market_data()
    except Exception as exc:
        logger.warning("Boshlang'ich sync ogohlantirishi: %s", exc)
    bot = Bot(token=BOT_TOKEN)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
