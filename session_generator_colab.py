# Run this in Google Colab (not on the GitHub Actions runner).
# Cell 1: !pip -q install telethon
# Cell 2: run this script. Keep the printed SESSION_STRING private.
import asyncio
from telethon import TelegramClient
from telethon.sessions import StringSession
from getpass import getpass

api_id = int(input("API_ID: ").strip())
api_hash = getpass("API_HASH (input hidden): ").strip()
phone = input("Phone number with country code (e.g. +91...): ").strip()

async def main():
    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.connect()
    try:
        await client.send_code_request(phone)
        code = input("Telegram login code: ").strip()
        try:
            await client.sign_in(phone=phone, code=code)
        except Exception as e:
            if "password" not in str(e).lower():
                raise
            password = getpass("Two-step verification password: ")
            await client.sign_in(password=password)
        print("\nSESSION_STRING (add this as GitHub Secret SESSION_STRING):\n")
        print(client.session.save())
        print("\nDo not share this string or commit it to GitHub.")
    finally:
        await client.disconnect()

asyncio.run(main())
