"""
econ_calendar.py - iqtisodiy kalendarni avtomatik oladi (qo'lda news qo'shish shart emas).

Manba: Forex Factory'ning ochiq haftalik JSON fayli (nfs.faireconomy.media).
Faqat joriy hafta beradi va tez-tez so'rasangiz cheklaydi, shuning uchun bot uni
bir necha soatda bir marta oladi. Faqat USD va High (muhim) news'lar olinadi.
"""
import datetime as dt
import logging

import aiohttp

FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


def pretty_name(title: str) -> str:
    t = title.lower()
    if "core cpi" in t:
        return "Core CPI"
    if "cpi" in t:
        return "CPI"
    if "non-farm" in t or "nfp" in t:
        return "NFP"
    if "fomc" in t or "federal funds rate" in t:
        return "FOMC"
    if "ppi" in t:
        return "PPI"
    if "gdp" in t:
        return "GDP"
    return title.strip()


async def fetch_events() -> list[tuple[str, dt.datetime]]:
    """[(nom, UTC vaqt)] - USD va High impact, bir xil vaqtdagilar bittaga birlashtiriladi."""
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.get(FEED_URL, headers={"User-Agent": "Mozilla/5.0"}) as r:
            if r.status != 200:
                raise RuntimeError(f"calendar HTTP {r.status}")
            data = await r.json(content_type=None)

    out: dict[dt.datetime, str] = {}
    for it in data:
        try:
            if it.get("country") != "USD" or it.get("impact") != "High":
                continue
            ts = dt.datetime.fromisoformat(it["date"]).astimezone(dt.timezone.utc).replace(tzinfo=None)
            name = pretty_name(it.get("title", "NEWS"))
            if ts in out:
                # bir vaqtda bir nechta (masalan CPI + Core CPI): nomlarni birlashtiramiz
                if name not in out[ts].split(" + "):
                    out[ts] += f" + {name}"
            else:
                out[ts] = name
        except Exception as e:
            logging.debug("calendar item skip: %s", e)
    return sorted(((n, ts) for ts, n in out.items()), key=lambda x: x[1])
