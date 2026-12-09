"""Telegram channel for Fawtirni: the owner chats with the agent like WhatsApp.

Run:  python apps/telegram_bot.py      (needs TELEGRAM_BOT_TOKEN and GEMINI_API_KEY)
"""
import asyncio
import logging
import sys
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler,
                          filters)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fawtirni import config  # noqa: E402
from fawtirni.agent import FawtirniAgent  # noqa: E402
from fawtirni.llm import GeminiLLM  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
agent = FawtirniAgent(GeminiLLM())

WELCOME = ("أهلين! أنا فوترني 👋\n"
           "ابعتلي أي بيعة زي ما بتحكيها: كتابة، أو رسالة صوتية 🎤، أو صورة الورقة 📷.\n"
           "بجهّز الفواتير طول اليوم، ولما تكتب «سكّر اليوم» أو /close بعرضها عليك للاعتماد.\n"
           "ما برفع أي فاتورة على نظام الفوترة قبل موافقتك.\n\n"
           "أوامر: /close ملخص الاعتماد · /today مبيعات اليوم")


async def send_replies(update_or_query, replies, chat_id, context: ContextTypes.DEFAULT_TYPE):
    for r in replies:
        markup = None
        if r.buttons:
            markup = InlineKeyboardMarkup([[InlineKeyboardButton(b["label"], callback_data=b["action"]) for b in row]
                                           for row in r.buttons])
        await context.bot.send_message(chat_id, r.text.replace("*", ""), reply_markup=markup)
        for label, url in r.links:
            inv_id = int(label.strip("#"))
            path = config.INVOICE_DIR / f"{chat_id}_{inv_id}.html"
            if path.exists():
                await context.bot.send_document(chat_id, document=path.open("rb"),
                                                filename=f"invoice_FWT-{inv_id:06d}.html",
                                                caption=f"فاتورة #{inv_id} مع رمز QR")


async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(WELCOME)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    await context.bot.send_chat_action(chat_id, "typing")
    replies = await asyncio.to_thread(agent.handle_message, chat_id, update.message.text)
    await send_replies(update, replies, chat_id, context)


async def on_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    msg = update.message
    if msg.voice or msg.audio:
        f = await (msg.voice or msg.audio).get_file()
        media = (bytes(await f.download_as_bytearray()), (msg.voice or msg.audio).mime_type or "audio/ogg", "audio")
    else:
        f = await msg.photo[-1].get_file()
        media = (bytes(await f.download_as_bytearray()), "image/jpeg", "image")
    await context.bot.send_chat_action(chat_id, "typing")
    replies = await asyncio.to_thread(agent.handle_message, chat_id, msg.caption, media)
    await send_replies(update, replies, chat_id, context)


async def on_close(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    await send_replies(update, agent.approval_card(chat_id), chat_id, context)


async def on_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    replies = await asyncio.to_thread(agent.handle_message, chat_id, "كم بعنا اليوم؟")
    await send_replies(update, replies, chat_id, context)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = q.message.chat.id
    await q.edit_message_reply_markup(None)  # buttons can only be pressed once
    replies = await asyncio.to_thread(agent.handle_action, chat_id, q.data)
    await send_replies(q, replies, chat_id, context)


def main():
    if not config.TELEGRAM_BOT_TOKEN:
        sys.exit("TELEGRAM_BOT_TOKEN is not set. Create a bot with @BotFather and put the token in .env")
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler(["start", "help"], on_start))
    app.add_handler(CommandHandler("close", on_close))
    app.add_handler(CommandHandler("today", on_today))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO | filters.PHOTO, on_media))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    logging.info("Fawtirni bot running (model=%s, jofotara=%s)", config.GEMINI_MODEL, config.JOFOTARA_MODE)
    app.run_polling()


if __name__ == "__main__":
    main()
