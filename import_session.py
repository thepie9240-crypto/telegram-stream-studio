"""Optional: import session over SSH instead of sending it in a bot message."""
import asyncio
from getpass import getpass

from bot import StreamBot


async def main():
    app = StreamBot()
    if not app.state.get('owner'):
        raise SystemExit('Pair the owner using the setup link first.')
    # Main bot must be stopped before changing its state/session database.
    await app.bot.connect()
    try:
        await app.set_session(getpass('Telethon StringSession (hidden): ').strip())
        print('Account imported. Restart the PM2 service.')
    finally:
        if app.user:
            await app.user.disconnect()
        await app.bot.disconnect()


if __name__ == '__main__':
    asyncio.run(main())
