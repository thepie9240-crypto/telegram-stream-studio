import asyncio,time
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock,Mock,patch
from telethon import types,functions
import bot,test_bot,watch_recovery as recovery

class RecoveryTests(IsolatedAsyncioTestCase):
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown
    def setup_state(self):
        app=self.app;app.playback_id='token';app.stream_duration=100;app.stream_audio=1;app.position=12.3;app.state['account_id']=42
        app.stream_info={'file':'video.mkv','name':'Video','duration':100,'unified':True}
        app.panel=AsyncMock();app.existing_call=AsyncMock(return_value=types.InputGroupCall(1,2))
        call=types.GroupCall(id=1,access_hash=2,participants_count=1,unmuted_video_limit=0,version=1)
        client=AsyncMock(return_value=SimpleNamespace(call=call,participants=[]))
        return app,client,types.InputPeerChannel(1,2),app.stream_info

    async def wait_paused(self):
        for _ in range(100):
            if self.app.phase=='watch_waiting':return
            await asyncio.sleep(.01)
        self.fail('no paused recovery state')

    async def test_takeover_waits_for_manual_play_and_preserves_position(self):
        app,client,entity,info=self.setup_state();count=0
        async def publisher(*args,**kwargs):
            nonlocal count
            count+=1
            if count==1:raise recovery.WatchInterrupted(12.3,types.InputGroupCall(1,2),(111,222))
            self.assertEqual(args[3]['_resume_position'],12.3)
            app.watch_resume_future.set_result(True)
        with patch('live_packets.publish',side_effect=publisher),patch.object(recovery,'POLL',.02):
            app.job=asyncio.create_task(recovery.publish(app,client,entity,info,[]))
            await self.wait_paused();await asyncio.sleep(.06)
            self.assertEqual(count,1);self.assertTrue(app.playback_paused);self.assertEqual(app.stream_audio,1)
            self.assertGreater(app.watch_recovery_state['deadline'],time.monotonic())
            # Same account is still on a manual device: refuse to kick it.
            client.return_value=SimpleNamespace(call=SimpleNamespace(rtmp_stream=False,schedule_date=None),participants=[SimpleNamespace(peer=types.PeerUser(42),source=999,left=False)])
            async def manual_rpc(request):
                return [999] if isinstance(request,functions.phone.CheckGroupCallRequest) else client.return_value
            client.side_effect=manual_rpc
            with self.assertRaisesRegex(Exception,'Leave the Video Chat'):await app.playback_ctl('pause',False)
            self.assertEqual(count,1)
            client.return_value=SimpleNamespace(call=SimpleNamespace(rtmp_stream=False,schedule_date=None),participants=[])
            await app.playback_ctl('pause',False);await app.job
            self.assertEqual(count,2)

    async def test_ended_call_expires_without_any_automatic_join(self):
        app,client,entity,info=self.setup_state()
        publisher=AsyncMock(side_effect=recovery.WatchInterrupted(12.3,types.InputGroupCall(1,2),(111,),ended=True))
        with patch('live_packets.publish',publisher),patch.object(recovery,'WINDOW',.06),patch.object(recovery,'POLL',.01):
            app.job=asyncio.create_task(recovery.publish(app,client,entity,info,[]))
            await self.wait_paused();await app.job
            self.assertTrue(app.watch_resume_expired);self.assertEqual(publisher.await_count,1)

    async def test_active_call_also_expires_after_pause_window(self):
        app,client,entity,info=self.setup_state()
        publisher=AsyncMock(side_effect=recovery.WatchInterrupted(8,types.InputGroupCall(1,2),(111,)))
        with patch('live_packets.publish',publisher),patch.object(recovery,'WINDOW',.08),patch.object(recovery,'POLL',.01):
            app.job=asyncio.create_task(recovery.publish(app,client,entity,info,[]))
            await self.wait_paused();self.assertIsNotNone(app.watch_recovery_state['deadline'])
            await asyncio.wait_for(app.job,.5);self.assertTrue(app.watch_resume_expired)

    async def test_missing_join_sources_freezes_last_confirmed_position(self):
        app,client,entity,info=self.setup_state();app.terminate_ffmpeg=AsyncMock()
        client.side_effect=[[],SimpleNamespace(call=types.GroupCallDiscarded(id=1,access_hash=2,duration=10))]
        ready=asyncio.Event();ready.set()
        with patch.object(recovery,'POLL',.01):await recovery.monitor(app,client,types.InputGroupCall(1,2),(111,222),ready)
        self.assertIsInstance(app.watch_interruption,recovery.WatchInterrupted)
        self.assertEqual(app.watch_interruption.position,12.3);self.assertTrue(app.watch_interruption.ended)
        app.terminate_ffmpeg.assert_awaited_once()

    async def test_failed_health_checks_cannot_rewind_takeover_bookmark_to_zero(self):
        app,client,entity,info=self.setup_state();app.terminate_ffmpeg=AsyncMock()
        app.watch_confirmed_position=0;app.position=0;checks=0
        async def rpc(request):
            nonlocal checks
            if isinstance(request,functions.phone.CheckGroupCallRequest):
                checks+=1;app.position=checks*20
                raise ConnectionError('membership check unavailable')
            if isinstance(request,functions.phone.GetGroupParticipantsRequest):
                return SimpleNamespace(participants=[SimpleNamespace(peer=types.PeerUser(42),source=111 if checks<3 else 999,left=False)])
            return SimpleNamespace(call=types.GroupCall(id=1,access_hash=2,participants_count=1,unmuted_video_limit=0,version=1))
        client.side_effect=rpc;ready=asyncio.Event();ready.set()
        with patch.object(recovery,'POLL',.001):await recovery.monitor(app,client,types.InputGroupCall(1,2),(111,222),ready)
        self.assertEqual(app.watch_interruption.position,60);self.assertEqual(app.position,60)

    async def test_leave_with_stale_participant_row_allows_play(self):
        app,client,entity,info=self.setup_state()
        async def rpc(request):
            if isinstance(request,functions.phone.CheckGroupCallRequest):return []
            return SimpleNamespace(call=SimpleNamespace(rtmp_stream=False,schedule_date=None),participants=[
                SimpleNamespace(peer=types.PeerUser(42),source=999,left=False)])
        client.side_effect=rpc
        await recovery.can_resume(app,client,entity,{'sources':(111,222)})

    def test_primitive_source_vector_reader_survives_no_updates_wrapper(self):
        import struct
        from telethon.extensions import BinaryReader
        from telethon.errors.common import TypeNotFoundError
        from call_sources import SourceCheckWithoutUpdates
        payload=struct.pack('<IIiii',0x1cb5c415,3,111,222,-1)
        with self.assertRaises(TypeNotFoundError):BinaryReader(payload).tgread_object()
        self.assertEqual(SourceCheckWithoutUpdates.read_result(BinaryReader(payload)),[111,222,-1])

    async def monitor_member_change(self,checks,participants):
        app,client,entity,info=self.setup_state();app.terminate_ffmpeg=AsyncMock();count=0
        async def rpc(request):
            nonlocal count
            if isinstance(request,functions.phone.CheckGroupCallRequest):
                if count>=len(checks):raise asyncio.CancelledError()
                value=checks[count];count+=1
                if isinstance(value,Exception):raise value
                return value
            if isinstance(request,functions.phone.GetGroupParticipantsRequest):return SimpleNamespace(participants=participants)
            return SimpleNamespace(call=types.GroupCall(id=1,access_hash=2,participants_count=len(participants),unmuted_video_limit=0,version=1))
        client.side_effect=rpc;ready=asyncio.Event();ready.set()
        with patch.object(recovery,'POLL',.001):
            try:await recovery.monitor(app,client,types.InputGroupCall(1,2),(111,222),ready)
            except asyncio.CancelledError:pass
        return app

    async def test_normal_member_join_with_partial_presentation_check_does_not_pause(self):
        app=await self.monitor_member_change([[111]]*4,[
            SimpleNamespace(peer=types.PeerUser(77),source=999,left=False),
            SimpleNamespace(peer=types.PeerUser(42),source=111,left=False)])
        app.terminate_ffmpeg.assert_not_awaited();self.assertIsNone(getattr(app,'watch_interruption',None))

    async def test_member_join_transient_empty_check_does_not_pause(self):
        app=await self.monitor_member_change([[],[111,222],[111,222]],[
            SimpleNamespace(peer=types.PeerUser(42),source=111,left=False)])
        app.terminate_ffmpeg.assert_not_awaited()

    async def test_rpc_failures_are_not_evidence_of_device_takeover(self):
        app=await self.monitor_member_change([ConnectionError('temporary')]*4,[
            SimpleNamespace(peer=types.PeerUser(42),source=111,left=False)])
        app.terminate_ffmpeg.assert_not_awaited()

    async def test_only_streaming_user_source_replacement_pauses(self):
        app=await self.monitor_member_change([[]]*4,[
            SimpleNamespace(peer=types.PeerUser(77),source=111,left=False),
            SimpleNamespace(peer=types.PeerUser(42),source=999,left=False)])
        app.terminate_ffmpeg.assert_awaited_once();self.assertIsInstance(app.watch_interruption,recovery.WatchInterrupted)

    async def test_other_members_and_unconfirmed_self_absence_cannot_pause(self):
        app=await self.monitor_member_change([[]]*4,[SimpleNamespace(peer=types.PeerUser(77),source=999,left=False)])
        app.terminate_ffmpeg.assert_not_awaited()

    async def test_one_transient_self_source_change_does_not_pause(self):
        app,client,entity,info=self.setup_state();app.terminate_ffmpeg=AsyncMock();checks=0
        async def rpc(request):
            nonlocal checks
            if isinstance(request,functions.phone.CheckGroupCallRequest):
                checks+=1
                if checks>3:raise asyncio.CancelledError()
                return []
            if isinstance(request,functions.phone.GetGroupParticipantsRequest):
                return SimpleNamespace(participants=[SimpleNamespace(peer=types.PeerUser(42),source=999 if checks==1 else 111,left=False)])
            return SimpleNamespace(call=types.GroupCall(id=1,access_hash=2,participants_count=2,unmuted_video_limit=0,version=1))
        client.side_effect=rpc;ready=asyncio.Event();ready.set()
        with patch.object(recovery,'POLL',.001):
            with self.assertRaises(asyncio.CancelledError):await recovery.monitor(app,client,types.InputGroupCall(1,2),(111,222),ready)
        app.terminate_ffmpeg.assert_not_awaited()

    async def test_resume_ignores_unrelated_members_and_normalizes_source_ids(self):
        app,client,entity,info=self.setup_state()
        client.return_value=SimpleNamespace(call=SimpleNamespace(rtmp_stream=False,schedule_date=None),participants=[
            SimpleNamespace(peer=types.PeerUser(77),source=999,left=False),
            SimpleNamespace(peer=types.PeerUser(42),source=0xffffffff,left=False)])
        await recovery.can_resume(app,client,entity,{'sources':(-1,)})

    async def test_play_after_expiry_is_rejected(self):
        app,client,entity,info=self.setup_state()
        publisher=AsyncMock(side_effect=recovery.WatchInterrupted(9,types.InputGroupCall(1,2),(111,),ended=True))
        with patch('live_packets.publish',publisher),patch.object(recovery,'WINDOW',.03),patch.object(recovery,'POLL',.1):
            app.job=asyncio.create_task(recovery.publish(app,client,entity,info,[]));await self.wait_paused()
            control=app.playback_ctl;await asyncio.sleep(.04)
            with self.assertRaisesRegex(Exception,'expired'):await control('pause',False)
            await app.job;self.assertEqual(publisher.await_count,1)

    async def test_failed_resume_keeps_original_deadline_and_requires_another_click(self):
        app,client,entity,info=self.setup_state();count=0
        async def publisher(*args,**kwargs):
            nonlocal count
            count+=1
            if count==1:
                app.watch_joined_once=True
                app.watch_call_ref=types.InputGroupCall(1,2);app.watch_join_sources=(111,)
                raise recovery.WatchInterrupted(12.3,app.watch_call_ref,(111,),ended=True)
            if count==2:raise recovery.WatchError('temporary connection failure')
            self.assertEqual(args[3]['_resume_position'],12.3)
            app.watch_resume_future.set_result(True)
        with patch('live_packets.publish',side_effect=publisher),patch.object(recovery,'WINDOW',2),patch.object(recovery,'POLL',.01):
            app.job=asyncio.create_task(recovery.publish(app,client,entity,info,[]))
            await self.wait_paused();deadline=app.watch_recovery_state['deadline']
            with self.assertRaisesRegex(recovery.WatchError,'Resume did not connect'):await app.playback_ctl('pause',False)
            await self.wait_paused();await asyncio.sleep(.04)
            self.assertEqual(count,2);self.assertEqual(app.watch_recovery_state['deadline'],deadline)
            await app.playback_ctl('pause',False);await app.job
            self.assertEqual(count,3)

    async def test_manual_play_recreates_ended_call_path_with_saved_position(self):
        app,client,entity,info=self.setup_state();count=0
        app.existing_call=AsyncMock(return_value=None)
        async def publisher(*args,**kwargs):
            nonlocal count
            count+=1
            if count==1:raise recovery.WatchInterrupted(12.3,types.InputGroupCall(1,2),(111,),ended=True)
            await args[3]['_resume_guard']()
            self.assertEqual(args[3]['_resume_position'],12.3)
            app.watch_cycle_live=True;app.watch_resume_future.set_result(True)
        with patch('live_packets.publish',side_effect=publisher),patch.object(recovery,'POLL',.01):
            app.job=asyncio.create_task(recovery.publish(app,client,entity,info,[]))
            await self.wait_paused();await asyncio.sleep(.04);self.assertEqual(count,1)
            await app.playback_ctl('pause',False);await app.job
            self.assertEqual(count,2);self.assertFalse(app.watch_resume_expired)

    async def test_old_separate_cache_ignores_previous_recovery_marker(self):
        import json,watch_hd
        app,client,entity,info=self.setup_state()
        app.watch.prepare_call=AsyncMock();app.watch_interruption=recovery.WatchInterrupted(8)
        for name in ('legacy.ivf','legacy.ogg'):(self.downloads/name).touch()
        data={**info,'watch_hd':{'video':'legacy.ivf','audio':'legacy.ogg','duration':100,'codec':'vp8'}}
        app.state['audio']=0
        proc=SimpleNamespace(returncode=0,wait=AsyncMock(return_value=0),
            stdin=SimpleNamespace(write=Mock(),drain=AsyncMock()),stdout=SimpleNamespace(readline=AsyncMock(side_effect=[
                json.dumps({'event':'ready'}).encode(),json.dumps({'event':'live','position':100}).encode(),
                json.dumps({'event':'ended'}).encode(),b''])))
        with patch.object(asyncio,'create_subprocess_exec',AsyncMock(return_value=proc)):
            await watch_hd.publish_hd(app,client,SimpleNamespace(title='Local'),data)
        self.assertEqual(app.phase,'watch_together_hd');self.assertTrue(app.panel.await_count)
