import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from test_bot import Tests, FakeMessage
import bot

class NavigationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = Tests.asyncSetUp
    asyncTearDown = Tests.asyncTearDown

    async def test_same_message_and_back(self):
        message = FakeMessage()
        message.id = 100
        event = SimpleNamespace(sender_id=42, is_private=True, chat_id=42,
                                data=b'settings', answer=AsyncMock(), get_message=AsyncMock(return_value=message))
        await self.app.callback(event)
        self.assertIn('SETTINGS', message.text)
        event.data = b'mode'
        await self.app.callback(event)
        self.assertIn('STREAM MODE', message.text)
        event.data = b'nav_back'
        await self.app.callback(event)
        self.assertIn('SETTINGS', message.text)
        event.data = b'nav_back'
        await self.app.callback(event)
        self.assertIn('STREAM STUDIO', message.text)
        self.assertFalse(self.app.bot.messages)

    async def test_background_notification_does_not_edit_menu(self):
        message = FakeMessage()
        token = bot.MENU_CONTEXT.set({'message': message, 'task': asyncio.current_task(), 'back': True})
        try:
            await asyncio.create_task(self.app.send('background notification'))
        finally:
            bot.MENU_CONTEXT.reset(token)
        self.assertEqual(message.edits, [])
        self.assertEqual(self.app.bot.messages, ['background notification'])
