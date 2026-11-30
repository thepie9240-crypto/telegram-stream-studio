"""Read-only setup checks. No login, connection script, or secret is printed."""
import argparse,os,platform,shutil,subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--no-config',action='store_true');args=parser.parse_args()
    failures=[]
    def check(label,ok):
        print(('OK   ' if ok else 'FAIL ')+label)
        if not ok:failures.append(label)
    check('Linux host',platform.system()=='Linux')
    check('Python 3.12 or newer',sys.version_info>=(3,12))
    for name in ('ffmpeg','ffprobe','ssh','pm2'):check(name+' in PATH',bool(shutil.which(name)))
    if shutil.which('ffmpeg'):
        filters=subprocess.check_output(['ffmpeg','-hide_banner','-filters'],text=True,stderr=subprocess.DEVNULL)
        for name in ('subtitles','azmq'):check('FFmpeg '+name+' filter',name in filters)
    for folder in ('unified-publisher','direct-publisher','hd-publisher'):
        binary=ROOT/folder/'packetizer-linux';check(folder+' executable',binary.is_file() and os.access(binary,os.X_OK))
    if not args.no_config:
        from dotenv import dotenv_values
        from cryptography.fernet import Fernet
        env=dotenv_values(ROOT/'.env')
        for key in ('API_ID','API_HASH','BOT_TOKEN','PAIRING_CODE','CONFIG_KEY','COLAB_VPS_HOST'):
            value=env.get(key) or '';check(key+' configured',bool(value) and not value.startswith(('YOUR_','GENERATE_','REPLACE_')))
        try:Fernet((env.get('CONFIG_KEY') or '').encode());valid=True
        except Exception:valid=False
        check('CONFIG_KEY is a valid Fernet key',valid)
        for name in ('colab_transfer_key','colab_host_key.pub'):check('Colab '+name+' exists',(ROOT/'data'/name).is_file())
        check('.env not group/world readable',not (ROOT/'.env').exists() or not ((ROOT/'.env').stat().st_mode&0o077))
    raise SystemExit(bool(failures))

if __name__=='__main__':main()
