"""
billing.py - tariflar, to'lov va obuna. Hammasi bot ichida, kanal shart emas.

To'lov oqimi:
  1) Foydalanuvchi tarifni tanlaydi -> bot to'lov rekvizitlarini ko'rsatadi (PAY_DETAILS)
  2) Foydalanuvchi chekni (skrinshot) botga yuboradi
  3) Chek adminga keladi: [✅ Tasdiqlash] [❌ Rad etish]
  4) Tasdiqlansa obuna avtomatik yoqiladi va foydalanuvchiga xabar boradi

Admin buyruqlari:
  /grant 123456789 PRO     - qo'lda obuna berish (START / PRO / VIP)
  /subs                    - faol obunachilar soni
"""
import datetime as dt
import html
import os

import aiosqlite
from aiogram import Router, Bot, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
)

DB = os.getenv("BILLING_DB_PATH", "billing.db")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.lstrip("-").isdigit()} or {6328362853}
# Railway Variables: PAY_DETAILS = "Karta: 8600 ... (Ism Familiya)\nUSDT TRC20: T..."
PAY_DETAILS = os.getenv("PAY_DETAILS", "").replace("\\n", "\n").strip()

PLANS = {
    "START": {"name": "Start", "days": 30, "price": 14, "period": "1 oy",
              "features": "News signallari, kuniga 5 tagacha"},
    "PRO": {"name": "Pro", "days": 90, "price": 34, "period": "3 oy",
            "features": "Kuniga 7 tagacha signal + news oldidan AI sabab + haftalik statistika (/week)"},
    "VIP": {"name": "VIP", "days": 180, "price": 79, "period": "6 oy",
            "features": "Kuniga 10 tagacha signal + birinchi bo'lib yuboriladi + lot hisoblagich (/lot)"},
}

router = Router()


class PayState(StatesGroup):
    waiting_receipt = State()


def now() -> dt.datetime:
    return dt.datetime.utcnow().replace(microsecond=0)


# ---------------------------------------------------------------- DB
async def init_db():
    async with aiosqlite.connect(DB) as db:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS subs(
            user_id INTEGER PRIMARY KEY, plan TEXT, expires_at TEXT);
        CREATE TABLE IF NOT EXISTS payments(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, plan TEXT,
            status TEXT DEFAULT 'PENDING', created_at TEXT, file_uid TEXT);
        """)
        try:
            await db.execute("ALTER TABLE payments ADD COLUMN file_uid TEXT")
        except Exception:
            pass
        await db.commit()


async def get_sub(uid: int) -> dict | None:
    """Faol obuna bo'lsa {'plan','expires_at'}, aks holda None. Adminlar doim VIP hisoblanadi."""
    if uid in ADMIN_IDS:
        return {"plan": "VIP", "expires_at": dt.datetime(2099, 12, 31), "admin": True}
    async with aiosqlite.connect(DB) as db:
        row = await (await db.execute(
            "SELECT plan, expires_at FROM subs WHERE user_id=?", (uid,))).fetchone()
    if not row:
        return None
    exp = dt.datetime.fromisoformat(row[1])
    return {"plan": row[0], "expires_at": exp} if exp > now() else None


def expiry_text(sub: dict) -> str:
    return "cheksiz (admin)" if sub.get("admin") else f"{sub['expires_at']:%Y-%m-%d} gacha"


async def active_ids() -> set[int]:
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute(
            "SELECT user_id FROM subs WHERE expires_at > ?", (now().isoformat(),))).fetchall()
    return {r[0] for r in rows}


async def active_plans() -> dict[int, str]:
    """{user_id: plan_key} faqat faol obunalar."""
    async with aiosqlite.connect(DB) as db:
        rows = await (await db.execute(
            "SELECT user_id, plan FROM subs WHERE expires_at > ?", (now().isoformat(),))).fetchall()
    return {r[0]: r[1] for r in rows}


async def grant(uid: int, plan_key: str) -> dt.datetime:
    """Obuna beradi. Faol obuna bo'lsa, tugash sanasiga qo'shib uzaytiradi."""
    plan = PLANS[plan_key]
    cur = await get_sub(uid)
    start = cur["expires_at"] if cur else now()
    exp = start + dt.timedelta(days=plan["days"])
    async with aiosqlite.connect(DB) as db:
        await db.execute(
            "INSERT INTO subs(user_id, plan, expires_at) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET plan=excluded.plan, expires_at=excluded.expires_at",
            (uid, plan_key, exp.isoformat()))
        await db.commit()
    return exp


# ---------------------------------------------------------------- UI
def tariffs_text() -> str:
    lines = ["💎 <b>Gold signal tariflari</b>\n"]
    for p in PLANS.values():
        per_month = p["price"] / (p["days"] / 30)
        lines.append(f"• <b>{p['name']}</b> — {p['period']}: <b>${p['price']}</b> (oyiga ≈ ${per_month:.1f})\n   {p['features']}")
    lines.append("\nBarcha tariflarga muhim USD news'lar bo'yicha signal keladi. Signal soni kunlik "
                 "<i>maksimum</i>, haqiqiy soni bozordagi news'larga bog'liq. Natija (TP/SL) kafolatlanmaydi.")
    lines.append("Signallar to'g'ridan-to'g'ri shu bot ichiga keladi, kanalga kirish shart emas.")
    lines.append("Obunani uzaytirish uchun ham tarifni shu yerdan tanlang.")
    return "\n".join(lines)


def tariffs_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"{p['name']} — ${p['price']} / {p['period']}", callback_data=f"buy:{k}")]
        for k, p in PLANS.items()
    ])


# ---------------------------------------------------------------- to'lov oqimi
MAX_PENDING_PER_USER = 3


def _review_kb(pid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"pay_ok:{pid}"),
        InlineKeyboardButton(text="❌ Rad etish", callback_data=f"pay_no:{pid}"),
    ]])


@router.callback_query(F.data.startswith("buy:"))
async def on_buy(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":")[1]
    plan = PLANS.get(key)
    await cb.answer()
    if not plan:
        return
    async with aiosqlite.connect(DB) as db:
        pend = (await (await db.execute(
            "SELECT COUNT(*) FROM payments WHERE user_id=? AND status='PENDING'",
            (cb.from_user.id,))).fetchone())[0]
        if pend >= MAX_PENDING_PER_USER:
            return await cb.message.answer("Sizda tekshirilayotgan so'rovlar bor. Admin javobini kuting.")
        cur = await db.execute(
            "INSERT INTO payments(user_id, plan, status, created_at) VALUES(?,?,?,?)",
            (cb.from_user.id, key, "AWAITING", now().isoformat()))
        pid = cur.lastrowid
        await db.commit()
    await state.set_state(PayState.waiting_receipt)
    await state.update_data(plan=key, pid=pid)
    pay = PAY_DETAILS or "To'lov rekvizitlari hali kiritilmagan. Admin bilan bog'laning."
    await cb.message.answer(
        f"✅ Tanlandi: <b>{plan['name']}</b> — <b>${plan['price']}</b> / {plan['period']}\n\n"
        f"💳 <b>To'lov rekvizitlari:</b>\n{html.escape(pay)}\n\n"
        f"🔖 To'lov izohiga shu kodni yozing: <b>P{pid}</b>\n\n"
        "To'lovdan so'ng <b>chekni (skrinshot) rasm qilib shu yerga yuboring</b>. Chekda summa, sana va "
        "kod ko'rinishi kerak. Admin to'lov hisobiga tushganini tekshirib, obunani yoqadi.\n"
        "Bekor qilish: /cancel",
        parse_mode="HTML",
    )


@router.message(Command("cancel"))
async def on_cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Bekor qilindi.")


@router.message(PayState.waiting_receipt, F.photo | F.document)
async def on_receipt(m: Message, state: FSMContext):
    data = await state.get_data()
    key, pid = data.get("plan"), data.get("pid")
    await state.clear()
    plan = PLANS.get(key)
    if not plan or not pid:
        return await m.answer("Xatolik, tarifni qaytadan tanlang.")
    file_uid = m.photo[-1].file_unique_id if m.photo else m.document.file_unique_id
    async with aiosqlite.connect(DB) as db:
        dup = await (await db.execute(
            "SELECT id FROM payments WHERE file_uid=? AND id!=? AND status IN ('PENDING','APPROVED')",
            (file_uid, pid))).fetchone()
        if dup:
            await db.execute("UPDATE payments SET status='REJECTED', file_uid=? WHERE id=?", (file_uid, pid))
            await db.commit()
        else:
            await db.execute(
                "UPDATE payments SET status='PENDING', file_uid=? WHERE id=? AND status='AWAITING'",
                (file_uid, pid))
            await db.commit()
    if dup:
        for admin in ADMIN_IDS:
            try:
                await m.bot.send_message(
                    admin, f"⚠️ Takroriy chek avtomatik rad etildi: foydalanuvchi {m.from_user.id} "
                           f"@{m.from_user.username or '-'}, P{pid} (avval P{dup[0]} da yuborilgan).")
            except Exception:
                pass
        return await m.answer("❌ Bu chek avval yuborilgan, qabul qilinmaydi. Yangi to'lov cheki yuboring.")
    caption = (f"💳 To'lov so'rovi P{pid}\nFoydalanuvchi: {m.from_user.id} @{m.from_user.username or '-'}\n"
               f"Tarif: {plan['name']} — kutilayotgan summa ${plan['price']} / {plan['period']}\n"
               f"Izoh kodi: P{pid}\n\n"
               "⚠️ Bot chekning haqiqiyligini tekshira olmaydi. Pul hisobingizga tushganini "
               "o'zingiz tekshirib, keyin tasdiqlang.")
    for admin in ADMIN_IDS:
        try:
            await m.copy_to(admin, caption=caption, reply_markup=_review_kb(pid))
        except Exception:
            pass
    await m.answer("📨 Chek adminga yuborildi. Pul hisobga tushganini tekshirgach, obunangiz yoqiladi.")


@router.message(PayState.waiting_receipt, F.text & ~F.text.startswith("/"))
async def on_receipt_wrong(m: Message):
    await m.answer("Iltimos, to'lov chekini rasm (skrinshot) qilib yuboring. Bekor qilish: /cancel")


async def _finish(cb: CallbackQuery, bot: Bot, approve: bool):
    if cb.from_user.id not in ADMIN_IDS:
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    pid = int(cb.data.split(":")[1])
    async with aiosqlite.connect(DB) as db:
        row = await (await db.execute(
            "SELECT user_id, plan, status FROM payments WHERE id=?", (pid,))).fetchone()
        if not row or row[2] != "PENDING":
            return await cb.answer("Bu so'rov allaqachon ko'rilgan.", show_alert=True)
        uid, key, _ = row
        await db.execute("UPDATE payments SET status=? WHERE id=?",
                         ("APPROVED" if approve else "REJECTED", pid))
        await db.commit()
    if approve:
        exp = await grant(uid, key)
        text = (f"✅ To'lov tasdiqlandi! <b>{PLANS[key]['name']}</b> obunangiz {exp:%Y-%m-%d} gacha faol.\n"
                "Gold signallar news'dan oldin shu bot ichiga keladi.")
        mark = "✅ TASDIQLANDI"
    else:
        text = "❌ To'lovingiz tasdiqlanmadi. Savol bo'lsa admin bilan bog'laning."
        mark = "❌ RAD ETILDI"
    try:
        await bot.send_message(uid, text, parse_mode="HTML")
    except Exception:
        pass
    try:
        await cb.message.edit_caption(caption=(cb.message.caption or "") + f"\n\n{mark}")
    except Exception:
        pass
    await cb.answer(mark)


@router.callback_query(F.data.startswith("pay_ok:"))
async def pay_ok(cb: CallbackQuery):
    """Birinchi bosish: ikkinchi tasdiq so'raydi (xato bosib yuborishdan saqlaydi)."""
    if cb.from_user.id not in ADMIN_IDS:
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    pid = int(cb.data.split(":")[1])
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Ha, pul hisobimga tushdi", callback_data=f"pay_yes:{pid}"),
        InlineKeyboardButton(text="↩️ Orqaga", callback_data=f"pay_back:{pid}"),
    ]])
    try:
        await cb.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass
    await cb.answer("Avval to'lov hisobingizga tushganini tekshiring!", show_alert=True)


@router.callback_query(F.data.startswith("pay_back:"))
async def pay_back(cb: CallbackQuery):
    if cb.from_user.id not in ADMIN_IDS:
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    pid = int(cb.data.split(":")[1])
    try:
        await cb.message.edit_reply_markup(reply_markup=_review_kb(pid))
    except Exception:
        pass
    await cb.answer()


@router.callback_query(F.data.startswith("pay_yes:"))
async def pay_yes(cb: CallbackQuery, bot: Bot):
    await _finish(cb, bot, True)


@router.callback_query(F.data.startswith("pay_no:"))
async def pay_no(cb: CallbackQuery, bot: Bot):
    await _finish(cb, bot, False)


# ---------------------------------------------------------------- admin buyruqlari
@router.message(Command("grant"))
async def cmd_grant(m: Message, bot: Bot):
    if m.from_user.id not in ADMIN_IDS:
        return
    try:
        _, uid, key = m.text.split()
        key = key.upper()
        assert key in PLANS
        exp = await grant(int(uid), key)
    except Exception:
        return await m.answer("Format: /grant 123456789 PRO   (START / PRO / VIP)")
    await m.answer(f"✅ {uid} ga {key} berildi, {exp:%Y-%m-%d} gacha.")
    try:
        await bot.send_message(int(uid), f"✅ {PLANS[key]['name']} obunangiz {exp:%Y-%m-%d} gacha faol.")
    except Exception:
        pass


@router.message(Command("subs"))
async def cmd_subs(m: Message):
    if m.from_user.id in ADMIN_IDS:
        await m.answer(f"Faol obunachilar: {len(await active_ids())}")
