"""Manual Watch recovery: never compete with another device's call connection."""
import asyncio,contextlib,time,logging
from telethon import functions,types,errors
from watch_mode import WatchError
from playback_lifecycle import PAUSE_TIMEOUT,position,set_paused,check_resume
from call_sources import check_sources

WINDOW=PAUSE_TIMEOUT
POLL=2
LOG=logging.getLogger(__name__)

def source_id(value):return int(value)&0xffffffff

async def own_participants(app,client,call):
    uid=app.state.get('account_id')
    if not isinstance(uid,int) or uid<=0:
        me=await asyncio.wait_for(client.get_me(),6)
        uid=getattr(me,'id',None)
    if not isinstance(uid,int) or uid<=0:raise WatchError('Cannot verify the streaming account. Refresh and try again.')
    members=await asyncio.wait_for(client(functions.phone.GetGroupParticipantsRequest(
        call=call,ids=[types.InputPeerSelf()],sources=[],offset='',limit=10)),6)
    # Never infer ownership from a changed participant count, source alone,
    # response ordering, or an unrelated member returned by the server.
    return [p for p in members.participants if isinstance(getattr(p,'peer',None),types.PeerUser)
            and p.peer.user_id==uid and not getattr(p,'left',False)]

class WatchInterrupted(WatchError):
    def __init__(self,position,call=None,sources=(),ended=False,reason='connection_lost'):
        super().__init__('Watch publishing paused; manual Play is required.')
        self.position=position;self.call=call;self.sources=tuple(sources);self.ended=ended;self.reason=reason

async def call_ended(client,call):
    if not call:return True
    try:
        detail=await asyncio.wait_for(client(functions.phone.GetGroupCallRequest(call,limit=1)),6)
        return isinstance(detail.call,types.GroupCallDiscarded)
    except Exception as exc:
        if type(exc).__name__ in ('GroupcallInvalidError','GroupcallAlreadyDiscardedError'):return True
        raise

async def monitor(app,client,call,sources,started):
    await started.wait()
    candidate=None;candidate_position=None;observations=0;last_warning=0
    expected={source_id(s) for s in sources if s}
    main=source_id(sources[0]) if sources else None
    while True:
        await asyncio.sleep(POLL)
        try:
            joined=await asyncio.wait_for(check_sources(client,call,sources),6)
            if not isinstance(joined,(list,tuple)):continue
            joined={source_id(s) for s in joined}
            missing=bool(expected-joined)
        except Exception as exc:
            if isinstance(exc,errors.FloodWaitError):
                await asyncio.sleep(min(30,max(POLL,exc.seconds)))
                continue
            if type(exc).__name__ in ('GroupcallJoinMissingError','GroupcallInvalidError','GroupcallAlreadyDiscardedError'):
                missing=True
            else:
                # RPC/network failures are not evidence that another device
                # took over. Keep publishing and retry the observation.
                if time.monotonic()-last_warning>30:
                    LOG.warning('Watch membership check unconfirmed; kept publishing (%s)',type(exc).__name__)
                    last_warning=time.monotonic()
                # A failed membership RPC must not freeze the media bookmark.
                # Participant identity can still independently confirm takeover.
                missing=True
        if missing:
            try:ended=await call_ended(client,call)
            except Exception:ended=False
            if not ended:
                try:members=await own_participants(app,client,call)
                except Exception:
                    candidate=None;candidate_position=None;observations=0
                    continue
                replacements={source_id(p.source) for p in members if p.source and source_id(p.source)!=main}
                if any(source_id(p.source)==main for p in members) or len(replacements)!=1:
                    # Incomplete presentation checks and normal member joins
                    # cannot pause a still-owned main connection.
                    candidate=None;candidate_position=None;observations=0
                    continue
                replacement=next(iter(replacements))
                if candidate==replacement:observations+=1
                else:observations=1;candidate_position=position(app)
                candidate=replacement
                if observations<2:continue
            bookmark=position(app) if ended else candidate_position
            app.watch_interruption=WatchInterrupted(bookmark,call,sources,ended,
                reason='call_ended' if ended else 'streaming_account_replaced')
            app.position=bookmark;app.position_updated=time.monotonic()
            await app.terminate_ffmpeg()
            return
        candidate=None;candidate_position=None;observations=0

async def can_resume(app,client,entity,state):
    """Do not kick the manual device, change an RTMP call, or end anyone's call."""
    current=await asyncio.wait_for(app.existing_call(client,entity),8)
    if not current:return
    detail=await asyncio.wait_for(client(functions.phone.GetGroupCallRequest(current,limit=1)),6)
    if getattr(detail.call,'rtmp_stream',False) or getattr(detail.call,'schedule_date',None):
        raise WatchError('A different RTMP/scheduled call is active. End it manually before resuming Watch Together.')
    members=await own_participants(app,client,current)
    old={source_id(s) for s in state.get('sources',())}
    manual=[p.source for p in members if source_id(p.source) not in old]
    if manual:
        # Participant rows can briefly outlive Leave. Check the actual binding
        # instead of treating a stale row as an active manual device.
        try:joined=await asyncio.wait_for(check_sources(client,current,manual),6)
        except Exception as exc:
            if type(exc).__name__ in ('GroupcallJoinMissingError','GroupcallInvalidError','GroupcallAlreadyDiscardedError'):return
            raise WatchError('Cannot verify the manual device connection yet. Wait a moment and press Play again.') from exc
        if not isinstance(joined,(list,tuple)):
            raise WatchError('Cannot verify the manual device connection yet. Refresh and press Play again.')
        if {source_id(s) for s in manual}&{source_id(s) for s in joined}:
            raise WatchError('Leave the Video Chat on the streaming account’s PC/mobile, then press Play.')

async def publish(app,client,entity,info,opus,*,limit_seconds=0):
    from live_packets import publish as publish_packets
    saved=None;state=None
    app.watch_resume_expired=False;app.watch_joined_once=False
    try:
        while True:
            app.watch_interruption=None
            app.watch_cycle_live=False
            try:
                data={**info,'_watch_recovery':True}
                if saved is not None:
                    data['_resume_position']=saved
                    async def guard():await can_resume(app,client,entity,state)
                    data['_resume_guard']=guard
                await publish_packets(app,client,entity,data,opus,limit_seconds=limit_seconds)
                return
            except asyncio.CancelledError:raise
            except (WatchError,errors.RPCError,OSError,asyncio.TimeoutError) as exc:
                if app.stop_requested:raise
                if isinstance(exc,WatchInterrupted):
                    saved=max(0,min(float(exc.position),info['duration']))
                    reference=exc.call;sources=exc.sources;ended=exc.ended
                elif app.watch_joined_once:
                    saved=max(0,min(app.position,info['duration']))
                    reference=getattr(app,'watch_call_ref',None);sources=getattr(app,'watch_join_sources',())
                    try:ended=await call_ended(client,reference)
                    except Exception:ended=False
                else:raise
                LOG.warning('Watch recovery paused: reason=%s; exception=%s',
                    'call_ended' if ended else getattr(exc,'reason','publisher_stopped'),type(exc).__name__)
                # Every continuous pause has one deadline, regardless of cause.
                previous_deadline=state.get('deadline') if state and not app.watch_cycle_live else None
                set_paused(app,True,timeout=WINDOW)
                state={'position':saved,'call':reference,'sources':sources,'deadline':previous_deadline or app.pause_deadline,
                       'reason':'call_ended' if ended else 'device_or_connection','reconnecting':False}
                pending=getattr(app,'watch_resume_future',None)
                if pending and not pending.done():pending.set_exception(WatchError('Resume did not connect. Leave the manual call and try Play again within the remaining window.'))
            app.watch_recovery_state=state;set_paused(app,True,timeout=WINDOW);app.phase='watch_waiting'
            app.position=saved;app.position_updated=time.monotonic();app.audio_switch=None
            signal=asyncio.Event()
            async def resume(action,value):
                if action!='pause' or value:raise WatchError('Use Play to resume this saved Watch position.')
                check_resume(app)
                deadline=state['deadline']
                if deadline is not None and time.monotonic()>=deadline:raise WatchError('Resume expired. Start a new stream from Library.')
                # Only an explicit authorized Play request can enter this path.
                await can_resume(app,client,entity,state)
                if deadline is not None and time.monotonic()>=deadline:raise WatchError('Resume expired. Start a new stream from Library.')
                state['reconnecting']=True
                future=asyncio.get_running_loop().create_future();app.watch_resume_future=future
                signal.set()
                await app.panel(app.progress,force=True)
                try:await asyncio.wait_for(asyncio.shield(future),35)
                except asyncio.TimeoutError as exc:raise WatchError('Resume is still connecting. Check the live panel before trying again.') from exc
            app.playback_ctl=resume
            await app.panel(app.progress,force=True)
            while not signal.is_set():
                if state['deadline'] is not None and time.monotonic()>=state['deadline']:
                    app.watch_resume_expired=True
                    return
                try:await asyncio.wait_for(signal.wait(),POLL)
                except asyncio.TimeoutError:pass
                if signal.is_set():break
                await app.panel(app.progress)
            # Rejoining is now explicitly authorized. Existing normal calls are
            # reused; a new normal call is created only if the old one ended.
            app.phase='joining_video_chat'
    finally:
        app.watch_recovery_state=None
        pending=getattr(app,'watch_resume_future',None)
        if pending and not pending.done():pending.set_exception(WatchError('Watch recovery ended.'))
        app.watch_resume_future=None
