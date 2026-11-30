import unittest,time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,Mock,patch
from telethon import types
import bot,account_settings
from test_bot import Tests as Fixtures

class Tests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=Fixtures.asyncSetUp
    asyncTearDown=Fixtures.asyncTearDown

    def candidate(self,identifier=999):
        return NS(connect=AsyncMock(),get_me=AsyncMock(return_value=NS(id=identifier,first_name='New',bot=False)),
                  session=NS(save=Mock(return_value='new-private-session')),disconnect=AsyncMock())

    async def install(self,candidate):
        with patch.object(account_settings,'StringSession',return_value=object()),patch.object(account_settings,'TelegramClient',return_value=candidate):
            await self.app.set_session('1valid')

    async def test_different_stream_account_preserves_owner_and_valid_group(self):
        self.app.state.update(owner=42,session='old',group=-100123,group_title='Old')
        old=NS(disconnect=AsyncMock());self.app.user=old
        candidate=self.candidate()
        self.app.resolve_group=AsyncMock(return_value=(candidate,NS(id=123,title='Existing')))
        with patch.object(account_settings.utils,'get_peer_id',return_value=-100123):await self.install(candidate)
        self.assertEqual(self.app.state['owner'],42)
        self.assertEqual(self.app.state['account_id'],999)
        self.assertEqual(self.app.state['group'],-100123)
        self.assertIs(self.app.user,candidate);old.disconnect.assert_awaited_once()
        self.app.resolve_group.assert_awaited_once_with(-100123,client=candidate)

    async def test_invalid_candidate_keeps_old_connection_and_settings(self):
        old=NS(disconnect=AsyncMock());self.app.user=old
        self.app.state['session']='old'
        candidate=self.candidate();candidate.get_me.return_value=None
        with self.assertRaises(bot.UserError):await self.install(candidate)
        self.assertEqual(self.app.state['session'],'old');self.assertIs(self.app.user,old)
        old.disconnect.assert_not_awaited();candidate.disconnect.assert_awaited_once()

    async def test_disk_failure_rolls_back_without_disconnect_old(self):
        old=NS(disconnect=AsyncMock());self.app.user=old
        self.app.state['session']='old';before=self.app.state.copy()
        self.app.persist=Mock(side_effect=OSError('disk'))
        candidate=self.candidate()
        with self.assertRaises(OSError):await self.install(candidate)
        self.assertEqual(self.app.state,before);self.assertIs(self.app.user,old)
        old.disconnect.assert_not_awaited();candidate.disconnect.assert_awaited_once()

    async def test_inaccessible_old_group_is_cleared_for_new_valid_account(self):
        self.app.state.update(group=-100123,group_title='Old')
        self.app.resolve_group=AsyncMock(side_effect=bot.UserError('No rights'))
        candidate=self.candidate();await self.install(candidate)
        self.assertIsNone(self.app.state['group']);self.assertIsNone(self.app.state['group_title'])
        self.assertIs(self.app.user,candidate)

    async def test_network_failure_during_group_check_keeps_old_setup(self):
        self.app.state.update(session='old',group=-100123)
        before=self.app.state.copy()
        self.app.resolve_group=AsyncMock(side_effect=TimeoutError())
        candidate=self.candidate()
        with self.assertRaises(TimeoutError):await self.install(candidate)
        self.assertEqual(self.app.state,before);candidate.disconnect.assert_awaited_once()

    async def test_group_update_validates_before_commit_and_accepts_raw_id(self):
        self.app.state.update(group=-1001,group_title='Old')
        self.app.resolve_group=AsyncMock(side_effect=bot.UserError('Missing permission'))
        with self.assertRaises(bot.UserError):await self.app.set_group('1122334455')
        self.assertEqual(self.app.state['group'],-1001)
        self.app.resolve_group.assert_awaited_once_with(-1001122334455)
        self.app.resolve_group=AsyncMock(return_value=(NS(),NS(id=9,title='New')))
        with patch.object(account_settings.utils,'get_peer_id',return_value=-1009):await self.app.set_group('@newgroup')
        self.assertEqual(self.app.state['group'],-1009)

    async def test_group_persist_failure_rolls_back(self):
        self.app.state.update(group=-1001,group_title='Old')
        before=self.app.state.copy()
        self.app.resolve_group=AsyncMock(return_value=(NS(),NS(id=9,title='New')))
        self.app.persist=Mock(side_effect=OSError('disk'))
        with patch.object(account_settings.utils,'get_peer_id',return_value=-1009):
            with self.assertRaises(OSError):await self.app.set_group('-1009')
        self.assertEqual(self.app.state,before)

    async def test_active_stream_prevents_reconfiguration(self):
        self.app.call={'id':1,'access_hash':2}
        with self.assertRaises(bot.UserError):await self.app.set_session('invalid')
        with self.assertRaises(bot.UserError):await self.app.set_group('@group')

    async def test_new_streaming_account_does_not_get_bot_controls(self):
        self.app.state['owner']=42
        await self.install(self.candidate(999))
        self.app.stop=AsyncMock()
        event=NS(is_private=True,sender_id=999,raw_text='/stop',respond=AsyncMock())
        await self.app.handle_message(event)
        self.app.stop.assert_not_awaited()
        event.respond.assert_awaited_once()
        self.assertEqual(self.app.state['owner'],42)

    async def test_invalid_input_allows_retry_without_reopening_settings(self):
        self.app.pending=('group',time.monotonic()+300)
        self.app.set_group=AsyncMock(side_effect=bot.UserError('Invalid group'))
        await self.app.handle_message(NS(is_private=True,sender_id=42,raw_text='bad group'))
        self.assertEqual(self.app.pending[0],'group')
