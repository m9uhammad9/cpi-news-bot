"""Signal kanallarini tekshirgich (faqat admin).

Ochiq kanal postlarini t.me/s sahifasidan o'qiydi, XAUUSD signallarini jonli narxda kuzatadi va
o'chirilgan / o'zgartirilgan postlarni sanaydi. Natija postning birinchi ko'ringan matni bo'yicha hisoblanadi.
"""
import html
import logging
import re
from datetime import datetime, timedelta, timezone

import aiohttp
import aiosqlite

log = logging.getLogger("xauusd-bot.channels")

TS = "%Y-%m-%d %H:%M:%S"
PIP = 0.1
COST_PIPS = 1.6
EXPIRY = timedelta(hours=24)

GOLD = re.compile(r"xau|gold|oltin|олтин|золот|tilla", re.I)
BUY = re.compile(r"\b(buy|long|купить|покупка|sotib ol\w*)\b", re.I)
SELL = re.compile(r"\b(sell|short|продать|продажа|sot(?:ing|ish)?)\b", re.I)
NUM = r"(\d{1,5}(?:[.,]\d{1,2})?)"
SL_RE = re.compile(r"\b(?:sl|stop\s*loss|стоп(?:\s*лосс)?)\b[^\d\n]{0,12}" + NUM, re.I)
TP_RE = re.compile(r"\b(?:tp|take\s*profit|тейк(?:\s*профит)?)(?:\s*[1-9](?!\d))?[^\d\n]{0,12}" + NUM, re.I)
ENTRY_RE = re.compile(r"(?:\b(?:buy|sell|entry|kirish|вход)\b|@)(?:\s*(?:limit|stop|now|zone))?[^\d\n]{0,14}(\d{4,5}(?:[.,]\d{1,2})?)", re.I)


def channel_name(text: str) -> str | None:
    """Havola yoki @nom. Yopiq (taklif) havolalar qabul qilinmaydi."""
    m = re.fullmatch(r"(?:(?:https?://)?t(?:elegram)?\.me/(?:s/)?|@)?([A-Za-z][A-Za-z0-9_]{3,31})/?(?:\d+)?", text.strip())
    return m[1].lower() if m else None


def parse_signal(text: str) -> dict | None:
    """XAUUSD signali bo'lsa {side, entry|None, sl, tp} (narx yoki pip masofa), aks holda None."""
    if not GOLD.search(text):
        return None
    buy, sell = bool(BUY.search(text)), bool(SELL.search(text))
    sl, tp = SL_RE.search(text), TP_RE.search(text)
    if buy == sell or not sl or not tp:
        return None
    num = lambda s: float(s.replace(",", "."))
    entry = ENTRY_RE.search(SL_RE.sub(" ", TP_RE.sub(" ", text)))
    return {"side": "BUY" if buy else "SELL", "entry": num(entry[1]) if entry else None, "sl": num(sl[1]), "tp": num(tp[1])}


def levels(sig: dict, price: float):
    """(entry, sl, tp) narxlarda; mantiqsiz bo'lsa None."""
    sg = 1 if sig["side"] == "BUY" else -1
    entry = sig["entry"] or price
    if abs(entry - price) > 0.03 * price:
        return None
    sl = sig["sl"] if sig["sl"] >= 1000 else entry - sg * sig["sl"] * PIP
    tp = sig["tp"] if sig["tp"] >= 1000 else entry + sg * sig["tp"] * PIP
    return (entry, sl, tp) if sg * (entry - sl) > 0 and sg * (tp - entry) > 0 else None


def parse_page(page: str) -> list[dict]:
    out = []
    for block in page.split('data-post="')[1:]:
        m = re.match(r'[^"/]+/(\d+)"', block)
        when = re.search(r'<time datetime="([^"]+)" class="time"', block)
        if not m or not when:
            continue
        texts = re.findall(r'<div class="tgme_widget_message_text js-message_text"[^>]*>(.*?)</div>', block, re.S)
        text = re.sub(r"<br\s*/?>", "\n", texts[-1]) if texts else ""
        text = html.unescape(re.sub(r"<[^>]+>", "", text)).strip()
        ts = datetime.fromisoformat(when[1]).astimezone(timezone.utc).replace(tzinfo=None)
        out.append({"id": int(m[1]), "text": text, "ts": ts.strftime(TS)})
    return out


async def init(db_path: str):
    async with aiosqlite.connect(db_path) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS watch_channels (name TEXT PRIMARY KEY, added TEXT NOT NULL, "
                         "reported TEXT NOT NULL, checked TEXT)")
        await db.execute(
            "CREATE TABLE IF NOT EXISTS watch_posts (name TEXT, msg INTEGER, posted TEXT, text TEXT, "
            "deleted INTEGER NOT NULL DEFAULT 0, edited INTEGER NOT NULL DEFAULT 0, "
            "side TEXT, raw_entry REAL, raw_sl REAL, raw_tp REAL, entry REAL, sl REAL, tp REAL, "
            "status TEXT, pips REAL, start_side INTEGER, PRIMARY KEY (name, msg))"
        )
        cols = [r[1] for r in await (await db.execute("PRAGMA table_info(watch_channels)")).fetchall()]
        if "reported_week" not in cols:
            await db.execute("ALTER TABLE watch_channels ADD COLUMN reported_week TEXT")
        await db.execute("CREATE TABLE IF NOT EXISTS channel_access (user_id INTEGER PRIMARY KEY, label TEXT, granted TEXT NOT NULL)")
        await db.execute("CREATE TABLE IF NOT EXISTS tg_names (user_id INTEGER PRIMARY KEY, username TEXT NOT NULL)")
        await db.commit()


async def remember(db_path: str, uid: int, username: str | None):
    """Nik bo'yicha ruxsat berish uchun: botga yozganlarning niki saqlanadi."""
    async with aiosqlite.connect(db_path) as db:
        await db.execute("DELETE FROM tg_names WHERE user_id = ? OR username = ?", (uid, (username or "").lower()))
        if username:
            await db.execute("INSERT INTO tg_names VALUES (?, ?)", (uid, username.lower()))
        await db.commit()


async def find_user(db_path: str, text: str) -> tuple[int, str] | None:
    """ID yoki @nik -> (id, ko'rinadigan nom). Nik faqat botga yozgan odam uchun topiladi."""
    text = text.strip()
    if re.fullmatch(r"\d{5,15}", text):
        rows = await _rows(db_path, "SELECT username FROM tg_names WHERE user_id = ?", (int(text),))
        return int(text), f"@{rows[0]['username']}" if rows else text
    nick = text.lstrip("@").lower()
    rows = await _rows(db_path, "SELECT user_id FROM tg_names WHERE username = ?", (nick,))
    return (rows[0]["user_id"], f"@{nick}") if rows else None


async def allowed(db_path: str, uid: int) -> bool:
    return bool(await _rows(db_path, "SELECT 1 FROM channel_access WHERE user_id = ?", (uid,)))


async def grant(db_path: str, uid: int, label: str, now: datetime):
    async with aiosqlite.connect(db_path) as db:
        await db.execute("INSERT OR REPLACE INTO channel_access VALUES (?, ?, ?)", (uid, label, now.strftime(TS)))
        await db.commit()


async def revoke(db_path: str, uid: int) -> bool:
    async with aiosqlite.connect(db_path) as db:
        cur = await db.execute("DELETE FROM channel_access WHERE user_id = ?", (uid,))
        await db.commit()
    return bool(cur.rowcount)


async def access_list(db_path: str) -> list[dict]:
    return await _rows(db_path, "SELECT * FROM channel_access ORDER BY granted")


async def _rows(db_path: str, sql: str, args: tuple = ()) -> list[dict]:
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        return [dict(r) for r in await (await db.execute(sql, args)).fetchall()]


async def fetch(name: str) -> list[dict]:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        async with session.get(f"https://t.me/s/{name}", headers={"User-Agent": "Mozilla/5.0"},
                               allow_redirects=False) as r:
            if r.status != 200:
                return []
            return parse_page(await r.text())


async def add(db_path: str, name: str, now: datetime) -> str:
    if await _rows(db_path, "SELECT 1 FROM watch_channels WHERE name = ?", (name,)):
        return f"@{name} allaqachon kuzatuvda."
    posts = await fetch(name)
    if not posts:
        return f"@{name} o‘qilmadi. Faqat ochiq kanallar ishlaydi (havolasi t.me/nom ko‘rinishida, postlari brauzerda ko‘rinadigan)."
    async with aiosqlite.connect(db_path) as db:
        ts = now.strftime(TS)
        await db.execute("INSERT INTO watch_channels (name, added, reported, checked) VALUES (?, ?, ?, ?)", (name, ts, ts, ts))
        await db.commit()
    found = sum(1 for p in posts if parse_signal(p["text"]))
    return (f"✅ @{name} qo‘shildi. Tekshirishni boshladim: hozirdan keyingi signallar kuzatiladi, natija /kanal da.\n"
            f"Sahifadagi oxirgi {len(posts)} ta postdan {found} tasi signal sifatida o‘qildi."
            + ("" if found else "\n⚠️ Bu kanal signallari formatini o‘qiy olmayotgan bo‘lishim mumkin. Bitta signal namunasini menga ko‘rsating."))


async def remove(db_path: str, name: str) -> str:
    async with aiosqlite.connect(db_path) as db:
        cur = await db.execute("DELETE FROM watch_channels WHERE name = ?", (name,))
        await db.execute("DELETE FROM watch_posts WHERE name = ?", (name,))
        await db.commit()
    return f"@{name} o‘chirildi." if cur.rowcount else f"@{name} ro‘yxatda yo‘q."


async def apply_page(db_path: str, name: str, added: str, posts: list[dict]):
    """Sahifadagi holatni bazaga yozadi: yangi, o'zgargan va o'chirilgan postlar."""
    if not posts:
        return  # sahifa o'qilmasa hech narsani "o'chirilgan" demaymiz
    known = {r["msg"]: r for r in await _rows(db_path, "SELECT msg, text, deleted FROM watch_posts WHERE name = ?", (name,))}
    seen = {p["id"] for p in posts}
    low = min(seen)
    async with aiosqlite.connect(db_path) as db:
        for p in posts:
            old = known.get(p["id"])
            if old is None:
                if p["ts"] <= added:
                    continue
                s = parse_signal(p["text"]) or {}
                await db.execute(
                    "INSERT INTO watch_posts (name, msg, posted, text, side, raw_entry, raw_sl, raw_tp, status) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (name, p["id"], p["ts"], p["text"], s.get("side"), s.get("entry"), s.get("sl"), s.get("tp"),
                     "NEW" if s else None),
                )
            else:
                if old["text"] != p["text"]:
                    await db.execute("UPDATE watch_posts SET text = ?, edited = 1 WHERE name = ? AND msg = ?",
                                     (p["text"], name, p["id"]))
                if old["deleted"]:
                    await db.execute("UPDATE watch_posts SET deleted = 0 WHERE name = ? AND msg = ?", (name, p["id"]))
        for msg in known:
            if msg >= low and msg not in seen:
                await db.execute("UPDATE watch_posts SET deleted = 1 WHERE name = ? AND msg = ?", (name, msg))
        await db.commit()


async def poll(db_path: str, now: datetime):
    for ch in await _rows(db_path, "SELECT * FROM watch_channels"):
        try:
            await apply_page(db_path, ch["name"], ch["added"], await fetch(ch["name"]))
        except Exception as e:
            log.warning("Kanal o‘qilmadi (%s): %s", ch["name"], type(e).__name__)


async def track(db_path: str, bar: dict):
    """Har bir narx shami bilan ochiq signallarni yangilaydi."""
    rows = await _rows(db_path, "SELECT * FROM watch_posts WHERE status IN ('NEW', 'WAIT', 'OPEN')")
    if not rows:
        return
    h, l, c = bar["h"], bar["l"], bar["c"]
    async with aiosqlite.connect(db_path) as db:
        async def save(row, **f):
            cols = ", ".join(f"{k} = ?" for k in f)
            await db.execute(f"UPDATE watch_posts SET {cols} WHERE name = ? AND msg = ?",
                             (*f.values(), row["name"], row["msg"]))

        for r in rows:
            if bar["ts"] <= r["posted"]:
                continue
            old = datetime.strptime(bar["ts"], TS) - datetime.strptime(r["posted"], TS) >= EXPIRY
            buy = r["side"] == "BUY"
            sg = 1 if buy else -1
            status = r["status"]
            if status == "NEW":
                lv = levels({"side": r["side"], "entry": r["raw_entry"], "sl": r["raw_sl"], "tp": r["raw_tp"]}, bar["o"])
                if not lv:
                    await save(r, status="BAD")
                    continue
                entry, sl, tp = lv
                # kirish narxi bozordan 1$ dan uzoq bo'lsa, narx yetib borishini kutamiz
                if abs(entry - bar["o"]) <= 1.0:
                    status = "OPEN"
                else:
                    status = "WAIT"
                r.update(entry=entry, sl=sl, tp=tp, start_side=1 if bar["o"] > entry else -1)
                await save(r, entry=entry, sl=sl, tp=tp, status=status, start_side=r["start_side"])
            if status == "WAIT":
                if l <= r["entry"] <= h or (l - r["entry"]) * r["start_side"] < 0 < (h - r["entry"]) * r["start_side"] \
                        or (bar["o"] - r["entry"]) * r["start_side"] < 0:
                    status = "OPEN"
                    await save(r, status=status)
                    # shu shamning o'zida SL ga ham yetgan bo'lsa, zarar deb olinadi
                    if (l <= r["sl"]) if buy else (h >= r["sl"]):
                        await save(r, status="SL", pips=round(sg * (r["sl"] - r["entry"]) / PIP - COST_PIPS, 1))
                    continue
                if old:
                    await save(r, status="MISSED")
                continue
            if (l <= r["sl"]) if buy else (h >= r["sl"]):  # bir shamda ikkalasi ham bo'lsa SL
                await save(r, status="SL", pips=round(sg * (r["sl"] - r["entry"]) / PIP - COST_PIPS, 1))
            elif (h >= r["tp"]) if buy else (l <= r["tp"]):
                await save(r, status="TP", pips=round(sg * (r["tp"] - r["entry"]) / PIP - COST_PIPS, 1))
            elif old:
                await save(r, status="EXP", pips=round(sg * (c - r["entry"]) / PIP - COST_PIPS, 1))
        await db.commit()


async def report(db_path: str, days: int | None = None, now: datetime | None = None) -> str:
    """days berilsa, faqat shu davrda chiqqan postlar hisoblanadi."""
    since = (now - timedelta(days=days)).strftime(TS) if days else ""
    chans = await _rows(db_path, "SELECT * FROM watch_channels ORDER BY added")
    if not chans:
        return ("🔎 <b>Kanal tekshirgich</b> (yopiq bo‘lim)\n\nQo‘shish: kanal havolasini shu yerga yuboring (https://t.me/kanal_nomi)\n"
                "O‘chirish: <code>/kanal ochir kanal_nomi</code>\nNatija: <code>/kanal</code>")
    stats = []
    for ch in chans:
        p = await _rows(db_path, "SELECT * FROM watch_posts WHERE name = ? AND posted >= ?", (ch["name"], since))
        sig = [r for r in p if r["side"]]
        n = {k: sum(r["status"] == k for r in sig) for k in ("TP", "SL", "EXP", "OPEN", "NEW", "WAIT", "MISSED", "BAD")}
        closed = [r for r in sig if r["pips"] is not None]
        wins = sum(r["pips"] > 0 for r in closed)
        net = round(sum(r["pips"] for r in closed), 1)
        stats.append((net, ch, n, len(sig), len(closed), wins,
                      sum(r["deleted"] for r in p), sum(r["deleted"] for r in sig), sum(r["edited"] for r in sig)))
    stats.sort(key=lambda s: -s[0])
    period = {7: "1 haftalik", 30: "1 oylik"}.get(days, "barcha davr")
    lines = [f"🔎 <b>Kanal tekshirgich</b> (yopiq bo‘lim), {period} natija"]
    for i, (net, ch, n, total, closed, wins, gone, gone_sig, edited) in enumerate(stats, 1):
        rate = f"{100 * wins / closed:.0f}%" if closed else "–"
        lines.append(
            f"\n<b>{i}. @{ch['name']}</b> ({ch['added'][:10]} dan)\n"
            f"Signal: {total} · yopilgan: {closed} · ochiq/kutilyapti: {n['OPEN'] + n['NEW'] + n['WAIT']}\n"
            f"TP: {n['TP']} · SL: {n['SL']} · muddati tugagan: {n['EXP']} · narx yetmagan: {n['MISSED']} · xato darajali: {n['BAD']}\n"
            f"Foydali: <b>{rate}</b> · natija: <b>{net:+.1f} pips</b> (0.01 lotda {net * 0.1:+.2f}$)\n"
            f"O‘chirilgan signal: {gone_sig} (jami post: {gone}) · o‘zgartirilgan signal: {edited}"
        )
    if any(s[4] < 20 for s in stats):
        lines.append("\n⚠️ 20 tadan kam yopilgan signal bilan kanalga baho berib bo‘lmaydi.")
    lines.append("Faqat TP1 hisoblanadi; 1.6 pips spred ayirilgan.")
    return "\n".join(lines)


async def due_reports(db_path: str, now: datetime) -> list[str]:
    """Haftada bir marta haftalik, 30 kunda bir marta oylik hisobot."""
    out = []
    for days, col in ((7, "reported_week"), (30, "reported")):
        limit = (now - timedelta(days=days)).strftime(TS)
        if not await _rows(db_path, f"SELECT 1 FROM watch_channels WHERE COALESCE({col}, added) <= ?", (limit,)):
            continue
        out.append(await report(db_path, days, now))
        async with aiosqlite.connect(db_path) as db:
            await db.execute(f"UPDATE watch_channels SET {col} = ?", (now.strftime(TS),))
            await db.commit()
    return out
