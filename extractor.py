import asyncio
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from config import API_ID, API_HASH, SESSION_STRING
from providers import extract_quiz
from database import save_question
from rate_limiter import floodwait_sleep

async def run_extraction(quiz_id, progress_callback):
    # StringSession keeps the user login in GitHub Secrets; no interactive login on Actions.
    from telethon.sessions import StringSession
    client = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("SESSION_STRING is invalid or expired. Generate a fresh user session.")
        async def checkpoint(number, body, options, answer, explanation):
            save_question(quiz_id, number, body, options, answer, explanation)

        while True:
            try:
                return await extract_quiz(client, quiz_id, progress_callback, checkpoint)
            except FloodWaitError as e:
                await floodwait_sleep(e.seconds)
    finally:
        await client.disconnect()
