"""English live mirrors and explicit group-admin authorization; no group chat bot."""
import asyncio,contextlib,time
from telethon import Button

def active(app):return bool(app.busy and app.stream_info and app.playback_id)
def group(app):return getattr(app,'stream_group',None) if active(app) else app.state.get('group')
def ids(app):return app.state.get('control_admins',{}).get(str(app.state.get('group')),[])

async def is_admin(app,user_id,chat=None):
    chat=chat or group(app)
    if not chat or not user_id or user_id<=0:return False
    try:
        try:permission=await asyncio.wait_for(app.bot.get_permissions(chat,user_id),5)
        except Exception:
            client,entity=await asyncio.wait_for(app.resolve_group(chat),8)
            try:permission=await asyncio.wait_for(client.get_permissions(entity,user_id),5)
            except Exception:
                # A StringSession may not know this admin's access hash yet.
                from telethon import types
                admins=await asyncio.wait_for(client.get_participants(entity,filter=types.ChannelParticipantsAdmins()),8)
                return any(person.id==user_id for person in admins)
        return bool(getattr(permission,'is_admin',False) or getattr(permission,'is_creator',False))
    except Exception:return False

async def allowed(app,event):
    private=bool(event.is_private)
    if private and event.sender_id==app.state.get('owner'):return True
    chat=group(app)
    if not private and event.chat_id!=chat:return False
    permitted=app.state.get('control_admins',{}).get(str(chat),[])
    if event.sender_id!=app.state.get('owner') and event.sender_id not in permitted:return False
    return await is_admin(app,event.sender_id,chat)

def render(app,ended=False):
    from bot import esc,bar,clock
    info=app.stream_info or {};duration=app.stream_duration or info.get('duration',0)
    mode=getattr(app,'active_stream_mode',None) or app.state.get('stream_mode','rtmp')
    title='WATCH TOGETHER' if mode=='watch' else 'RTMP · LIVE'
    connecting=app.phase in ('checking','connecting','joining_video_chat')
    recovery=getattr(app,'watch_recovery_state',None)
    expired=getattr(app,'watch_resume_expired',False) or getattr(app,'pause_expired',False)
    state='⏹ ENDED' if ended else '⏸ PAUSED' if app.playback_paused else ('CONNECTING · '+title if connecting else title)
    if ended and expired:state='RESUME EXPIRED'
    elif not ended and recovery:state='RECONNECTING' if recovery.get('reconnecting') else 'PAUSED · WAITING FOR PLAY'
    position=max(0,app.position);fraction=min(1,position/duration) if duration else 0
    index=app.stream_audio;tracks=info.get('audio_tracks',[])
    track=tracks[index] if 0<=index<len(tracks) else {}
    audio=f'{index+1} · {track.get("language","und")} · {track.get("title", "Audio")}'
    width,height=info.get('width',1280),info.get('height',720)
    codec='H.264' if mode=='rtmp' or info.get('unified') or info.get('direct') else 'VP8'
    footer='✅ Stream ended.' if ended else '🎧 <b>Join the Group Video Chat</b>'
    if ended and expired:footer='The 30-minute pause window expired. Start a new stream from Library.'
    elif not ended and recovery:
        footer='Paused at the saved position. Press Play / Resume to continue.'
        if recovery.get('deadline') is not None:
            footer+='\n⏳ Resume window: '+clock(max(0,recovery['deadline']-time.monotonic()))+' remaining.'
    elif not ended and app.playback_paused:
        footer='Press Play to continue from this position.'
        deadline=getattr(app,'pause_deadline',None)
        if deadline is not None:footer+='\n⏳ Pause expires in '+clock(max(0,deadline-time.monotonic()))+'.'
    return (f'🎬 <b>{state}</b>\n━━━━━━━━━━━━━━━━━━━━\n'
            f'👥 {esc(app.state.get("group_title") or "Streaming Group")}\n🎞 {esc(info.get("name","Video"))}\n\n'
            f'<code>{bar(fraction)}</code> {fraction:.1%}\n⏱ {clock(position)} / {clock(duration)}\n'
            f'🔊 {esc(audio)}\n📺 {codec} · {width}×{height} · {float(__import__("fractions").Fraction(info.get("fps","30"))):g} fps · {"Opus" if mode=="watch" else "AAC"}\n\n'
            + footer)

def controls(app,audio_view=False):
    token=app.playback_id
    def btn(label,action):return Button.inline(label,f'gc:{token}:{action}'.encode())
    rows=[]
    recovery=getattr(app,'watch_recovery_state',None)
    if recovery:
        if not recovery.get('reconnecting'):rows.append([btn('▶ Play / Resume','toggle')])
        rows.append([btn('⏹ Stop','stop'),btn('↻ Refresh','refresh')])
        return rows
    if audio_view:
        for i,t in enumerate((app.stream_info or {}).get('audio_tracks',[])):
            rows.append([btn(f'{"✅ " if i==app.stream_audio else ""}{i+1} · {t.get("language","und")} · {t.get("title","Audio")}'[:60],f'pick:{i}')])
        rows.append([btn('↩ Live Panel','panel')])
    elif not (app.stream_info or {}).get('direct'):rows.append([btn('🔊 Audio Track','audio')])
    if app.playback_ctl:
        rows += [[btn('▶ Play' if app.playback_paused else '⏸ Pause','toggle')],
                 [btn('⏪ −10s','back'),btn('⏩ +10s','forward')]]
    rows.append([btn('⏹ Stop','stop'),btn('↻ Refresh','refresh')])
    return rows

async def update(app,ended=False):
    async with app.mirror_lock:
        await _update(app,ended)

async def _update(app,ended=False):
    text=render(app,ended)
    if app.status_message:
        owner_view=getattr(app,'mirror_views',{}).get(app.state.get('owner'))=='audio'
        with contextlib.suppress(Exception):await app.status_message.edit(text,buttons=[] if ended else controls(app,owner_view),parse_mode='html')
    target=getattr(app,'stream_group',None)
    targets=getattr(app,'live_mirrors',{})
    if target and not ended and target not in targets:
        try:targets[target]=await app.bot.send_message(target,text,buttons=controls(app),parse_mode='html')
        except Exception as exc:
            if getattr(app,'group_panel_warning',None)!=app.playback_id:
                app.group_panel_warning=app.playback_id
                with contextlib.suppress(Exception):await app.send('⚠️ Cannot post the group live panel. Add the bot to the selected group and allow it to send messages. ('+type(exc).__name__+')')
    for chat,message in list(targets.items()):
        if chat>0 and chat!=app.state.get('owner') and chat not in ids(app):
            with contextlib.suppress(Exception):await message.edit('Stream control access has been revoked.',buttons=[])
            targets.pop(chat,None);continue
        try:
            audio_view=getattr(app,'mirror_views',{}).get(chat)=='audio'
            await message.edit(text,buttons=[] if ended else controls(app,audio_view),parse_mode='html')
        except Exception:pass
    app.live_mirrors=targets
    if ended:app.live_mirrors={};app.mirror_views={}

async def status(app,event):
    async with app.mirror_lock:
        await _status(app,event)

async def _status(app,event):
    if not active(app):return
    token=app.playback_id
    chat=event.chat_id
    now=time.monotonic()
    times=getattr(app,'status_times',{})
    if now-times.get(chat,0)<3:
        await _update(app);return
    times[chat]=now;app.status_times=times
    # A fresh status panel replaces its prior mirror; only one stays active.
    old=app.status_message if event.is_private and event.sender_id==app.state.get('owner') else app.live_mirrors.get(chat)
    if old:
        try:await old.delete()
        except Exception:
            with contextlib.suppress(Exception):await old.edit('Live panel moved to the latest /status message.',buttons=[])
    if not active(app) or app.playback_id!=token:return
    message=await app.bot.send_message(chat,render(app),buttons=controls(app),parse_mode='html')
    if event.is_private and event.sender_id==app.state.get('owner'):app.status_message=message
    else:app.live_mirrors[chat]=message
    app.mirror_views.pop(chat,None)

async def message(app,event):
    text=(event.raw_text or '').strip();parts=text.split(maxsplit=1);raw=parts[0].lower() if parts else ''
    cmd,_,mention=raw.partition('@')
    if mention and mention!=getattr(app,'bot_username','').lower():return not event.is_private
    if cmd=='/status':
        if await allowed(app,event):
            if active(app):await status(app,event)
            elif event.is_private:await app.bot.send_message(event.chat_id,'No stream is currently live.')
        return True
    if not event.is_private:return True
    if event.sender_id!=app.state.get('owner'):return False
    if cmd in ('/admins','/add_admin'):
        app.pending=None;app.admin_input=None;app.admin_message=None
        if cmd=='/add_admin':
            if len(parts)>1:await candidate(app,parts[1])
            else:await add_prompt(app)
        else:await admin_menu(app)
        return True
    pending=getattr(app,'admin_input',None)
    if pending and not cmd.startswith('/'):
        if pending[0]!=app.state.get('group') or pending[1]<time.monotonic():
            app.admin_input=None;await app.send('Admin input expired. Use /admins again.');return True
        await candidate(app,text);return True
    if cmd.startswith('/'):app.admin_input=None
    return False

async def admin_menu(app):
    app.admin_input=None
    listing='\n'.join(f'• <code>{uid}</code>' for uid in ids(app)) or 'No additional control admins.'
    app.admin_message=await app.send('🛡 <b>STREAM CONTROL ADMINS</b>\n\nSelected group: '+str(app.state.get('group'))+'\n'
                   'Access requires BOTH an approved User ID and current group-admin status.\n\n'+listing,[
        [Button.inline('➕ Add Admin',b'adm:add')],[Button.inline('➖ Remove Admin',b'adm:remove')],
        [Button.inline('↻ Refresh',b'adm:home'),Button.inline('🏠 Menu',b'home')]])

async def add_prompt(app):
    app.admin_input=(app.state.get('group'),time.monotonic()+300)
    app.admin_message=await app.send('🛡 <b>ADD CONTROL ADMIN · STEP 1/2</b>\n\nSend the numeric Telegram User ID of an existing admin in the selected group.\nUse /add_admin 123456789 to start directly.',[[Button.inline('⬅ Back / Cancel',b'adm:home')]])

async def candidate(app,text):
    from bot import UserError
    if not app.state.get('group'):raise UserError('Select a stream group first.')
    if not text.strip().isdigit() or not 0<int(text)<2**63:raise UserError('Send a valid positive numeric User ID.')
    uid=int(text)
    if not await is_admin(app,uid,app.state['group']):raise UserError('This user is not currently an admin in the selected group.')
    app.admin_input=None
    text=f'🛡 <b>ADD CONTROL ADMIN · STEP 2/2</b>\n\nVerified group admin: <code>{uid}</code>\nAllow live audio, pause/play, seek, stop and /status?\nAccount/session/settings access is not granted.'
    buttons=[
        [Button.inline('✅ Confirm Access',f'adm:confirm:{app.state["group"]}:{uid}'.encode())],
        [Button.inline('⬅ Back / Cancel',b'adm:home')]]
    message=getattr(app,'admin_message',None)
    if message:await message.edit(text,buttons=buttons,parse_mode='html')
    else:app.admin_message=await app.send(text,buttons)

async def callback(app,event):
    received=time.monotonic()
    action=event.data.decode()
    if action.startswith('adm:'):
        if not event.is_private or event.sender_id!=app.state.get('owner'):
            await event.answer('Owner-only settings.',alert=True);return True
        from bot import MENU_CONTEXT
        msg=await event.get_message();ctx=MENU_CONTEXT.set({'message':msg,'task':asyncio.current_task(),'back':False}) if msg else None
        try:
            await event.answer()
            if action=='adm:add':await add_prompt(app)
            elif action=='adm:remove':
                app.admin_input=None
                rows=[[Button.inline(f'Remove {uid}',f'adm:delete:{app.state["group"]}:{uid}'.encode())] for uid in ids(app)]
                await app.send('🛡 <b>REMOVE CONTROL ADMIN</b>\nChoose a User ID to revoke.',rows+[[Button.inline('⬅ Back',b'adm:home')]])
            elif action.startswith(('adm:confirm:','adm:delete:')):
                _,kind,gid,uid=action.split(':');gid=int(gid);uid=int(uid)
                if gid!=app.state.get('group'):raise ValueError('Selected group changed. Open /admins again.')
                values=list(ids(app))
                if kind=='confirm':
                    if not await is_admin(app,uid,gid):raise ValueError('This user is no longer a group admin.')
                    if uid not in values:values.append(uid)
                    if len(values)>32:raise ValueError('Maximum 32 approved admins per group.')
                else:values=[v for v in values if v!=uid]
                app.state.setdefault('control_admins',{})[str(gid)]=sorted(values);app.persist();await admin_menu(app)
            else:await admin_menu(app)
        except Exception as exc:await app.send('⚠️ '+__import__('html').escape(str(exc)),[[Button.inline('⬅ Back',b'adm:home')]])
        finally:
            if ctx is not None:MENU_CONTEXT.reset(ctx)
        return True
    if not action.startswith('gc:'):return False
    if not await allowed(app,event):await event.answer('Approved group admins only.',alert=True);return True
    if time.monotonic()-received>8:await event.answer('Permission check was delayed. Please tap again.',alert=True);return True
    _,token,action=action.split(':',2)
    if not active(app) or token!=app.playback_id:await event.answer('This live panel has expired.',alert=True);return True
    await event.answer()
    try:
        if action in ('audio','panel'):
            app.mirror_views[event.chat_id]='audio' if action=='audio' else 'panel'
            if event.is_private and event.sender_id==app.state.get('owner'):
                await (await event.get_message()).edit(render(app),buttons=controls(app,action=='audio'),parse_mode='html')
            else:await update(app)
        elif action.startswith('pick:'):
            from audio_controls import select
            from bot import MENU_CONTEXT
            msg=await event.get_message();ctx=MENU_CONTEXT.set({'message':msg,'task':asyncio.current_task(),'back':False})
            try:await select(app,app.stream_info['id'],int(action.split(':')[1]),token,show_menu=False)
            finally:MENU_CONTEXT.reset(ctx)
            app.mirror_views[event.chat_id]='panel';await app.panel(app.progress,force=True)
        elif action in ('toggle','back','forward'):
            from playback_controls import callback as playback
            await playback(app,token,action)
        elif action=='stop':
            await app.cancel_live_job()
        elif action=='refresh':app.mirror_views[event.chat_id]='panel';await app.panel(app.progress,force=True)
    except Exception as exc:
        from watch_mode import WatchError
        from bot import UserError
        message=str(exc) if isinstance(exc,(WatchError,UserError)) else 'Control not ready. Refresh the live panel and try again.'
        await event.answer(message[:200],alert=True)
    return True
