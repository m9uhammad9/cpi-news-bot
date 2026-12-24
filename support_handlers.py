import html
import logging
import re
import time

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

logger = logging.getLogger("xauusd-bot.support")

SUPPORT_LABEL = "Admin bilan bog‘lanish"
SUPPORT_ASK_CB = "sup:ask"
SUPPORT_TTL_SEC = 900  # 15 daqiqa savol kutish rejimi

_support_waiting: dict[int, float] = {}


def is_support_waiting(uid: int) -> bool:
    return time.monotonic() < _support_waiting.get(uid, 0.0)


def support_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✍️ Xabar yozish", callback_data=SUPPORT_ASK_CB)]
        ]
    )


def _extract_reply_target_uid(msg: Message | None) -> int | None:
    if not msg:
        return None
    if msg.forward_from and not msg.forward_from.is_bot:
        return msg.forward_from.id
    blob = "\n".join(filter(None, [msg.text, msg.caption]))
    match = re.search(r"ID[:\s#]*(\d{5,})", blob)
    return int(match.group(1)) if match else None


async def _has_pending_payment_photo(db_path: str, uid: int) -> bool:
    try:
        async with aiosqlite.connect(db_path) as db:
            cur = await db.execute(
                "SELECT 1 FROM payments WHERE user_id = ? AND status = 'wait' LIMIT 1",
                (uid,),
            )
            return (await cur.fetchone()) is not None
    except Exception as exc:
        logger.warning("PENDING_PAYMENT_CHECK_FAIL uid=%s err=%s", uid, exc)
        return False


def register_support_handlers(
    dp: Dispatcher,
    bot: Bot,
    admin_ids: set[int],
    db_path: str,
    send_safe_html,
    qa_handler,
) -> None:
    @dp.message(F.text.contains(SUPPORT_LABEL))
    async def support_menu(message: Message):
        if not message.from_user:
            return
        _support_waiting[message.from_user.id] = time.monotonic() + SUPPORT_TTL_SEC
        await send_safe_html(
            message,
            "💬 Savol, to‘lov yoki chek bo‘yicha xabaringizni shu yerga yozing — "
            "bot orqali adminga yuboriladi. Admin javobi shu botga keladi.",
            reply_markup=support_kb(),
        )

    @dp.callback_query(F.data == SUPPORT_ASK_CB)
    async def support_ask_cb(callback: CallbackQuery):
        await callback.answer()
        if not callback.message or not callback.from_user:
            return
        _support_waiting[callback.from_user.id] = time.monotonic() + SUPPORT_TTL_SEC
        await send_safe_html(
            callback.message,
            "✍️ Xabaringizni yozing (matn yoki rasm). Admin javobi shu botga keladi.",
        )

    @dp.message(F.reply_to_message)
    async def admin_reply_to_user(message: Message):
        if not message.from_user or message.from_user.id not in admin_ids:
            return
        target_uid = _extract_reply_target_uid(message.reply_to_message)
        if not target_uid:
            return
        try:
            if message.photo:
                cap = "💬 <b>Admin javobi:</b>"
                if message.caption:
                    cap += f"\n{html.escape(message.caption)}"
                await bot.send_photo(
                    target_uid,
                    message.photo[-1].file_id,
                    caption=cap,
                    parse_mode="HTML",
                )
            elif message.text:
                await bot.send_message(
                    target_uid,
                    f"💬 <b>Admin javobi:</b>\n{html.escape(message.text)}",
                    parse_mode="HTML",
                )
            else:
                await bot.copy_message(target_uid, message.chat.id, message.message_id)
            await send_safe_html(message, f"✅ Javob yuborildi (ID <code>{target_uid}</code>).")
        except Exception as exc:
            logger.error("ADMIN_REPLY_FAIL target=%s err=%s", target_uid, exc)
            await send_safe_html(message, "⚠️ Mijozga javob yuborib bo‘lmadi.")

    @dp.message(F.text | F.photo)
    async def support_or_qa(message: Message):
        if not message.from_user:
            return
        uid = message.from_user.id

        exp = _support_waiting.get(uid, 0.0)
        if time.monotonic() < exp:
            _support_waiting.pop(uid, None)
            if not admin_ids:
                await send_safe_html(message, "⚠️ ADMIN_IDS sozlanmagan.")
                return
            who = html.escape(message.from_user.full_name or str(uid))
            uname = f" @{html.escape(message.from_user.username)}" if message.from_user.username else ""
            header = f"💬 <b>Mijoz murojaati</b> · {who}{uname} · ID <code>{uid}</code>"
            sent_ok = 0
            last_err = ""
            for admin_id in admin_ids:
                try:
                    if message.photo:
                        cap = header + (f"\n\n{html.escape(message.caption)}" if message.caption else "")
                        await bot.send_photo(admin_id, message.photo[-1].file_id, caption=cap, parse_mode="HTML")
                    else:
                        await bot.send_message(
                            admin_id,
                            f"{header}\n\n{html.escape(message.text or '')}",
                            parse_mode="HTML",
                        )
                    sent_ok += 1
                except Exception as exc:
                    last_err = str(exc)
                    logger.error("ADMIN_SEND_FAIL admin_id=%s err=%s", admin_id, exc)
            if sent_ok:
                await send_safe_html(message, "✅ Xabaringiz adminga yuborildi. Javob shu botga keladi.")
            else:
                await send_safe_html(
                    message,
                    "⚠️ Adminga yuborib bo‘lmadi (admin ID’si botda /start bosganini tekshiring).",
                )
            return

        if message.photo and await _has_pending_payment_photo(db_path, uid):
            return

        await qa_handler(message)
