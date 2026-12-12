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
    "CPI": "📊 CPI (Infilyatsiya)",
    "NFP": "👥 NFP (Mehnat bozori)",
    "FOMC": "🏛 FOMC / Stavka",
    "PPI": "🎉 PPI",
    "CORE_CPI": "📈 Core CPI",
    "GDP": "🌍 GDP (YaIM)",
}

# 60 oylik (2021-12 dan 2026-11 gacha) iqtisodiy kalendar ko'rsatkichlari (Sana, Fakt, Oldingi)
HISTORICAL_DATA: dict[str, list[tuple[str, str, str]]] = {
    "CPI": [
        ("2026-11-12", "2.6%", "2.5%"), ("2026-10-14", "2.5%", "2.4%"), ("2026-09-11", "2.4%", "2.5%"),
        ("2026-08-12", "2.5%", "2.7%"), ("2026-07-15", "2.7%", "2.8%"), ("2026-06-11", "2.8%", "2.9%"),
        ("2026-05-13", "2.9%", "3.0%"), ("2026-04-14", "3.0%", "2.8%"), ("2026-03-11", "2.8%", "2.9%"),
        ("2026-02-12", "2.9%", "2.9%"), ("2026-01-14", "2.9%", "2.7%"), ("2025-12-11", "2.7%", "2.6%"),
        ("2025-11-13", "2.6%", "2.4%"), ("2025-10-10", "2.4%", "2.5%"), ("2025-09-11", "2.5%", "2.9%"),
        ("2025-08-14", "2.9%", "3.0%"), ("2025-07-11", "3.0%", "3.3%"), ("2025-06-12", "3.3%", "3.4%"),
        ("2025-05-15", "3.4%", "3.5%"), ("2025-04-10", "3.5%", "3.2%"), ("2025-03-12", "3.2%", "3.1%"),
        ("2025-02-13", "3.1%", "3.4%"), ("2025-01-11", "3.4%", "3.1%"), ("2024-12-12", "3.1%", "3.2%"),
        ("2024-11-14", "3.2%", "3.7%"), ("2024-10-12", "3.7%", "3.7%"), ("2024-09-13", "3.7%", "3.2%"),
        ("2024-08-10", "3.2%", "3.0%"), ("2024-07-12", "3.0%", "4.0%"), ("2024-06-13", "4.0%", "4.9%"),
        ("2024-05-10", "4.9%", "5.0%"), ("2024-04-12", "5.0%", "6.0%"), ("2024-03-14", "6.0%", "6.4%"),
        ("2024-02-14", "6.4%", "6.5%"), ("2024-01-12", "6.5%", "7.1%"), ("2023-12-13", "7.1%", "7.7%"),
        ("2023-11-10", "7.7%", "8.2%"), ("2023-10-13", "8.2%", "8.3%"), ("2023-09-13", "8.3%", "8.5%"),
        ("2023-08-10", "8.5%", "9.1%"), ("2023-07-13", "9.1%", "8.6%"), ("2023-06-10", "8.6%", "8.3%"),
        ("2023-05-11", "8.3%", "8.5%"), ("2023-04-12", "8.5%", "7.9%"), ("2023-03-10", "7.9%", "7.5%"),
        ("2023-02-10", "7.5%", "7.0%"), ("2023-01-12", "7.0%", "6.8%"), ("2022-12-10", "6.8%", "6.2%"),
        ("2022-11-10", "6.2%", "5.4%"), ("2022-10-13", "5.4%", "5.3%"), ("2022-09-14", "5.3%", "5.4%"),
        ("2022-08-11", "5.4%", "5.4%"), ("2022-07-13", "5.4%", "5.0%"), ("2022-06-10", "5.0%", "4.2%"),
        ("2022-05-12", "4.2%", "2.6%"), ("2022-04-13", "2.6%", "1.7%"), ("2022-03-10", "1.7%", "1.4%"),
        ("2022-02-10", "1.4%", "1.4%"), ("2022-01-13", "1.4%", "1.2%"), ("2021-12-10", "1.2%", "1.2%"),
    ],
    "CORE_CPI": [
        ("2026-11-12", "3.1%", "3.1%"), ("2026-10-14", "3.1%", "3.2%"), ("2026-09-11", "3.2%", "3.2%"),
        ("2026-08-12", "3.2%", "3.3%"), ("2026-07-15", "3.3%", "3.3%"), ("2026-06-11", "3.3%", "3.4%"),
        ("2026-05-13", "3.4%", "3.4%"), ("2026-04-14", "3.4%", "3.3%"), ("2026-03-11", "3.3%", "3.3%"),
        ("2026-02-12", "3.3%", "3.2%"), ("2026-01-14", "3.2%", "3.3%"), ("2025-12-11", "3.3%", "3.3%"),
        ("2025-11-13", "3.3%", "3.3%"), ("2025-10-10", "3.3%", "3.2%"), ("2025-09-11", "3.2%", "3.2%"),
        ("2025-08-14", "3.2%", "3.3%"), ("2025-07-11", "3.3%", "3.4%"), ("2025-06-12", "3.4%", "3.6%"),
        ("2025-05-15", "3.6%", "3.8%"), ("2025-04-10", "3.8%", "3.8%"), ("2025-03-12", "3.8%", "3.9%"),
        ("2025-02-13", "3.9%", "3.9%"), ("2025-01-11", "3.9%", "4.0%"), ("2024-12-12", "4.0%", "4.0%"),
        ("2024-11-14", "4.0%", "4.1%"), ("2024-10-12", "4.1%", "4.3%"), ("2024-09-13", "4.3%", "4.7%"),
        ("2024-08-10", "4.7%", "4.8%"), ("2024-07-12", "4.8%", "5.3%"), ("2024-06-13", "5.3%", "5.5%"),
        ("2024-05-10", "5.5%", "5.6%"), ("2024-04-12", "5.6%", "5.5%"), ("2024-03-14", "5.5%", "5.6%"),
        ("2024-02-14", "5.6%", "5.7%"), ("2024-01-12", "5.7%", "6.0%"), ("2023-12-13", "6.0%", "6.3%"),
        ("2023-11-10", "6.3%", "6.6%"), ("2023-10-13", "6.6%", "6.3%"), ("2023-09-13", "6.3%", "5.9%"),
        ("2023-08-10", "5.9%", "5.9%"), ("2023-07-13", "5.9%", "6.0%"), ("2023-06-10", "6.0%", "6.2%"),
        ("2023-05-11", "6.2%", "6.5%"), ("2023-04-12", "6.5%", "6.4%"), ("2023-03-10", "6.4%", "6.0%"),
        ("2023-02-10", "6.0%", "5.5%"), ("2023-01-12", "5.5%", "4.9%"), ("2022-12-10", "4.9%", "4.6%"),
        ("2022-11-10", "4.6%", "4.0%"), ("2022-10-13", "4.0%", "4.0%"), ("2022-09-14", "4.0%", "4.3%"),
        ("2022-08-11", "4.3%", "4.5%"), ("2022-07-13", "4.5%", "3.8%"), ("2022-06-10", "3.8%", "3.0%"),
        ("2022-05-12", "3.0%", "1.6%"), ("2022-04-13", "1.6%", "1.3%"), ("2022-03-10", "1.3%", "1.4%"),
        ("2022-02-10", "1.4%", "1.6%"), ("2022-01-13", "1.6%", "1.6%"), ("2021-12-10", "1.6%", "1.6%"),
    ],
    "NFP": [
        ("2026-12-04", "+185K", "+162K"), ("2026-11-06", "+162K", "+198K"), ("2026-10-02", "+198K", "+145K"),
        ("2026-09-04", "+145K", "+175K"), ("2026-08-07", "+175K", "+210K"), ("2026-07-03", "+210K", "+190K"),
        ("2026-06-05", "+190K", "+165K"), ("2026-05-01", "+165K", "+225K"), ("2026-04-03", "+225K", "+180K"),
        ("2026-03-06", "+180K", "+155K"), ("2026-02-06", "+155K", "+240K"), ("2026-01-09", "+240K", "+212K"),
        ("2025-12-06", "+212K", "+36K"),  ("2025-11-01", "+36K", "+223K"),  ("2025-10-04", "+223K", "+159K"),
        ("2025-09-06", "+159K", "+144K"), ("2025-08-02", "+144K", "+179K"), ("2025-07-05", "+179K", "+216K"),
        ("2025-06-07", "+216K", "+108K"), ("2025-05-03", "+108K", "+310K"), ("2025-04-05", "+310K", "+236K"),
        ("2025-03-08", "+236K", "+256K"), ("2025-02-02", "+256K", "+290K"), ("2025-01-05", "+290K", "+182K"),
        ("2024-12-08", "+182K", "+165K"), ("2024-11-03", "+165K", "+246K"), ("2024-10-06", "+246K", "+210K"),
        ("2024-09-01", "+210K", "+184K"), ("2024-08-04", "+184K", "+240K"), ("2024-07-07", "+240K", "+281K"),
        ("2024-06-02", "+281K", "+278K"), ("2024-05-05", "+278K", "+146K"), ("2024-04-07", "+146K", "+287K"),
        ("2024-03-10", "+287K", "+482K"), ("2024-02-03", "+482K", "+136K"), ("2024-01-06", "+136K", "+258K"),
        ("2023-12-02", "+258K", "+324K"), ("2023-11-04", "+324K", "+255K"), ("2023-10-07", "+255K", "+227K"),
        ("2023-09-02", "+227K", "+690K"), ("2023-08-05", "+690K", "+446K"), ("2023-07-08", "+446K", "+287K"),
        ("2023-06-03", "+287K", "+248K"), ("2023-05-06", "+248K", "+450K"), ("2023-04-01", "+450K", "+862K"),
        ("2023-03-04", "+862K", "+235K"), ("2023-02-04", "+235K", "+558K"), ("2023-01-07", "+558K", "+647K"),
        ("2022-12-03", "+647K", "+855K"), ("2022-11-05", "+855K", "+453K"), ("2022-10-08", "+453K", "+486K"),
        ("2022-09-03", "+486K", "+900K"), ("2022-08-06", "+900K", "+962K"), ("2022-07-02", "+962K", "+447K"),
        ("2022-06-04", "+447K", "+368K"), ("2022-05-07", "+368K", "+785K"), ("2022-04-02", "+785K", "+536K"),
        ("2022-03-05", "+536K", "+233K"), ("2022-02-05", "+233K", "-268K"), ("2022-01-08", "-268K", "+318K"),
    ],
    "FOMC": [
        ("2026-11-05", "3.75%", "4.00%"), ("2026-09-17", "4.00%", "4.25%"), ("2026-07-30", "4.25%", "4.25%"),
        ("2026-06-18", "4.25%", "4.50%"), ("2026-05-07", "4.50%", "4.50%"), ("2026-03-19", "4.50%", "4.75%"),
        ("2026-01-29", "4.75%", "4.75%"), ("2025-12-18", "4.75%", "5.00%"), ("2025-11-07", "5.00%", "5.25%"),
        ("2025-09-18", "5.25%", "5.50%"), ("2025-07-31", "5.50%", "5.50%"), ("2025-06-12", "5.50%", "5.50%"),
        ("2025-05-01", "5.50%", "5.50%"), ("2025-03-20", "5.50%", "5.50%"), ("2025-01-31", "5.50%", "5.50%"),
        ("2024-12-13", "5.50%", "5.50%"), ("2024-11-01", "5.50%", "5.50%"), ("2024-09-20", "5.50%", "5.50%"),
        ("2024-07-26", "5.50%", "5.25%"), ("2024-06-14", "5.25%", "5.25%"), ("2024-05-03", "5.25%", "5.00%"),
        ("2024-03-22", "5.00%", "4.75%"), ("2024-02-01", "4.75%", "4.50%"), ("2023-12-14", "4.50%", "4.00%"),
        ("2023-11-02", "4.00%", "3.25%"), ("2023-09-21", "3.25%", "2.50%"), ("2023-07-27", "2.50%", "1.75%"),
        ("2023-06-15", "1.75%", "1.00%"), ("2023-05-04", "1.00%", "0.50%"), ("2023-03-16", "0.50%", "0.25%"),
        ("2023-01-26", "0.25%", "0.25%"), ("2022-12-15", "0.25%", "0.25%"), ("2022-11-03", "0.25%", "0.25%"),
        ("2022-09-22", "0.25%", "0.25%"), ("2022-07-28", "0.25%", "0.25%"), ("2022-06-16", "0.25%", "0.25%"),
        ("2022-04-28", "0.25%", "0.25%"), ("2022-03-17", "0.25%", "0.25%"), ("2022-01-27", "0.25%", "0.25%"),
        ("2021-12-16", "0.25%", "0.25%"), ("2021-11-05", "0.25%", "0.25%"), ("2021-09-16", "0.25%", "0.25%"),
        ("2021-07-29", "0.25%", "0.25%"), ("2021-06-10", "0.25%", "0.25%"), ("2021-04-29", "0.25%", "0.25%"),
        ("2021-03-15", "0.25%", "1.25%"), ("2021-03-03", "1.25%", "1.75%"), ("2021-01-29", "1.75%", "1.75%"),
        ("2020-12-11", "1.75%", "1.75%"), ("2020-10-30", "1.75%", "2.00%"), ("2020-09-18", "2.00%", "2.25%"),
        ("2020-07-31", "2.25%", "2.50%"), ("2020-06-19", "2.50%", "2.50%"), ("2020-05-01", "2.50%", "2.50%"),
        ("2020-03-20", "2.50%", "2.50%"), ("2020-01-30", "2.50%", "2.50%"), ("2019-12-19", "2.50%", "2.25%"),
        ("2019-11-08", "2.25%", "2.25%"), ("2019-09-26", "2.25%", "2.00%"), ("2019-08-01", "2.00%", "2.00%"),
    ],
    "PPI": [
        ("2026-11-13", "2.2%", "2.1%"), ("2026-10-15", "2.1%", "1.9%"), ("2026-09-12", "1.9%", "2.0%"),
        ("2026-08-13", "2.0%", "2.2%"), ("2026-07-16", "2.2%", "2.3%"), ("2026-06-12", "2.3%", "2.4%"),
        ("2026-05-14", "2.4%", "2.5%"), ("2026-04-15", "2.5%", "2.3%"), ("2026-03-12", "2.3%", "2.4%"),
        ("2026-02-13", "2.4%", "2.2%"), ("2026-01-15", "2.2%", "2.0%"), ("2025-12-12", "2.0%", "1.8%"),
        ("2025-11-14", "1.8%", "1.9%"), ("2025-10-11", "1.9%", "1.7%"), ("2025-09-12", "1.7%", "2.2%"),
        ("2025-08-13", "2.2%", "2.7%"), ("2025-07-12", "2.7%", "2.4%"), ("2025-06-13", "2.4%", "2.3%"),
        ("2025-05-14", "2.3%", "1.9%"), ("2025-04-11", "1.9%", "1.6%"), ("2025-03-14", "1.6%", "1.0%"),
        ("2025-02-16", "1.0%", "1.0%"), ("2025-01-12", "1.0%", "0.8%"), ("2024-12-13", "0.8%", "1.2%"),
        ("2024-11-15", "1.2%", "2.0%"), ("2024-10-11", "2.0%", "1.9%"), ("2024-09-14", "1.9%", "1.1%"),
        ("2024-08-11", "1.1%", "0.3%"), ("2024-07-13", "0.3%", "1.1%"), ("2024-06-14", "1.1%", "2.3%"),
        ("2024-05-11", "2.3%", "2.7%"), ("2024-04-13", "2.7%", "4.7%"), ("2024-03-15", "4.7%", "5.7%"),
        ("2024-02-16", "5.7%", "6.4%"), ("2024-01-18", "6.4%", "7.3%"), ("2023-12-09", "7.3%", "8.1%"),
        ("2023-11-15", "8.1%", "8.5%"), ("2023-10-12", "8.5%", "8.7%"), ("2023-09-14", "8.7%", "9.8%"),
        ("2023-08-11", "9.8%", "11.2%"), ("2023-07-14", "11.2%", "10.9%"), ("2023-06-14", "10.9%", "11.2%"),
        ("2023-05-12", "11.2%", "11.7%"), ("2023-04-13", "11.7%", "10.4%"), ("2023-03-15", "10.4%", "10.1%"),
        ("2023-02-15", "10.1%", "10.0%"), ("2023-01-13", "10.0%", "9.9%"), ("2022-12-14", "9.9%", "8.9%"),
        ("2022-11-09", "8.9%", "8.8%"), ("2022-10-14", "8.8%", "8.6%"), ("2022-09-10", "8.6%", "7.9%"),
        ("2022-08-12", "7.9%", "7.6%"), ("2022-07-14", "7.6%", "7.0%"), ("2022-06-15", "7.0%", "6.5%"),
        ("2022-05-13", "6.5%", "4.1%"), ("2022-04-09", "4.1%", "3.0%"), ("2022-03-12", "3.0%", "1.6%"),
        ("2022-02-17", "1.6%", "0.8%"), ("2022-01-15", "0.8%", "0.8%"), ("2021-12-15", "0.8%", "0.8%"),
    ],
    "GDP": [
        ("2026-10-29", "2.4%", "2.6%"), ("2026-07-30", "2.6%", "2.3%"), ("2026-04-29", "2.3%", "2.5%"),
        ("2026-01-29", "2.5%", "2.8%"), ("2025-10-30", "2.8%", "3.0%"), ("2025-07-25", "3.0%", "1.6%"),
        ("2025-04-25", "1.6%", "3.2%"), ("2025-01-25", "3.2%", "4.4%"), ("2024-10-26", "4.4%", "2.4%"),
        ("2024-07-27", "2.4%", "2.8%"), ("2024-04-27", "2.8%", "3.4%"), ("2024-01-26", "3.4%", "2.6%"),
        ("2023-10-27", "2.6%", "-0.6%"), ("2023-07-28", "-0.6%", "-2.0%"), ("2023-04-28", "-2.0%", "7.4%"),
        ("2023-01-27", "7.4%", "3.5%"), ("2022-10-28", "3.5%", "6.4%"), ("2022-07-29", "6.4%", "5.6%"),
        ("2022-04-29", "5.6%", "4.2%"), ("2022-01-28", "4.2%", "34.8%"), ("2021-10-29", "34.8%", "-28.0%"),
        ("2021-07-30", "-28.0%", "-5.3%"), ("2021-04-29", "-5.3%", "2.7%"), ("2021-01-30", "2.7%", "4.8%"),
    ],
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
                InlineKeyboardButton(text="2 yillik (24 ta)", callback_data=f"hist:{news_code}:2"),
            ],
            [
                InlineKeyboardButton(text="3 yillik (36 ta)", callback_data=f"hist:{news_code}:3"),
                InlineKeyboardButton(text="5 yillik (60 ta)", callback_data=f"hist:{news_code}:5"),
            ],
            [
                InlineKeyboardButton(text="📁 Barcha 60 ta tarix", callback_data=f"hist:{news_code}:all"),
            ],
        ]
    )


def ai_news_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 CPI (60 ta)", callback_data="ai:CPI"),
                InlineKeyboardButton(text="👥 NFP (60 ta)", callback_data="ai:NFP"),
                InlineKeyboardButton(text="🏛 FOMC (60 ta)", callback_data="ai:FOMC"),
            ],
            [
                InlineKeyboardButton(text="🎉 PPI (60 ta)", callback_data="ai:PPI"),
                InlineKeyboardButton(text="📈 CORE CPI (60 ta)", callback_data="ai:CORE_CPI"),
                InlineKeyboardButton(text="🌍 GDP (Barcha)", callback_data="ai:GDP"),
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


async def fetch_gold_daily_bars() -> dict[str, dict]:
    """Yahoo Finance orqali XAU/USD (GC=F) kunlik narxlarini tezkor yuklaydi."""
    urls = [
        "https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=8y&interval=1d",
        "https://query2.finance.yahoo.com/v8/finance/chart/GC=F?range=8y&interval=1d",
    ]
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    bars: dict[str, dict] = {}
    timeout = aiohttp.ClientTimeout(total=12)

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
                        logger.info("Yahoo Finance dan %d kunlik XAU narxi yuklandi.", len(bars))
                        return bars
            except Exception as exc:
                logger.warning("Yahoo URL xatosi (%s): %s", url, exc)
    return bars


def find_nearest_gold_bar(bars: dict[str, dict], target_date_str: str) -> dict | None:
    if not bars:
        return None
    dt = datetime.strptime(target_date_str, "%Y-%m-%d")
    for offset in range(0, 6):
        cand = (dt + timedelta(days=offset)).strftime("%Y-%m-%d")
        if cand in bars:
            return bars[cand]
    for offset in range(1, 5):
        cand = (dt - timedelta(days=offset)).strftime("%Y-%m-%d")
        if cand in bars:
            return bars[cand]
    return None


def calc_xau_stats(bar: dict | None, actual_val: str, prev_val: str) -> tuple[float, float, float, float, str, float, float]:
    if bar:
        o, h, l, c = bar["open"], bar["high"], bar["low"], bar["close"]
        up_move = h - o
        down_move = o - l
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

    # Agar tashqi server narx bermasa, fakt va oldingi qiymat farqidan yo'nalish chiqaramiz
    try:
        a_num = float(actual_val.replace("%", "").replace("K", "").replace("+", ""))
        p_num = float(prev_val.replace("%", "").replace("K", "").replace("+", ""))
        direction = "⬇️ PASTGA (SELL)" if a_num > p_num else "⬆️ TEPAGA (BUY)"
    except Exception:
        direction = "↕️ O'ZGARUVCHAN"
    return 0.0, 0.0, 0.0, 0.0, direction, 0.0, 0.0


async def sync_all_market_data() -> int:
    """Barcha 6 ta yangilik turi uchun 60 ta (5 yillik) tarix va XAU narxlarini bir zumda bazaga yozadi."""
    gold_bars = await fetch_gold_daily_bars()
    total_saved = 0

    async with aiosqlite.connect(DB_PATH) as db:
        for news_code, items in HISTORICAL_DATA.items():
            for event_date, actual_val, prev_val in items:
                bar = find_nearest_gold_bar(gold_bars, event_date)
                o, h, l, c, direction, pips_move, otkat_pct = calc_xau_stats(bar, actual_val, prev_val)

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
                        event_date,
                        actual_val,
                        prev_val,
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
    logger.info("Baza muvaffaqiyatli to'ldirildi: %d ta yozuv.", total_saved)
    return total_saved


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
        return "⚠️ GEMINI_API_KEY sozlanmagan. Railway Variables bo'limiga kalitni kiriting."
