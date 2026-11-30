"""Run on YOUR computer in a private terminal. No codes are sent to the bot.
Install: python -m pip install Telethon==1.45.0
Run: python create_session.py
"""
import asyncio
from getpass import getpass
import os
from pathlib import Path

from telethon import TelegramClient
from telethon.sessions import StringSession


async def main():
    api_id = int(input('Your API ID: ').strip())
    api_hash = getpass('Your API HASH (hidden): ').strip()
    client = TelegramClient(StringSession(), api_id, api_hash)
    try:
        await client.start(phone=lambda: input('Phone number (+countrycode): ').strip(),
                           code_callback=lambda: getpass('Telegram login code (hidden): ').strip(),
                           password=lambda: getpass('Telegram 2FA password (hidden): '))
        path = Path(__file__).resolve().parent / 'PRIVATE_SESSION.txt'
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as out:
            out.write(client.session.save())
        print('Session saved to:', path)
        print('Keep this file private. Paste its contents into your OWN bot Settings, then delete the file.')
    finally:
        await client.disconnect()


if __name__ == '__main__':
    asyncio.run(main())
