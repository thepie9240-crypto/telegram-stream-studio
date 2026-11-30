"""Render paths/user from this checkout; install only this bot's guard/log rules."""
import grp,os,pwd,shutil,subprocess,sys,tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

def main():
    if os.geteuid()==0:raise SystemExit('Run as your regular PM2 user with sudo access.')
    user=pwd.getpwuid(os.geteuid());group=grp.getgrgid(user.pw_gid).gr_name;pm2=shutil.which('pm2')
    if not pm2:raise SystemExit('Install PM2 and add it to PATH first.')
    python=ROOT/'.venv/bin/python'
    if not python.exists():raise SystemExit('Install the .venv first.')
    # systemd/logrotate path quoting is intentionally strict; ordinary spaces
    # are supported, control characters and configuration metacharacters are not.
    for value in (str(ROOT),user.pw_name,user.pw_dir,pm2):
        if any(c in value for c in '\n\r\0"\\%'):raise SystemExit('Unsupported service path or username')
    unit=f'''[Unit]
Description=Stream Studio bot health recovery
After=network-online.target pm2-{user.pw_name}.service
Wants=network-online.target

[Service]
Type=oneshot
User={user.pw_name}
Group={group}
WorkingDirectory="{ROOT}"
Environment="PM2_HOME={Path(os.environ.get('PM2_HOME',str(Path(user.pw_dir)/'.pm2')))}"
Environment="PM2_BINARY={pm2}"
Environment="PATH={Path(pm2).parent}:/usr/local/bin:/usr/bin:/bin"
ExecStart="{python}" "{ROOT/'service_guard.py'}"
TimeoutStartSec=60
KillMode=process
'''
    timer='''[Unit]
Description=Check Stream Studio bot every minute
[Timer]
OnBootSec=90s
OnUnitActiveSec=60s
RandomizedDelaySec=10s
Unit=telegram-stream-bot-guard.service
[Install]
WantedBy=timers.target
'''
    logs=f'''"{ROOT/'logs/out.log'}" "{ROOT/'logs/error.log'}" {{
    daily
    maxsize 5M
    rotate 7
    compress
    delaycompress
    missingok
    notifempty
    copytruncate
    su {user.pw_name} {group}
}}
'''
    with tempfile.TemporaryDirectory(prefix='stream-studio-service-') as folder:
        for name,content,target in [('guard.service',unit,'/etc/systemd/system/telegram-stream-bot-guard.service'),
            ('guard.timer',timer,'/etc/systemd/system/telegram-stream-bot-guard.timer'),
            ('logs',logs,'/etc/logrotate.d/telegram-stream-bot')]:
            source=Path(folder)/name;source.write_text(content)
            subprocess.run(['sudo','install','-o','root','-g','root','-m','644',str(source),target],check=True)
    subprocess.run(['sudo','systemctl','daemon-reload'],check=True)
    subprocess.run(['sudo','systemctl','enable','--now','telegram-stream-bot-guard.timer'],check=True)
    subprocess.run(['sudo','logrotate','--debug','/etc/logrotate.d/telegram-stream-bot'],check=True)
    print('Installed this bot\'s timer and log rotation. Other PM2 applications were not restarted.')

if __name__=='__main__':main()
