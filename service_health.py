"""Non-sensitive runtime snapshots and durable atomic writes."""
import asyncio,contextlib,json,logging,os,tempfile,time
from pathlib import Path

LOG=logging.getLogger('streambot')

def atomic_write(path,content,*,durable=False):
    path=Path(path);temporary=None
    try:
        with tempfile.NamedTemporaryFile(prefix='.'+path.name+'-',suffix='.tmp',dir=path.parent,delete=False) as out:
            temporary=Path(out.name);temporary.chmod(0o600);out.write(content);out.flush()
            if durable:os.fsync(out.fileno())
        temporary.replace(path)
        if durable and hasattr(os,'O_DIRECTORY'):
            try:
                fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
                try:os.fsync(fd)
                finally:os.close(fd)
            except OSError:LOG.warning('Directory sync unavailable after atomic settings commit')
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)

def running(task):return bool(task is not None and not task.done())

def snapshot(app,*,offline=False):
    from video_library import MAX_VIDEOS
    job=running(getattr(app,'job',None)) and not offline
    live=job and bool(getattr(app,'stream_info',None) and getattr(app,'playback_id',None))
    preparing=running(getattr(app,'preparation_task',None)) and not offline
    exporting=running(getattr(app,'export_task',None)) and not offline
    phase='offline' if offline else getattr(app,'phase','idle') if job else 'preparing' if preparing else 'exporting' if exporting else 'idle'
    return {'pid':os.getpid(),'updated_at':time.time(),'phase':phase,'job_active':bool(job),'stream_active':bool(live),
            'paused':bool(live and app.playback_paused),'preparing':bool(preparing),'exporting':bool(exporting),
            'library_count':len(app.state.get('videos',[])),'library_limit':MAX_VIDEOS,
            'connected':False if offline else bool(getattr(app.bot,'is_connected',lambda:False)())}

def write_snapshot(app,path,*,offline=False):
    atomic_write(path,json.dumps(snapshot(app,offline=offline)).encode())

async def heartbeat(app,path):
    last_warning=0
    while True:
        try:write_snapshot(app,path)
        except Exception as exc:
            if time.monotonic()-last_warning>60:
                LOG.warning('Health snapshot failed: %s',type(exc).__name__);last_warning=time.monotonic()
        await asyncio.sleep(10)

@contextlib.contextmanager
def single_instance(path):
    import fcntl
    with open(path,'a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RuntimeError('The bot is already running; use its existing PM2 process.') from None
        try:yield
        finally:fcntl.flock(lock,fcntl.LOCK_UN)
