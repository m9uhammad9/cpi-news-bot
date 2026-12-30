"""Ulangan MT5 hisobdagi robot savdolari: statistika va ro'yxat. Faqat haqiqiy savdolar."""
import time
from datetime import datetime, timedelta, timezone

import mt5_cloud as cloud

TTL = 30  # soniya
HISTORY_DAYS = 365
_cache: dict[tuple, tuple[float, dict]] = {}


def closed_trades(deals: list[dict], magic: int) -> list[dict]:
    """Deallar -> yopilgan savdolar (foyda komissiya va svop bilan). Eskisidan yangisiga."""
    positions: dict[str, list[dict]] = {}
    for d in deals:
        if d.get("positionId") and d.get("type") in ("DEAL_TYPE_BUY", "DEAL_TYPE_SELL"):
            positions.setdefault(str(d["positionId"]), []).append(d)
    out = []
    for group in positions.values():
        opened = [d for d in group if d.get("entryType") == "DEAL_ENTRY_IN"]
        closed = [d for d in group if d.get("entryType") in ("DEAL_ENTRY_OUT", "DEAL_ENTRY_OUT_BY")]
        if not opened or not closed or opened[0].get("magic") != magic:
            continue
        # qisman yopilgan savdo hali ochiq
        if sum(d.get("volume", 0) for d in closed) < sum(d.get("volume", 0) for d in opened) - 1e-9:
            continue
        out.append({
            "side": "BUY" if opened[0]["type"] == "DEAL_TYPE_BUY" else "SELL",
            "symbol": opened[0].get("symbol", ""),
            "lot": sum(d.get("volume", 0) for d in opened),
            "time": max(_when(d["time"]) for d in closed),
            "profit": round(sum(d.get("profit", 0) + d.get("commission", 0) + d.get("swap", 0) for d in group), 2),
        })
    return sorted(out, key=lambda t: t["time"])


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def summary(trades: list[dict]) -> dict:
    n = len(trades)
    profits = [t["profit"] for t in trades]
    return {
        "count": n,
        "win": round(100 * sum(p > 0 for p in profits) / n, 1) if n else None,
        "profit": round(sum(profits), 2),
        "lots": round(sum(t["lot"] for t in trades), 2),
        "avg": round(sum(profits) / n, 2) if n else None,
        "min": min(profits) if n else None,
        "max": max(profits) if n else None,
    }


def periods(trades: list[dict], tz) -> dict:
    today = datetime.now(tz).date()
    since = {"day": today, "week": today - timedelta(days=today.weekday()), "month": today.replace(day=1)}
    out = {k: summary([t for t in trades if t["time"].astimezone(tz).date() >= v]) for k, v in since.items()}
    out["all"] = summary(trades)
    return out


async def load(row: dict, magic: int, tz) -> dict | None:
    """None: MetaApi javob bermadi."""
    key = (row["account_id"], magic)
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < TTL:
        return hit[1]
    base = f"{cloud.CLIENT_URL.format(region=row['region'])}/users/current/accounts/{row['account_id']}"
    now = datetime.now(timezone.utc)
    start, end = (t.strftime("%Y-%m-%dT%H:%M:%S.000Z") for t in (now - timedelta(days=HISTORY_DAYS), now + timedelta(days=1)))
    deals: list[dict] = []
    async with cloud._session() as session:
        for offset in range(0, 10000, 1000):
            status, page = await cloud._request(
                session, "GET", f"{base}/history-deals/time/{start}/{end}?offset={offset}&limit=1000")
            if status != 200 or not isinstance(page, list):
                return None
            deals += page
            if len(page) < 1000:
                break
        status, positions = await cloud._request(session, "GET", base + "/positions")
        if status != 200 or not isinstance(positions, list):
            return None
        status, info = await cloud._request(session, "GET", base + "/account-information")
        equity = info.get("equity") if status == 200 and isinstance(info, dict) else None
    trades = closed_trades(deals, magic)
    data = {
        "equity": equity,
        "stats": periods(trades, tz),
        "trades": [
            {"side": t["side"], "symbol": t["symbol"], "lot": t["lot"], "profit": t["profit"],
             "time": t["time"].astimezone(tz).strftime("%d.%m %H:%M")}
            for t in reversed(trades[-15:])
        ],
        "open": [
            {"side": "BUY" if p.get("type") == "POSITION_TYPE_BUY" else "SELL", "symbol": p.get("symbol", ""),
             "lot": p.get("volume"), "profit": round(p.get("profit", 0), 2)}
            for p in positions if p.get("magic") == magic
        ],
    }
    _cache[key] = (time.monotonic(), data)
    return data
