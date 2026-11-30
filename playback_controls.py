"""Serialized, stream-scoped controls; old message buttons cannot steer new jobs."""
import asyncio,time

def buttons(app):
    from telethon import Button
    if not getattr(app,'playback_ctl',None) or not getattr(app,'playback_id',None):return []
    token=app.playback_id
    return [[Button.inline('▶ Play' if app.playback_paused else '⏸ Pause',f'pb:{token}:toggle'.encode())],
            [Button.inline('⏪ −10s',f'pb:{token}:back'.encode()),Button.inline('⏩ +10s',f'pb:{token}:forward'.encode())]]

def estimate(app):
    value=app.position
    if not getattr(app,'playback_paused',False):value+=max(0,time.monotonic()-getattr(app,'position_updated',time.monotonic()))
    duration=getattr(app,'stream_duration',0)
    return max(0,min(value,max(0,duration-.1))) if duration else max(0,value)

async def callback(app,token,action):
    from bot import UserError
    if token!=app.playback_id or not app.busy or not app.playback_ctl:raise UserError('මේ playback buttons පැරණියි. දැනට live status message එක භාවිත කරන්න.')
    if app.audio_lock.locked():raise UserError('Control එකක් ක්‍රියාත්මකයි. තත්පරයක් බලා නැවත ඔබන්න.')
    async with app.audio_lock:
        from playback_lifecycle import check_resume
        check_resume(app)
        if action=='toggle':await app.playback_ctl('pause',not app.playback_paused)
        elif action in ('back','forward'):
            await app.playback_ctl('seek',estimate(app)+(10 if action=='forward' else -10))
        else:raise UserError('Unknown playback control.')
    await app.panel(app.progress,force=True)

async def keyframe(source,target,duration):
    """Fast Matroska cue seek. Report actual preceding keyframe, no video encode."""
    import json
    target=max(0,min(float(target),max(0,duration-.1)))
    proc=await asyncio.create_subprocess_exec('ffprobe','-v','error','-read_intervals',f'{target:.3f}%+#1',
        '-select_streams','v:0','-show_packets','-show_entries','packet=pts_time,flags','-of','json',str(source),
        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
    try:data,_=await asyncio.wait_for(proc.communicate(),10)
    except BaseException:
        proc.kill();await proc.wait();raise
    packets=json.loads(data).get('packets',[]) if proc.returncode==0 else []
    if not packets or 'K' not in packets[0].get('flags',''):
        from bot import UserError
        raise UserError('Seek keyframe එක ලබාගත නොහැකි වුණා. දැනට stream එක නතර කළේ නැහැ.')
    return max(0,float(packets[0]['pts_time']))
