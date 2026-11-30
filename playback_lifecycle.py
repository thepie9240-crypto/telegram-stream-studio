"""One pause deadline per live job; repeated events never renew it."""
import asyncio,math,time

PAUSE_TIMEOUT=30*60
POLL=1

def position(app):
    value=float(app.position)
    if not math.isfinite(value):value=0
    duration=getattr(app,'stream_duration',0)
    return max(0,min(value,duration)) if duration else max(0,value)

def set_paused(app,paused,*,timeout=None):
    paused=bool(paused)
    if paused:
        if getattr(app,'pause_deadline',None) is None:
            app.pause_deadline=time.monotonic()+(PAUSE_TIMEOUT if timeout is None else timeout)
    else:app.pause_deadline=None
    app.playback_paused=paused

def check_resume(app):
    deadline=getattr(app,'pause_deadline',None)
    if app.playback_paused and deadline is not None and time.monotonic()>=deadline:
        from bot import UserError
        raise UserError('The 30-minute pause window expired. Start a new stream from Library.')

async def watchdog(app,job,token):
    while not job.done() and app.playback_id==token:
        if app.playback_paused:
            set_paused(app,True)
            if time.monotonic()>=app.pause_deadline:
                app.pause_expired=True;app.watch_resume_expired=True;app.stop_requested=True
                job.cancel()
                return
            try:await asyncio.wait_for(app.panel(app.progress),3)
            except Exception:pass
        await asyncio.sleep(POLL)
