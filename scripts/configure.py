"""Interactive private configuration; never print or replace credentials."""
import getpass,os,secrets,sys
from pathlib import Path
from cryptography.fernet import Fernet

ROOT=Path(__file__).resolve().parents[1]

def safe(value):
    value=value.strip()
    if any(c in value for c in '\n\r\0\'"'):raise ValueError('Use a plain value without quotes or newlines.')
    return value

def main():
    destination=ROOT/'.env'
    if destination.exists():raise SystemExit('.env already exists. Edit it privately; CONFIG_KEY protects existing settings.')
    api=safe(input('Your Telegram API ID: '));assert api.isdecimal() and int(api)>0,'Invalid API ID'
    api_hash=safe(getpass.getpass('Your Telegram API hash (hidden): '))
    if len(api_hash)!=32 or any(c not in '0123456789abcdefABCDEF' for c in api_hash):raise ValueError('Invalid API hash')
    token=safe(getpass.getpass('Your BotFather token (hidden): '))
    if ':' not in token or not token.split(':',1)[0].isdecimal():raise ValueError('Invalid bot token')
    host=safe(input('Your VPS public IP or DNS name: '))
    if not host or any(c.isspace() for c in host) or '/' in host:raise ValueError('Enter an IP or DNS name, without a URL path')
    database=safe(input('Optional database group/channel signed ID (Enter to disable): ')) or '0'
    if int(database)>0:raise ValueError('Use a negative group/channel ID, or 0 to disable')
    pairing=secrets.token_urlsafe(24)
    values={'API_ID':api,'API_HASH':api_hash,'BOT_TOKEN':token,'PAIRING_CODE':pairing,
            'CONFIG_KEY':Fernet.generate_key().decode(),'COLAB_VPS_HOST':host,'DATABASE_GROUP_ID':database}
    fd=os.open(destination,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as out:out.write(''.join(f'{k}={v}\n' for k,v in values.items()))
    print('Private .env created. Back it up privately; never commit it.')
    print('Pair your owner in your bot PRIVATE chat with: /start <PAIRING_CODE from .env>')

if __name__=='__main__':main()
