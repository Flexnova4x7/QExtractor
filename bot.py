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

# Environment Variables / GitHub Secrets
API_ID = int(os.environ.get("API_ID", 0))
API_HASH = os.environ.get("API_HASH", "")
SESSION_STRING = os.environ.get("SESSION_STRING", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")

# Support both ADMIN_ID or OWNER_ID secret names
ADMIN_ID = int(os.environ.get("ADMIN_ID") or os.environ.get("OWNER_ID") or 0)

# Target Quiz Bots (without @)
OFFICIAL_QUIZ_BOT = "QuizBot"
ADVANCE_QUIZ_BOT = "advance_quiz_bot"

# Rate Limiting Settings (Anti-FloodWait)
PER_QUESTION_DELAY = 3.2   # Seconds delay before voting on EVERY question
BETWEEN_JOBS_DELAY = 8.0   # Seconds cooldown between queued quizzes
POLL_IDLE_TIMEOUT = 25.0   # Seconds of silence before finalizing partial/complete quiz

# Initialize Clients
user_client = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
bot_client = TelegramClient("controller_bot_session", API_ID, API_HASH)

# Job Queue & Current State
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
    short_hex = uuid.uuid4().hex[:6]
    return f"job_{ts}_{short_hex}"


def sanitize_filename(title: str) -> str:
    """Creates a clean .txt filename from the quiz title."""
    cleaned = re.sub(r'[\\/*?:"<>|\n\r\t]', " ", title)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        cleaned = "Extracted_Quiz"
    return cleaned[:85] + ".txt"


def extract_title_from_intro(text: str) -> str:
    """Extracts the quiz title from @QuizBot's 'Get ready for the quiz' message."""
    if not text:
        return ""
    match = re.search(r"quiz\s+['\"“](.+?)['\"”]", text, re.DOTALL | re.IGNORECASE)
    if match:
        raw = match.group(1).strip()
        first_line = raw.split("\n")[0].strip()
        return first_line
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

    # Check inline buttons for a t.me Start URL first (e.g., Shared Quiz Cards)
    button_url = None
    if message.buttons:
        for row in message.buttons:
            for btn in row:
                if getattr(btn, "url", None) and "t.me/" in btn.url and "start=" in btn.url:
                    button_url = btn.url
                    break
            if button_url:
                break

    # Extract metadata if it's a shared card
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
        qs = parse_qs(parsed.query)
        start_payload = qs.get("start", [None])[0]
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
        qs = parse_qs(parsed.query)
        start_payload = qs.get("start", [None])[0]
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


async def safe_click_button(message, keywords: list) -> bool:
    """Finds and clicks an inline button matching keywords, handling FloodWait safely."""
    if not message or not message.buttons:
        return False

    for r_idx, row in enumerate(message.buttons):
        for c_idx, btn in enumerate(row):
            btn_text = (btn.text or "").lower()
            for kw in keywords:
                if kw.lower() in btn_text:
                    while True:
                        try:
                            await message.click(r_idx, c_idx)
                            logger.info(f"Clicked button: {btn.text}")
                            return True
                        except FloodWaitError as fw:
                            wait_sec = fw.seconds + 5
                            logger.warning(f"FloodWait on button click. Sleeping {wait_sec}s...")
                            await asyncio.sleep(wait_sec)
                        except Exception as e:
                            logger.warning(f"Button click error ({btn.text}): {e}")
                            return False
    return False


async def vote_and_extract_poll(job: dict, msg) -> bool:
    """
    Waits PER_QUESTION_DELAY (3.2s) before voting on every question to prevent FloodWait,
    casts a vote on option (A), and extracts the true correct option + explanation.
    """
    if not isinstance(msg.media, types.MessageMediaPoll):
        return False

    poll = msg.media.poll
    if poll.id in job["seen_poll_ids"]:
        return False

    job["seen_poll_ids"].add(poll.id)
    job["last_activity"] = asyncio.get_event_loop().time()

    if not poll.answers:
        return False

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
            logger.warning(f"FloodWait during vote. Sleeping {wait_sec}s...")
            if job.get("chat_id"):
                await bot_client.send_message(
                    job["chat_id"],
                    f"⏳ **Telegram Rate Limit Hit!**\nPausing safely for `{wait_sec}s` before continuing `{job['job_id']}`..."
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
        except Exception as e:
            logger.warning(f"Refetch poll error: {e}")

    job["questions"].append(
        {
            "question": question_text.strip(),
            "options": options_list,
            "correct_index": correct_idx,
            "explanation": explanation.strip(),
        }
    )
    job["last_activity"] = asyncio.get_event_loop().time()
    logger.info(f"[{job['job_id']}] Captured Q{len(job['questions'])}")
    return True


# Listen to incoming messages from target quiz bots on Userbot
@user_client.on(events.NewMessage(incoming=True))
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

    # 1. Poll message received
    if isinstance(msg.media, types.MessageMediaPoll):
        await vote_and_extract_poll(current_job, msg)
        return

    # 2. Text / Button message received
    text = msg.raw_text or ""

    # Capture real title from @QuizBot intro if default placeholder was used
    if len(current_job["questions"]) == 0 and current_job["title"].startswith("Quiz_"):
        intro_title = extract_title_from_intro(text)
        if intro_title:
            current_job["title"] = intro_title

    # Click 'I am ready!' for @QuizBot
    if await safe_click_button(msg, ["i am ready", "start this quiz"]):
        return

    # Click '⚡ Quick Start (all defaults)' for @advance_quiz_bot
    if await safe_click_button(msg, ["quick start"]):
        return

    # Check if quiz finished
    end_phrases = ["has finished!", "quiz completed", "quiz finished", "final score", "leaderboard"]
    if any(p in text.lower() for p in end_phrases) and len(current_job["questions"]) > 0:
        current_job["status"] = "completed"


@user_client.on(events.MessageEdited(incoming=True))
async def handle_target_bot_edited(event):
    """Handles edited messages from target bots (e.g., inline button updates)."""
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

    await safe_click_button(msg, ["quick start", "i am ready"])


async def execute_job(job: dict):
    """Runs a single quiz extraction job end-to-end and sends the resulting .txt file."""
    global current_job, cancel_requested, force_done_requested
    current_job = job
    cancel_requested = False
    force_done_requested = False

    job["status"] = "running"
    job["last_activity"] = asyncio.get_event_loop().time()

    await bot_client.send_message(
        job["chat_id"],
        f"🚀 **Extraction Started!**\n\n"
        f"• **Job ID:** `{job['job_id']}`\n"
        f"• **Provider:** `@{job['provider']}`\n"
        f"• **Title:** {job['title']}\n"
        f"• **Rate Limit:** `{PER_QUESTION_DELAY}s` per question"
    )

    # Trigger /start <quiz_id> on the target bot
    while True:
        try:
            await user_client.send_message(job["provider"], f"/start {job['quiz_id']}")
            break
        except FloodWaitError as fw:
            wait_sec = fw.seconds + 5
            logger.warning(f"FloodWait before /start. Sleeping {wait_sec}s...")
            await asyncio.sleep(wait_sec)
        except Exception as e:
            job["status"] = "failed"
            await bot_client.send_message(
                job["chat_id"],
                f"❌ **Quiz Extraction Failed!**\n\n"
                f"• **Job ID:** `{job['job_id']}`\n"
                f"• **Provider:** `@{job['provider']}`\n"
                f"• **Error:** `{e}`"
            )
            current_job = None
            return

    # Monitor job progress until completed, timed out, or cancelled
    while job["status"] == "running":
        await asyncio.sleep(2)
        now = asyncio.get_event_loop().time()
        idle = now - job["last_activity"]

        if cancel_requested:
            job["status"] = "cancelled"
            break

        if force_done_requested:
            job["status"] = "partial"
            break

        # Stop if expected question count is reached
        if job["expected_questions"] and len(job["questions"]) >= job["expected_questions"]:
            await asyncio.sleep(2)
            job["status"] = "completed"
            break

        # Timeout if no polls arrive
        if idle > POLL_IDLE_TIMEOUT:
            if len(job["questions"]) == 0:
                job["status"] = "failed"
            else:
                job["status"] = "partial"
            break

    # Handle final outcome
    extracted_count = len(job["questions"])

    if job["status"] == "cancelled":
        await bot_client.send_message(
            job["chat_id"],
            f"🛑 **Job Cancelled!**\n• **Job ID:** `{job['job_id']}`"
        )
        current_job = None
        return

    if extracted_count == 0:
        await bot_client.send_message(
            job["chat_id"],
            f"❌ **Quiz Extraction Failed!**\n\n"
            f"• **Job ID:** `{job['job_id']}`\n"
            f"• **Provider:** `@{job['provider']}`\n"
            f"• **Error:** No questions were extracted. The quiz may have expired or requires manual start.\n\n"
            f"Please check the link/card and try again."
        )
        current_job = None
        return

    # Generate and send .txt file
    file_name = sanitize_filename(job["title"])
    txt_data = build_txt_output(job["title"], job["questions"])

    with open(file_name, "w", encoding="utf-8") as f:
        f.write(txt_data)

    if job["status"] == "partial":
        header = "⚠️ **Quiz Extraction Partially Complete!**"
        reason = "\n• **Reason:** Session timed out or stopped early."
    else:
        header = "✅ **Quiz Extraction Complete!**"
        reason = ""

    caption = (
        f"{header}\n\n"
        f"• **Job ID:** `{job['job_id']}`\n"
        f"• **Provider:** `@{job['provider']}`\n"
        f"• **Title:** {job['title']}\n"
        f"• **Extracted Questions:** `{extracted_count}`"
        f"{reason}"
    )

    await bot_client.send_file(job["chat_id"], file_name, caption=caption)

    if os.path.exists(file_name):
        os.remove(file_name)

    current_job = None


async def queue_worker():
    """Processes queued quiz jobs sequentially with safe cooldown intervals."""
    while True:
        if job_queue and current_job is None:
            next_job = job_queue.popleft()
            await execute_job(next_job)
            if job_queue:
                logger.info(f"Cooling down {BETWEEN_JOBS_DELAY}s before next queued job...")
                await asyncio.sleep(BETWEEN_JOBS_DELAY)
        await asyncio.sleep(1.5)


# ==================== CONTROLLER BOT COMMANDS (ADMIN ONLY) ====================

@bot_client.on(events.NewMessage(pattern=r"^/start$"))
async def cmd_start(event):
    if not is_admin(event.sender_id):
        return  # Zero response for unauthorized users

    await event.reply(
        "👋 **Welcome to HimQuiz Extractor!**\n\n"
        "Send me any supported quiz link, ID, or shared quiz card to extract all questions, options, true answers, and explanations into a `.txt` file.\n\n"
        "📌 **Supported Inputs:**\n"
        "• `quiz:jaS8PshN` (for `@QuizBot`)\n"
        "• `https://t.me/QuizBot?start=jaS8PshN`\n"
        "• Forward/Share a Quiz Card from `@advance_quiz_bot`\n\n"
        "🛡️ **Anti-FloodWait Protection:** Active (`3.2s` interval per question)\n"
        "Use `/help` to view all available commands."
    )


@bot_client.on(events.NewMessage(pattern=r"^/help$"))
async def cmd_help(event):
    if not is_admin(event.sender_id):
        return

    await event.reply(
        "📖 **HimQuiz Extractor – Help & Command Guide**\n\n"
        "**1️⃣ How to Extract a Quiz:**\n"
        "• **Official @QuizBot:** Send `quiz:<Quiz_ID>` (e.g., `quiz:jaS8PshN`) or the `t.me/QuizBot?start=...` link.\n"
        "• **@advance_quiz_bot:** Forward or share the quiz card directly into this chat.\n\n"
        "**2️⃣ Available Commands:**\n"
        "• `/start` – Start the bot & check connection\n"
        "• `/status` – View active job progress & queue list\n"
        "• `/done` – Stop current quiz early & export collected questions\n"
        "• `/cancel` – Abort current job without saving\n"
        "• `/clear` – Clear all pending jobs in the queue\n"
        "• `/help` – Show this guide"
    )


@bot_client.on(events.NewMessage(pattern=r"^/status$"))
async def cmd_status(event):
    if not is_admin(event.sender_id):
        return

    lines = ["📊 **Current System Status**\n"]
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
    if job_queue:
        for idx, item in enumerate(job_queue, start=1):
            lines.append(f"  `#{idx}` • `{item['job_id']}` (`@{item['provider']}`)")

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
        return  # Zero response for unauthorized users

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
        f"• **Queue Position:** `#{queue_pos}`\n\n"
        f"You will be notified as soon as extraction starts."
    )


async def main():
    if not all([API_ID, API_HASH, SESSION_STRING, BOT_TOKEN, ADMIN_ID]):
        logger.error("Missing required secrets: API_ID, API_HASH, SESSION_STRING, BOT_TOKEN, or ADMIN_ID.")
        return

    await user_client.start()
    await bot_client.start(bot_token=BOT_TOKEN)
    logger.info("HimQuiz Extractor started successfully (Admin-Only Mode).")

    try:
        await bot_client.send_message(
            ADMIN_ID,
            "🟢 **HimQuiz Extractor is Online!**\n\n"
            "• **Host:** GitHub Actions\n"
            "• **Admin Lock:** Enabled\n"
            "• **Anti-FloodWait:** `3.2s` per question\n\n"
            "Send a quiz ID or forward a quiz card to begin."
        )
    except Exception as e:
        logger.warning(f"Could not notify admin on startup: {e}")

    asyncio.create_task(queue_worker())
    await asyncio.gather(
        user_client.run_until_disconnected(),
        bot_client.run_until_disconnected(),
    )


if __name__ == "__main__":
    asyncio.run(main())