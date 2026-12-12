import asyncio, re
from telethon import functions
from telethon.errors import FloodWaitError
from config import (QUIZBOT_USERNAME, ADVANCE_USERNAME, POLL_CHECK_INTERVAL,
                    QUESTION_TIMEOUT)
from rate_limiter import SafePacer, floodwait_sleep

def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())

async def click_button(message, candidates, pacer):
    buttons = getattr(message, "buttons", None) or []
    for row_index, row in enumerate(buttons):
        for col_index, button in enumerate(row):
            label = norm(getattr(button, "text", ""))
            if any(norm(candidate) in label for candidate in candidates):
                await pacer.wait()
                await message.click(i=row_index, j=col_index)
                await pacer.mark()
                return True
    return False

async def latest_messages(client, peer, limit=25):
    return [m async for m in client.iter_messages(peer, limit=limit, reverse=True)]

def extract_poll(message):
    poll = getattr(message, "poll", None)
    if not poll:
        return None
    question = getattr(poll, "question", None)
    question_text = getattr(question, "text", "") or ""
    answers = getattr(poll, "answers", []) or []
    options = []
    for idx, item in enumerate(answers):
        text = getattr(getattr(item, "text", None), "text", "") or ""
        letter = chr(65 + idx) if idx < 26 else str(idx + 1)
        options.append(f"({letter}) {text}")
    if not question_text or not options:
        return None
    return question_text, options, answers

async def reveal_poll_answer(client, peer, message, answers, pacer):
    # Telegram quiz polls reveal correct_answers after a vote. The first option
    # is selected deliberately; this may count as an answer in the user's account.
    try:
        await pacer.wait()
        first_option = answers[0].option
        await client(functions.messages.SendVoteRequest(
            peer=peer, msg_id=message.id, options=[first_option]
        ))
        await pacer.mark()
    except FloodWaitError as e:
        await floodwait_sleep(e.seconds)
        return await reveal_poll_answer(client, peer, message, answers, pacer)
    await asyncio.sleep(1.5)
    updated = await client.get_messages(peer, ids=message.id)
    updated_poll = getattr(updated, "poll", None) if updated else None
    correct = getattr(updated_poll, "correct_answers", None) or []
    answer = ""
    if correct:
        target = correct[0]
        for idx, item in enumerate(answers):
            if item.option == target:
                answer = chr(97 + idx) if idx < 26 else str(idx + 1)
                break
    explanation = getattr(updated_poll, "solution", "") or ""
    return answer, explanation

async def wait_for_provider_message(client, peer, after_id, timeout=QUESTION_TIMEOUT):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        messages = await latest_messages(client, peer, 20)
        for msg in reversed(messages):
            if msg.id > after_id:
                return msg
        await asyncio.sleep(POLL_CHECK_INTERVAL)
    raise TimeoutError("No new quiz message arrived before timeout.")

async def identify_and_start(client, quiz_id):
    """Try each provider; provider flow is button-label driven."""
    pacer = SafePacer()
    for provider in (QUIZBOT_USERNAME, ADVANCE_USERNAME):
        peer = await client.get_entity(provider)
        before = (await client.get_messages(peer, limit=1))[0].id if await client.get_messages(peer, limit=1) else 0
        await pacer.wait()
        await client.send_message(peer, quiz_id)
        await pacer.mark()
        try:
            msg = await wait_for_provider_message(client, peer, before, timeout=20)
        except TimeoutError:
            continue

        # Walk the known UI stages; ignore absent stages, but require a poll eventually.
        for _ in range(8):
            text = norm(getattr(msg, "message", ""))
            if extract_poll(msg):
                return provider, peer, msg, pacer
            clicked = False
            if provider.lower() == QUIZBOT_USERNAME.lower():
                clicked = await click_button(msg, ["i am ready", "ready"], pacer)
            else:
                if "skip all advance" in text or getattr(msg, "buttons", None):
                    clicked = await click_button(msg, ["start", "skip all advance", "quick start", "i am ready"], pacer)
            if not clicked:
                # Try the next message, since providers may send a new stage message.
                try:
                    msg = await wait_for_provider_message(client, peer, msg.id, timeout=20)
                except TimeoutError:
                    break
            else:
                try:
                    msg = await wait_for_provider_message(client, peer, msg.id, timeout=20)
                except TimeoutError:
                    break
        # If this provider sent a poll later, use the next attempt's timeout.
    raise RuntimeError("Could not identify a supported quiz flow. Check the quiz ID and provider username/button labels.")

async def extract_quiz(client, quiz_id, progress_callback, checkpoint_callback):
    provider, peer, current, pacer = await identify_and_start(client, quiz_id)
    title = "Telegram Quiz"
    extracted = []
    seen_ids = set()
    missing = 0
    idle_rounds = 0

    # Process each new poll in message order. Polls can arrive over multiple updates.
    while idle_rounds < 3:
        messages = await latest_messages(client, peer, 40)
        new_poll_found = False
        for msg in messages:
            if msg.id in seen_ids:
                continue
            parsed = extract_poll(msg)
            if not parsed:
                continue
            seen_ids.add(msg.id)
            new_poll_found = True
            body, options, answers = parsed
            answer, explanation = await reveal_poll_answer(client, peer, msg, answers, pacer)
            if not answer:
                missing += 1
            number = len(extracted) + 1
            extracted.append((number, body, options, answer, explanation))
            await checkpoint_callback(number, body, options, answer, explanation)
            await progress_callback(len(extracted), None)
            # After voting, providers commonly advance automatically or expose a Next button.
            fresh = await client.get_messages(peer, ids=msg.id)
            if fresh:
                await click_button(fresh, ["next", "continue", "next question"], pacer)
        if new_poll_found:
            idle_rounds = 0
        else:
            idle_rounds += 1
            await asyncio.sleep(POLL_CHECK_INTERVAL)
        # Stop after provider appears complete.
        latest = messages[-1] if messages else None
        if latest and any(k in norm(getattr(latest, "message", "")) for k in
                          ["quiz completed", "completed", "result", "no more questions"]):
            break

    if not extracted:
        raise RuntimeError("No Telegram quiz polls were found. The provider may use an unsupported quiz format.")
    return provider, title, extracted, missing
