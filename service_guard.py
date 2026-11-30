"""Per-bot systemd watchdog. Never restarts another PM2 application."""
import argparse,json,os,subprocess,time,shutil
from pathlib import Path

ROOT=Path(__file__).resolve().parent
NAME='telegram-stream-bot'

def reason(app,health,now):
    if app is None:return 'missing'
    status=app['pm2_env'].get('status')
    if status=='errored':return 'errored'
    if status!='online':return None # Respect an intentional PM2 stop or restart.
    uptime=app['pm2_env'].get('pm_uptime',0)/1000
    if now-uptime<300:return None
    if not health or health.get('pid')!=app.get('pid'):return 'missing heartbeat'
    if health and health.get('pid')==app.get('pid') and now-health.get('updated_at',now)>180:
        return 'stale heartbeat'
    return None

def pm2(*args):
    binary=os.environ.get('PM2_BINARY') or shutil.which('pm2')
    if not binary:raise RuntimeError('PM2 not found in PATH; install it before enabling the guard.')
    result=subprocess.run([binary,*args],capture_output=True,text=True,timeout=25)
    if result.returncode:raise RuntimeError('PM2 command failed')
    return result.stdout

def read(path):
    try:return json.loads(path.read_text())
    except (OSError,ValueError):return {}

def main(check=False):
    now=time.time();data=ROOT/'data';maintenance=data/'maintenance.flag'
    if maintenance.exists() and now-maintenance.stat().st_mtime<900:
        print('Maintenance in progress');return
    raw=pm2('jlist');apps=None
    for line in reversed(raw.splitlines()):
        try:value=json.loads(line)
        except ValueError:continue
        if isinstance(value,list):apps=value;break
    if apps is None:raise RuntimeError('Invalid PM2 status response')
    app=next((a for a in apps if a.get('name')==NAME),None)
    problem=reason(app,read(data/'health.json'),now)
    if check:print('Bot health:',problem or 'healthy / supervised');return
    if not problem:return
    last=read(data/'guard-last.json')
    if now-last.get('restart_at',0)<300:return
    if problem=='missing':
        # A PM2 daemon can disappear while the Python service survives. Do
        # not create a second bot or steal its Telegram session in that case.
        import fcntl
        with open(data/'service.lock','a+b') as lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return
            fcntl.flock(lock,fcntl.LOCK_UN)
    import shutil
    if shutil.disk_usage(data).free<128*1024**2:
        print('Low disk space; automatic restart deferred');return
    from service_health import atomic_write
    atomic_write(data/'guard-last.json',json.dumps({'restart_at':now,'reason':problem}).encode())
    if problem=='missing':pm2('start',str(ROOT/'ecosystem.config.cjs'),'--only',NAME)
    else:pm2('restart',NAME)
    print('Recovered bot:',problem)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--check',action='store_true');args=parser.parse_args()
    main(args.check)
