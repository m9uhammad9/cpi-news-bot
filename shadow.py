"""Yashirin sinov: ikki signal qoidasi jonli narxda yonma-yon hisoblanadi.

Hech kimga signal yubormaydi va haqiqiy signallarga ta'sir qilmaydi; natijani faqat admin /sinov da ko'radi.
"""
from datetime import datetime, timedelta

import aiosqlite

TS = "%Y-%m-%d %H:%M:%S"
SPREAD_PIPS = 1.6

# nom: (sarlavha, TP pips, qat'iy SL pips yoki None = signalniki, trend filtri)
VARIANTS = {
    "old": ("Hozirgi qoida (TP 100)", 100, None, False),
    "new": ("Yangi qoida (trend, SL 30, TP 50)", 50, 30, True),
}

_cfg: dict = {}


async def init(db_path: str, **cfg):
    """cfg: pip, max_min, cooldown_min, max_day, max_sl_day, be_arm, be_pull, utc_offset."""
    _cfg.update(cfg, db=db_path)
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """CREATE TABLE IF NOT EXISTS shadow_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                variant TEXT NOT NULL, side TEXT NOT NULL,
                entry REAL NOT NULL, sl REAL NOT NULL, tp REAL NOT NULL,
                created_at TEXT NOT NULL, day TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN', pips REAL,
                be INTEGER NOT NULL DEFAULT 0, mfe REAL, closed_at TEXT)"""
        )
        await db.commit()


def _parse(s: str) -> datetime:
    return datetime.strptime(s, TS)


def _day(ts: str) -> str:
    # bar vaqti UTC; kunlik limitlar mahalliy kun bo'yicha
    return (_parse(ts) + _cfg["utc_offset"]).strftime("%Y-%m-%d")


async def track(bar: dict):
    """Ochiq sinov signallarini yangi bar bilan yopadi (asosiy bot bilan bir xil BE va muddat)."""
    pip = _cfg["pip"]
    h, l, c = bar["h"], bar["l"], bar["c"]
    async with aiosqlite.connect(_cfg["db"]) as db:
        db.row_factory = aiosqlite.Row
        rows = await (await db.execute("SELECT * FROM shadow_signals WHERE status='OPEN'")).fetchall()
        for s in rows:
            if bar["ts"] <= s["created_at"]:
                continue
            buy = s["side"] == "BUY"
            sg = 1 if buy else -1
            stop = s["entry"] if s["be"] else s["sl"]
            status = price = None
            if (l <= stop) if buy else (h >= stop):
                status, price = ("BE" if s["be"] else "SL"), stop
            elif (h >= s["tp"]) if buy else (l <= s["tp"]):
                status, price = "TP", s["tp"]
            elif (_parse(bar["ts"]) - _parse(s["created_at"])).total_seconds() >= _cfg["max_min"] * 60:
                status, price = "EXP", c
            if status:
                pips = round(sg * (price - s["entry"]) / pip - SPREAD_PIPS, 1)
                await db.execute(
                    "UPDATE shadow_signals SET status=?, pips=?, closed_at=? WHERE id=?",
                    (status, pips, bar["ts"], s["id"]),
                )
                continue
            if not s["be"]:
                extreme = h if buy else l
                prev = s["mfe"] if s["mfe"] is not None else s["entry"]
                mfe = max(prev, extreme) if buy else min(prev, extreme)
                be = int(abs(mfe - s["entry"]) / pip >= _cfg["be_arm"] and sg * (mfe - c) / pip >= _cfg["be_pull"])
                await db.execute("UPDATE shadow_signals SET mfe=?, be=? WHERE id=?", (mfe, be, s["id"]))
        await db.commit()


def _ema(values: list[float], n: int) -> float:
    e = values[0]
    for v in values[1:]:
        e += (v - e) * 2 / (n + 1)
    return e


async def _with_trend(side: str) -> bool:
    async with aiosqlite.connect(_cfg["db"]) as db:
        rows = await (await db.execute("SELECT c FROM bars ORDER BY ts DESC LIMIT 1500")).fetchall()
    closes = [r[0] for r in reversed(rows)]
    if len(closes) < 200:
        return False
    c, fast, slow = closes[-1], _ema(closes, 50), _ema(closes, 200)
    return c > fast > slow if side == "BUY" else c < fast < slow


async def enter(det: dict, bar_ts: str):
    """detect_signal natijasini har bir variantning o'z cheklovlari bilan yozadi."""
    pip = _cfg["pip"]
    day = _day(bar_ts)
    for name, (_, tp_pips, sl_fixed, trend) in VARIANTS.items():
        if trend and not await _with_trend(det["side"]):
            continue
        async with aiosqlite.connect(_cfg["db"]) as db:
            db.row_factory = aiosqlite.Row
            busy = await (
                await db.execute("SELECT 1 FROM shadow_signals WHERE variant=? AND status='OPEN'", (name,))
            ).fetchone()
            today = await (
                await db.execute(
                    "SELECT status, created_at FROM shadow_signals WHERE variant=? AND day=?", (name, day)
                )
            ).fetchall()
            if busy or len(today) >= _cfg["max_day"] or sum(r["status"] == "SL" for r in today) >= _cfg["max_sl_day"]:
                continue
            if today:
                last = max(_parse(r["created_at"]) for r in today)
                if _parse(bar_ts) - last < timedelta(minutes=_cfg["cooldown_min"]):
                    continue
            sg = 1 if det["side"] == "BUY" else -1
            entry = det["entry"]
            await db.execute(
                "INSERT INTO shadow_signals (variant, side, entry, sl, tp, created_at, day) VALUES (?,?,?,?,?,?,?)",
                (
                    name,
                    det["side"],
                    entry,
                    round(entry - sg * (sl_fixed or det["sl_pips"]) * pip, 2),
                    round(entry + sg * tp_pips * pip, 2),
                    bar_ts,
                    day,
                ),
            )
            await db.commit()


async def report() -> str:
    lines = ["🧪 <b>Yashirin sinov</b> (faqat admin ko‘radi)"]
    async with aiosqlite.connect(_cfg["db"]) as db:
        first = (await (await db.execute("SELECT MIN(day) FROM shadow_signals")).fetchone())[0]
        if not first:
            return lines[0] + "\n\nHali signal yo‘q. Bozor ochiq va savdo soatlarida yig‘iladi."
        lines.append(f"Boshlangan: {first}")
        for name, (title, *_) in VARIANTS.items():
            rows = await (
                await db.execute("SELECT status, pips FROM shadow_signals WHERE variant=?", (name,))
            ).fetchall()
            n = {k: sum(r[0] == k for r in rows) for k in ("TP", "SL", "BE", "EXP", "OPEN")}
            net = round(sum(r[1] or 0 for r in rows), 1)
            lines.append(
                f"\n<b>{title}</b>\n"
                f"Signallar: {len(rows)} (ochiq: {n['OPEN']})\n"
                f"TP: {n['TP']} · SL: {n['SL']} · BE: {n['BE']} · Muddati tugagan: {n['EXP']}\n"
                f"Natija: <b>{net:+.1f} pips</b> (0.01 lotda {net * 0.1:+.2f}$)"
            )
    lines.append("\nSpred 1.6 pips har bir savdodan ayirilgan. Bu simulyatsiya, broker hisobi emas.")
    return "\n".join(lines)
