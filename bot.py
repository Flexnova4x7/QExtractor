import asyncio, logging, os, time
from pathlib import Path
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters
from config import BOT_TOKEN, ADMIN_ID, OUTPUT_DIR, WORKFLOW_MAX_MINUTES
from database import begin_job, finish_job, job_status
from extractor import run_extraction
from formatter import write_txt
from animations import progress_text
from notifications import shutdown_warning_loop

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("himquiz")
active_lock = asyncio.Lock()
active_quiz = None
started_at = time.monotonic()

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    await update.message.reply_text(
        "⚡ HIMQUIZ EXTRACTOR\n\nSend a Quiz ID to start extraction.\nThe GitHub Actions workflow must be running."
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    await update.message.reply_text(
        "📘 HOW TO USE\n1. Start the GitHub Actions workflow.\n2. Send only the Quiz ID here.\n3. Wait for the TXT file.\n\nOne quiz can be processed at a time."
    )

async def handle_quiz_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global active_quiz
    if not update.effective_user or update.effective_user.id != ADMIN_ID:
        return
    quiz_id = (update.message.text or "").strip()
    if not quiz_id or len(quiz_id) > 80 or any(ch.isspace() for ch in quiz_id):
        await update.message.reply_text("❌ INVALID QUIZ ID\nSend only the quiz ID, without extra text.")
        return
    if not active_lock.locked():
        await active_lock.acquire()
    else:
        await update.message.reply_text(f"⏳ BUSY\nCurrent request: {active_quiz or 'processing'}")
        return
    active_quiz = quiz_id
    status = await update.message.reply_text(
        f"✅ REQUEST ACCEPTED\nQuiz ID: {quiz_id}\n🔍 Identifying quiz provider..."
    )
    try:
        begin_job(quiz_id, "auto")
        async def progress(done, total):
            try:
                await status.edit_text(
                    f"⚡ HIMQUIZ EXTRACTOR\n{progress_text(done, total)}"
                )
            except Exception:
                pass

        await status.edit_text(f"🚀 EXTRACTION STARTED\nQuiz ID: {quiz_id}\nPlease keep the workflow running.")
        provider, title, rows, missing = await run_extraction(quiz_id, progress)
        path = write_txt(title, quiz_id, rows)
        finish_job(quiz_id, "completed", path, missing)
        await update.message.reply_document(
            document=Path(path).open("rb"),
            filename=Path(path).name,
            caption=(
                "🎉 EXTRACTION COMPLETE\n"
                f"Provider: @{provider}\nQuiz ID: {quiz_id}\n"
                f"Questions extracted: {len(rows)}\n"
                f"Answers unavailable: {sum(1 for r in rows if not r[3])}\n"
                f"Missing questions: {missing}\n"
                f"File: {Path(path).name}"
            )
        )
        await status.edit_text("✅ DONE\nYour TXT file has been sent.")
    except Exception as e:
        log.exception("Extraction failed")
        try:
            finish_job(quiz_id, "failed", None, 0)
        except Exception:
            pass
        await update.message.reply_text(
            "⚠️ EXTRACTION ERROR\n"
            f"Stage: provider extraction / formatting\nReason: {str(e)[:700]}\n"
            "Recovery: verify the Quiz ID, provider availability and user session, then restart the workflow."
        )
    finally:
        active_quiz = None
        if active_lock.locked():
            active_lock.release()

async def post_init(app: Application):
    app.create_task(shutdown_warning_loop(app.bot, ADMIN_ID, started_at))

async def main():
    Path(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_quiz_id))
    log.info("HimQuiz receiver started. Waiting for Quiz IDs.")
    await app.initialize()
    await app.start()
    # Ensure long polling is used even if an old webhook was configured.
    await app.bot.delete_webhook(drop_pending_updates=False)
    await app.updater.start_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)
    try:
        await asyncio.sleep(WORKFLOW_MAX_MINUTES * 60)
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()

if __name__ == "__main__":
    asyncio.run(main())
