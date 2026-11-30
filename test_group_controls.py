import asyncio,re
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
import bot,test_bot,group_controls as gc
from video_library import add

class Message(test_bot.FakeMessage):
    def __init__(self,chat,text='',buttons=None):super().__init__();self.chat_id=chat;self.id=100;self.text=text;self.buttons=buttons;self.deleted=False
    async def edit(self,text,**kwargs):await super().edit(text,**kwargs);self.buttons=kwargs.get('buttons')
    async def delete(self):self.deleted=True

class FakeBot:
    def __init__(self):self.sent=[];self.get_permissions=AsyncMock(return_value=SimpleNamespace(is_admin=True,is_creator=False))
    async def send_message(self,chat,text,**kwargs):
        m=Message(chat,text,kwargs.get('buttons'));self.sent.append(m);return m

class GroupTests(IsolatedAsyncioTestCase):
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown
    def event(self,sender=77,private=False,text='',data=None,message=None):
        return SimpleNamespace(sender_id=sender,is_private=private,chat_id=sender if private else -100123,
            raw_text=text,data=data,answer=AsyncMock(),respond=AsyncMock(),get_message=AsyncMock(return_value=message or Message(-100123)))
    def configure(self):
        self.app.bot=FakeBot();self.app.state.update(group=-100123,group_title='Selected Group',control_admins={'-100123':[77]})
        self.app.bot_username='ourbot'
    def streaming(self):
        self.configure();a=self.app
        a.stream_info=add(a.state,{'file':'movie.mkv','name':'English Movie','size':100,'unified':True,'width':1920,'height':1080,
            'audio_tracks':[{'language':'jpn','title':'Japanese'},{'language':'eng','title':'English'}]})
        a.stream_group=-100123;a.active_stream_mode='watch';a.stream_duration=120;a.stream_audio=1;a.state['audio']=0
        a.playback_id='token';a.phase='watch_together_hd';a.status_message=Message(42);a.job=asyncio.create_task(asyncio.Event().wait())
        a.playback_ctl=AsyncMock()

    async def test_group_messages_and_other_commands_are_silent(self):
        self.configure();self.app.stop=AsyncMock()
        for text in ('hello','/start','/menu','/stop','/admins','/add_admin 77','/status@differentbot'):
            event=self.event(sender=42,text=text);await self.app.handle_message(event);event.respond.assert_not_awaited()
        self.app.stop.assert_not_awaited();self.assertEqual(self.app.bot.sent,[])

    async def test_one_english_group_mirror_is_updated(self):
        self.streaming();await self.app.panel('සිංහල old progress',force=True)
        self.assertEqual(len(self.app.bot.sent),1)
        message=self.app.bot.sent[0];self.assertEqual(message.chat_id,-100123)
        self.assertIn('Join the Group Video Chat',message.text);self.assertNotRegex(message.text,'[\u0d80-\u0dff]')
        self.assertIn('English',message.text);self.assertNotIn('Unmute',message.text)
        self.app.position=10;await self.app.panel('ignored',force=True)
        self.assertEqual(len(self.app.bot.sent),1);self.assertIn('00:00:10',message.text)
        self.assertIn('10s',str([[b.to_dict() for b in row] for row in message.buttons]))

    async def test_recovery_panels_show_manual_play_and_expire_together(self):
        import time
        self.streaming();a=self.app;a.playback_paused=True
        a.watch_recovery_state={'deadline':time.monotonic()+1800,'reconnecting':False}
        await a.panel('recovery',force=True)
        for message in (a.status_message,a.live_mirrors[-100123]):
            self.assertIn('WAITING FOR PLAY',message.text);self.assertIn('Resume window',message.text)
            self.assertNotIn('Leave the Video Chat',message.text)
            labels=[button.text for row in message.buttons for button in row]
            self.assertIn('▶ Play / Resume',labels);self.assertFalse(any('10s' in label for label in labels))
        await a.callback(self.event(data=b'gc:token:toggle'))
        a.playback_ctl.assert_awaited_once_with('pause',False)
        a.watch_recovery_state=None;a.watch_resume_expired=True
        await gc.update(a,ended=True)
        for message in (a.status_message,a.bot.sent[0]):
            self.assertIn('RESUME EXPIRED',message.text);self.assertEqual(message.buttons,[])

    async def test_group_controls_require_allowlist_and_current_admin(self):
        self.streaming()
        denied=self.event(sender=88,data=b'gc:token:toggle');await self.app.callback(denied)
        self.app.playback_ctl.assert_not_awaited()
        self.app.bot.get_permissions.return_value=SimpleNamespace(is_admin=False,is_creator=False)
        revoked=self.event(data=b'gc:token:toggle');await self.app.callback(revoked)
        self.app.playback_ctl.assert_not_awaited()
        self.app.bot.get_permissions.return_value=SimpleNamespace(is_admin=True,is_creator=False)
        await self.app.callback(self.event(data=b'gc:token:toggle'))
        self.app.playback_ctl.assert_awaited_once_with('pause',True)

    async def test_status_group_and_admin_private_panels(self):
        self.streaming();await self.app.panel('live',force=True);old=self.app.live_mirrors[-100123]
        await self.app.handle_message(self.event(text='/status'))
        self.assertTrue(old.deleted);new=self.app.live_mirrors[-100123]
        self.assertIsNot(new,old)
        await self.app.handle_message(self.event(private=True,text='/status'))
        self.assertIn(77,self.app.live_mirrors)
        count=len(self.app.bot.sent)
        await self.app.handle_message(self.event(sender=88,text='/status'))
        self.assertEqual(len(self.app.bot.sent),count)
        await self.app.panel('live',force=True);self.assertIn('Join',self.app.live_mirrors[77].text)

    async def test_owner_admin_add_confirm_and_revoke_flow(self):
        self.configure();self.app.state['control_admins']={}
        await self.app.handle_message(self.event(sender=42,private=True,text='/add_admin'))
        self.assertIsNotNone(self.app.admin_input)
        await self.app.handle_message(self.event(sender=42,private=True,text='77'))
        self.assertIn('STEP 2/2',self.app.bot.sent[-1].text)
        event=self.event(sender=42,private=True,data=b'adm:confirm:-100123:77',message=self.app.bot.sent[-1])
        await self.app.callback(event);self.assertEqual(gc.ids(self.app),[77])
        event.data=b'adm:delete:-100123:77';await self.app.callback(event);self.assertEqual(gc.ids(self.app),[])

    async def test_old_panel_and_other_group_cannot_control_stream(self):
        self.streaming()
        old=self.event(data=b'gc:old:toggle');await self.app.callback(old)
        other=self.event(data=b'gc:token:toggle');other.chat_id=-100999;await self.app.callback(other)
        self.app.playback_ctl.assert_not_awaited()
