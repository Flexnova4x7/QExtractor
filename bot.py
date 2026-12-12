import os
import re
import uuid
import asyncio
import logging
from datetime import datetime
from urllib.parse import urlparse, parse_qs
from collections import deque

from telethon import TelegramClient, events, functions, types
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Environment Variables / GitHub Secrets (with fallback names)
API_ID = int(os.environ.get("API_ID") or os.environ.get("TELEGRAM_API_ID") or 0)
API_HASH = (os.environ.get("API_HASH") or os.environ.get("TELEGRAM_API_HASH") or "").strip()
SESSION_STRING = (os.environ.get("SESSION_STRING") or os.environ.get("STRING_SESSION") or "").strip()
BOT_TOKEN = (os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
ADMIN_ID = int(
    os.environ.get("ADMIN_ID")
    or os.environ.get("OWNER_ID")
    or os.environ.get("USER_ID")
    or os.environ.get("TELEGRAM_ADMIN_ID")
    or 0
)

# Target Quiz Bots (without @)
OFFICIAL_QUIZ_BOT = "QuizBot"
ADVANCE_QUIZ_BOT = "advance_quiz_bot"

# Rate Limiting Settings (Anti-FloodWait)
PER_QUESTION_DELAY = 3.2   # Seconds delay before voting on EVERY question
BETWEEN_JOBS_DELAY = 8.0   # Seconds cooldown between queued quizzes
POLL_IDLE_TIMEOUT = 25.0   # Seconds of silence before finalizing partial/complete quiz

# Initialize Controller Bot Client
bot_client = TelegramClient("controller_bot_session", API_ID, API_HASH)
user_client = None
userbot_ready = False
userbot_error_msg = ""

# Job Queue & State
job_queue = deque()
current_job = None
cancel_requested = False
force_done_requested = False


def is_admin(sender_id: int) -> bool:
    """Strictly allows only the configured ADMIN_ID."""
    return ADMIN_ID != 0 and sender_id == ADMIN_ID


def generate_job_id() -> str:
    """Generates a unique Job ID like job_20261212_123045_a1b2c3."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"job_{ts}_{uuid.uuid4().hex[:6]}"


def sanitize_filename(title: str) -> str:
    """Creates a clean .txt filename from the quiz title."""
    cleaned = re.sub(r'[\\/*?:"<>|\n\r\t]', " ", title)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return (cleaned[:85] if cleaned else "Extracted_Quiz") + ".txt"


def extract_title_from_intro(text: str) -> str:
    """Extracts the quiz title from @QuizBot's 'Get ready for the quiz' message."""
    if not text:
        return ""
    match = re.search(r"quiz\s+['\"“](.+?)['\"”]", text, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip().split("\n")[0].strip()
    return ""


def parse_incoming_quiz(message) -> dict | None:
    """
    Parses incoming user messages or forwarded/shared quiz cards.
    Supports:
      1. quiz:jaS8PshN (Official @QuizBot)
      2. https://t.me/QuizBot?start=jaS8PshN
      3. Shared card via @advance_quiz_bot (with Quiz Name, Questions, Quiz ID, Start button)
      4. https://t.me/advance_quiz_bot?start=WZzrXRo
    """
    text = (message.raw_text or "").strip()

    # Check inline buttons for a t.me Start URL first
    button_url = None
    if message.buttons:
        for row in message.buttons:
            for btn in row:
                if getattr(btn, "url", None) and "t.me/" in btn.url and "start=" in btn.url:
                    button_url = btn.url
                    break
            if button_url:
                break

    card_title = None
    expected_questions = None

    title_match = re.search(r"Quiz Name:\s*(.+)", text, re.IGNORECASE)
    if title_match:
        card_title = title_match.group(1).strip()

    q_count_match = re.search(r"Questions:\s*(\d+)", text, re.IGNORECASE)
    if q_count_match:
        expected_questions = int(q_count_match.group(1))

    id_match = re.search(r"Quiz ID:\s*([A-Za-z0-9_-]+)", text, re.IGNORECASE)
    card_quiz_id = id_match.group(1).strip() if id_match else None

    # Case 1: Button URL present (typical for @advance_quiz_bot shared cards)
    if button_url:
        parsed = urlparse(button_url)
        bot_username = parsed.path.strip("/").split("/")[0]
        start_payload = parse_qs(parsed.query).get("start", [None])[0]
        if bot_username and start_payload:
            return {
                "provider": bot_username,
                "quiz_id": start_payload,
                "title": card_title or f"Quiz_{start_payload}",
                "expected_questions": expected_questions,
            }

    # Case 2: Direct t.me URL in text
    url_match = re.search(r"(https?://t\.me/[^\s]+)", text)
    if url_match:
        parsed = urlparse(url_match.group(1))
        bot_username = parsed.path.strip("/").split("/")[0]
        start_payload = parse_qs(parsed.query).get("start", [None])[0]
        if bot_username and start_payload:
            return {
                "provider": bot_username,
                "quiz_id": start_payload,
                "title": card_title or f"Quiz_{start_payload}",
                "expected_questions": expected_questions,
            }

    # Case 3: Short format 'quiz:jaS8PshN' (Official @QuizBot)
    short_match = re.match(r"^quiz\s*:\s*([A-Za-z0-9_-]+)$", text, re.IGNORECASE)
    if short_match:
        qid = short_match.group(1).strip()
        return {
            "provider": OFFICIAL_QUIZ_BOT,
            "quiz_id": qid,
            "title": f"Quiz_{qid}",
            "expected_questions": None,
        }

    # Case 4: Shared card text without button URL, fallback to Quiz ID
    if card_quiz_id and ("advance_quiz_bot" in text.lower() or "advancequizbot" in text.lower()):
        return {
            "provider": ADVANCE_QUIZ_BOT,
            "quiz_id": card_quiz_id,
            "title": card_title or f"Quiz_{card_quiz_id}",
            "expected_questions": expected_questions,
        }

    return None


def build_txt_output(title: str, questions: list) -> str:
    """Formats extracted questions into the exact Pavlov 20.txt template."""
    lines = [f"TITLE: {title}", ""]
    opt_labels = ["(A)", "(B)", "(C)", "(D)", "(E)"]
    ans_letters = ["a", "b", "c", "d", "e"]

    for idx, q in enumerate(questions, start=1):
        lines.append(f"Q{idx}. {q['question']}")
        for i, opt in enumerate(q["options"]):
            label = opt_labels[i] if i < len(opt_labels) else f"({i + 1})"
            lines.append(f"{label} {opt}")

        c_idx = q.get("correct_index", 0)
        ans_char = ans_letters[c_idx] if 0 <= c_idx < len(ans_letters) else "a"
        lines.append(f"ANSWER: {ans_char}")

        exp = q.get("explanation", "").strip() or "No explanation provided."
        lines.append(f"EXP: {exp}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


async def safe_click_button(message, keywords: list) -> str | None:
    """Clicks matching button and returns the clicked button text if successful."""
    if not message or not message.buttons:
        return None

    for r_idx, row in enumerate(message.buttons):
        for c_idx, btn in enumerate(row):
            btn_text = (btn.text or "").strip()
            for kw in keywords:
                if kw.lower() in btn_text.lower():
                    while True:
                        try:
                            await message.click(r_idx, c_idx)
                            logger.info(f"Clicked button: {btn_text}")
                            return btn_text
                        except FloodWaitError as fw:
                            await asyncio.sleep(fw.seconds + 5)
                        except Exception as e:
                            logger.warning(f"Button click error ({btn_text}): {e}")
                            return None
    return None


async def vote_and_extract_poll(job: dict, msg) -> bool:
    """
    Waits PER_QUESTION_DELAY (3.2s) before voting on every question to prevent FloodWait,
    casts a vote on option (A), and extracts the true correct option + explanation.
    """
    if not isinstance(msg.media, types.MessageMediaPoll):
        return False

    poll = msg.media.poll
    if poll.id in job["seen_poll_ids"] or not poll.answers:
        return False

    job["seen_poll_ids"].add(poll.id)
    job["last_activity"] = asyncio.get_event_loop().time()

    question_text = poll.question.text if hasattr(poll.question, "text") else str(poll.question)
    options_list = [
        (ans.text.text if hasattr(ans.text, "text") else str(ans.text))
        for ans in poll.answers
    ]

    # Mandatory Anti-FloodWait delay before voting on EVERY question
    await asyncio.sleep(PER_QUESTION_DELAY)

    first_option_bytes = poll.answers[0].option
    correct_idx = 0
    explanation = ""

    while True:
        try:
            updates = await user_client(
                functions.messages.SendVoteRequest(
                    peer=msg.chat_id,
                    msg_id=msg.id,
                    options=[first_option_bytes],
                )
            )
            for upd in getattr(updates, "updates", []):
                if isinstance(upd, types.UpdateMessagePoll):
                    results = upd.results
                    if results and results.solution:
                        explanation = results.solution
                    if results and results.results:
                        for i, res in enumerate(results.results):
                            if getattr(res, "correct", False):
                                correct_idx = i
                                break
            break
        except FloodWaitError as fw:
            wait_sec = fw.seconds + 5
            if job.get("chat_id"):
                await bot_client.send_message(
                    job["chat_id"],
                    f"⏳ **Telegram Rate Limit Hit!**\nPausing safely for `{wait_sec}s`..."
                )
            await asyncio.sleep(wait_sec)
        except Exception as e:
            logger.warning(f"SendVoteRequest error: {e}")
            break

    # Fallback refetch if solution/correct flag was not in immediate update
    if not explanation and correct_idx == 0:
        await asyncio.sleep(1.0)
        try:
            refreshed = await user_client.get_messages(msg.chat_id, ids=msg.id)
            if refreshed and isinstance(refreshed.media, types.MessageMediaPoll):
                res_obj = refreshed.media.results
                if res_obj and res_obj.solution:
                    explanation = res_obj.solution
                if res_obj and res_obj.results:
                    for i, res in enumerate(res_obj.results):
                        if getattr(res, "correct", False):
                            correct_idx = i
                            break
        except Exception:
            pass

    job["questions"].append(
        {
            "question": question_text.strip(),
            "options": options_list,
            "correct_index": correct_idx,
            "explanation": explanation.strip(),
        }
    )
    job["last_activity"] = asyncio.get_event_loop().time()
    q_num = len(job["questions"])
    logger.info(f"[{job['job_id']}] Captured Q{q_num}")

    # Live progress update on Q1 and every 10 questions
    if q_num == 1 or q_num % 10 == 0:
        total_str = f"/{job['expected_questions']}" if job["expected_questions"] else ""
        try:
            await bot_client.send_message(
                job["chat_id"],
                f"⚡ **Progress Update (`{job['job_id']}`):** Captured `{q_num}{total_str}` questions..."
            )
        except Exception:
            pass

    return True


def register_userbot_handlers(client):
    @client.on(events.NewMessage(incoming=True))
    async def handle_target_bot_incoming(event):
        global current_job
        if not current_job or current_job["status"] != "running":
            return

        sender = await event.get_sender()
        sender_username = (getattr(sender, "username", "") or "").lower()
        if sender_username != current_job["provider"].lower():
            return

        msg = event.message
        current_job["last_activity"] = asyncio.get_event_loop().time()

        if isinstance(msg.media, types.MessageMediaPoll):
            await vote_and_extract_poll(current_job, msg)
            return

        text = msg.raw_text or ""
        if len(current_job["questions"]) == 0 and current_job["title"].startswith("Quiz_"):
            intro_title = extract_title_from_intro(text)
            if intro_title:
                current_job["title"] = intro_title

        clicked = await safe_click_button(msg, ["i am ready", "start this quiz", "quick start"])
        if clicked:
            try:
                await bot_client.send_message(
                    current_job["chat_id"],
                    f"🔘 **Button Clicked:** `{clicked}` on `@{current_job['provider']}`"
                )
            except Exception:
                pass
            return

        end_phrases = ["has finished!", "quiz completed", "quiz finished", "final score", "leaderboard"]
        if any(p in text.lower() for p in end_phrases) and len(current_job["questions"]) > 0:
            current_job["status"] = "completed"

    @client.on(events.MessageEdited(incoming=True))
    async def handle_target_bot_edited(event):
        global current_job
        if not current_job or current_job["status"] != "running":
            return

        sender = await event.get_sender()
        sender_username = (getattr(sender, "username", "") or "").lower()
        if sender_username != current_job["provider"].lower():
            return

        msg = event.message
        current_job["last_activity"] = asyncio.get_event_loop().time()

        if isinstance(msg.media, types.MessageMediaPoll):
            await vote_and_extract_poll(current_job, msg)
            return

        clicked = await safe_click_button(msg, ["quick start", "i am ready"])
        if clicked:
            try:
                await bot_client.send_message(
                    current_job["chat_id"],
                    f"🔘 **Button Clicked:** `{clicked}` on `@{current_job['provider']}`"
                )
            except Exception:
                pass


async def trigger_bot_deep_link(bot_username: str, start_payload: str):
    """Triggers official Telegram StartBotRequest (identical to tapping the Start button)."""
    bot_entity = await user_client.get_input_entity(bot_username)
    await user_client(
        functions.messages.StartBotRequest(
            bot=bot_entity,
            peer=bot_entity,
            start_param=start_payload,
        )
    )


async def execute_job(job: dict):
    global current_job, cancel_requested, force_done_requested
    current_job = job
    cancel_requested = False
    force_done_requested = False

    if not userbot_ready or not user_client:
        await bot_client.send_message(
            job["chat_id"],
            f"❌ **Cannot Start Extraction!**\n\n"
            f"• **Reason:** Userbot Session (`SESSION_STRING`) is invalid or expired.\n"
            f"• **Details:** `{userbot_error_msg}`\n\n"
            f"Please update `SESSION_STRING` in GitHub Secrets and restart the workflow."
        )
        current_job = None
        return

    job["status"] = "running"
    job["last_activity"] = asyncio.get_event_loop().time()

    await bot_client.send_message(
        job["chat_id"],
        f"🚀 **Extraction Started!**\n\n"
        f"• **Job ID:** `{job['job_id']}`\n"
        f"• **Provider:** `@{job['provider']}`\n"
        f"• **Quiz ID:** `{job['quiz_id']}`\n"
        f"• **Rate Limit:** `{PER_QUESTION_DELAY}s` per question\n\n"
        f"📨 Sending deep-link start signal to `@{job['provider']}`..."
    )

    while True:
        try:
            await trigger_bot_deep_link(job["provider"], job["quiz_id"])
            break
        except FloodWaitError as fw:
            await asyncio.sleep(fw.seconds + 5)
        except Exception as e:
            logger.warning(f"StartBotRequest failed ({e}), falling back to /start command...")
            try:
                await user_client.send_message(job["provider"], f"/start {job['quiz_id']}")
                break
            except Exception as e2:
                job["status"] = "failed"
                await bot_client.send_message(
                    job["chat_id"],
                    f"❌ **Quiz Extraction Failed!**\n\n"
                    f"• **Job ID:** `{job['job_id']}`\n"
                    f"• **Provider:** `@{job['provider']}`\n"
                    f"• **Error:** `{e2}`"
                )
                current_job = None
                return

    while job["status"] == "running":
        await asyncio.sleep(2)
        idle = asyncio.get_event_loop().time() - job["last_activity"]

        if cancel_requested:
            job["status"] = "cancelled"
            break

        if force_done_requested:
            job["status"] = "partial"
            break

        if job["expected_questions"] and len(job["questions"]) >= job["expected_questions"]:
            await asyncio.sleep(2)
            job["status"] = "completed"
            break

        if idle > POLL_IDLE_TIMEOUT:
            job["status"] = "failed" if len(job["questions"]) == 0 else "partial"
            break

    extracted_count = len(job["questions"])

    if job["status"] == "cancelled":
        await bot_client.send_message(job["chat_id"], f"🛑 **Job Cancelled!** (`{job['job_id']}`)")
        current_job = None
        return

    if extracted_count == 0:
        await bot_client.send_message(
            job["chat_id"],
            f"❌ **Quiz Extraction Failed!**\n\n"
            f"• **Job ID:** `{job['job_id']}`\n"
            f"• **Provider:** `@{job['provider']}`\n"
            f"• **Error:** No response or polls received from `@{job['provider']}` within `{int(POLL_IDLE_TIMEOUT)}s`."
        )
        current_job = None
        return

    file_name = sanitize_filename(job["title"])
    txt_data = build_txt_output(job["title"], job["questions"])

    with open(file_name, "w", encoding="utf-8") as f:
        f.write(txt_data)

    header = "⚠️ **Quiz Extraction Partially Complete!**" if job["status"] == "partial" else "✅ **Quiz Extraction Complete!**"
    caption = (
        f"{header}\n\n"
        f"• **Job ID:** `{job['job_id']}`\n"
        f"• **Provider:** `@{job['provider']}`\n"
        f"• **Title:** {job['title']}\n"
        f"• **Extracted Questions:** `{extracted_count}`"
    )

    await bot_client.send_file(job["chat_id"], file_name, caption=caption)
    if os.path.exists(file_name):
        os.remove(file_name)

    current_job = None


async def queue_worker():
    while True:
        if job_queue and current_job is None:
            next_job = job_queue.popleft()
            await execute_job(next_job)
            if job_queue:
                await asyncio.sleep(BETWEEN_JOBS_DELAY)
        await asyncio.sleep(1.5)


# ==================== CONTROLLER BOT COMMANDS (ADMIN ONLY) ====================

@bot_client.on(events.NewMessage(pattern=r"^/start$"))
async def cmd_start(event):
    if not is_admin(event.sender_id):
        return

    session_status = "🟢 Connected" if userbot_ready else f"🔴 Error (`{userbot_error_msg}`)"
    await event.reply(
        f"👋 **Welcome to HimQuiz Extractor!**\n\n"
        f"• **Userbot Session:** {session_status}\n"
        f"• **Anti-FloodWait:** `3.2s` per question\n\n"
        f"📌 **Supported Inputs:**\n"
        f"• `quiz:jaS8PshN` (for `@QuizBot`)\n"
        f"• `https://t.me/QuizBot?start=jaS8PshN`\n"
        f"• Forward/Share a Quiz Card from `@advance_quiz_bot`\n\n"
        f"Use `/help` to view all commands."
    )


@bot_client.on(events.NewMessage(pattern=r"^/help$"))
async def cmd_help(event):
    if not is_admin(event.sender_id):
        return
    await event.reply(
        "📖 **HimQuiz Extractor – Command Guide**\n\n"
        "• `/start` – Check bot & session status\n"
        "• `/status` – View active job & queue\n"
        "• `/done` – Export collected questions early\n"
        "• `/cancel` – Abort current job\n"
        "• `/clear` – Clear pending queue\n"
        "• `/help` – Show this guide"
    )


@bot_client.on(events.NewMessage(pattern=r"^/status$"))
async def cmd_status(event):
    if not is_admin(event.sender_id):
        return
    lines = [f"📊 **System Status** (Session: {'🟢 OK' if userbot_ready else '🔴 Invalid'})\n"]
    if current_job:
        lines.append(
            f"🔄 **Active Job:** `{current_job['job_id']}`\n"
            f"• **Provider:** `@{current_job['provider']}`\n"
            f"• **Title:** {current_job['title']}\n"
            f"• **Collected:** `{len(current_job['questions'])}` questions\n"
        )
    else:
        lines.append("💤 **Active Job:** None (Idle)\n")

    lines.append(f"📥 **Pending in Queue:** `{len(job_queue)}` job(s)")
    await event.reply("\n".join(lines))


@bot_client.on(events.NewMessage(pattern=r"^/done$"))
async def cmd_done(event):
    global force_done_requested
    if not is_admin(event.sender_id):
        return
    if current_job and current_job["status"] == "running":
        force_done_requested = True
        await event.reply("⏳ Finishing current quiz early and generating `.txt` file...")
    else:
        await event.reply("ℹ️ No active quiz is currently running.")


@bot_client.on(events.NewMessage(pattern=r"^/cancel$"))
async def cmd_cancel(event):
    global cancel_requested
    if not is_admin(event.sender_id):
        return
    if current_job and current_job["status"] == "running":
        cancel_requested = True
        await event.reply("🛑 Cancelling the active extraction job...")
    else:
        await event.reply("ℹ️ No active quiz to cancel.")


@bot_client.on(events.NewMessage(pattern=r"^/clear$"))
async def cmd_clear(event):
    if not is_admin(event.sender_id):
        return
    count = len(job_queue)
    job_queue.clear()
    await event.reply(f"🧹 Cleared `{count}` pending job(s) from the queue.")


@bot_client.on(events.NewMessage(incoming=True))
async def handle_quiz_submission(event):
    if not is_admin(event.sender_id):
        return
    text = (event.raw_text or "").strip()
    if text.startswith("/"):
        return

    parsed = parse_incoming_quiz(event.message)
    if not parsed:
        return

    job_id = generate_job_id()
    queue_pos = len(job_queue) + (1 if current_job else 0) + 1

    job_data = {
        "job_id": job_id,
        "provider": parsed["provider"],
        "quiz_id": parsed["quiz_id"],
        "title": parsed["title"],
        "expected_questions": parsed["expected_questions"],
        "chat_id": event.chat_id,
        "status": "queued",
        "questions": [],
        "seen_poll_ids": set(),
        "last_activity": 0.0,
    }
    job_queue.append(job_data)

    exp_line = f"\n• **Expected Questions:** `{parsed['expected_questions']}`" if parsed["expected_questions"] else ""
    await event.reply(
        f"📥 **Quiz Request Accepted!**\n\n"
        f"• **Job ID:** `{job_id}`\n"
        f"• **Provider:** `@{parsed['provider']}`\n"
        f"• **Title:** {parsed['title']}"
        f"{exp_line}\n"
        f"• **Queue Position:** `#{queue_pos}`"
    )


async def main():
    global user_client, userbot_ready, userbot_error_msg

    logger.info("Starting HimQuiz Extractor...")
    if not all([API_ID, API_HASH, BOT_TOKEN]):
        logger.error("Missing API_ID, API_HASH, or BOT_TOKEN!")
        return

    # 1. Start Controller Bot
    await bot_client.start(bot_token=BOT_TOKEN)
    logger.info("Controller Bot started successfully!")

    # 2. Connect & Verify Userbot using get_me()
    try:
        if not SESSION_STRING:
            raise ValueError("SESSION_STRING secret is empty.")

        user_client = TelegramClient(
            StringSession(SESSION_STRING),
            API_ID,
            API_HASH,
            connection_retries=5,
            retry_delay=1,
            timeout=30,
            use_ipv6=False,
        )
        logger.info("Connecting Userbot...")
        await user_client.connect()

        logger.info("Verifying Userbot account via get_me()...")
        me = await asyncio.wait_for(user_client.get_me(), timeout=25.0)
        if not me:
            raise ValueError("Session string is not authorized.")

        register_userbot_handlers(user_client)
        userbot_ready = True
        logger.info(f"Userbot Connected! Logged in as: {me.first_name} (ID: {me.id})")
    except Exception as e:
        userbot_ready = False
        userbot_error_msg = f"{type(e).__name__}: {e or 'Connection timed out'}"
        logger.error(f"Userbot Session Error -> {userbot_error_msg}")

    if ADMIN_ID:
        try:
            status_line = (
                "🟢 Userbot Session: **Connected**"
                if userbot_ready
                else f"🔴 Userbot Error: `{userbot_error_msg}`"
            )
            await bot_client.send_message(
                ADMIN_ID,
                f"🚀 **HimQuiz Extractor is Online!**\n\n• {status_line}\n• Admin ID: `{ADMIN_ID}`",
            )
            logger.info("Startup notification sent to ADMIN_ID.")
        except Exception as e:
            logger.warning(f"Failed to send startup message to ADMIN_ID: {e}")

    asyncio.create_task(queue_worker())
    await bot_client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())