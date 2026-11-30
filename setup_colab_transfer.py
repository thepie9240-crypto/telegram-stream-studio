"""Create a dedicated, forwarding-only SSH identity. Preserve existing users."""
from pathlib import Path
import pwd
import subprocess
import tempfile
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


root = Path(__file__).resolve().parent
data = root / 'data'
data.mkdir(mode=0o700,parents=True,exist_ok=True)
data.chmod(0o700)
key_path = data / 'colab_transfer_key'
if not key_path.exists():
    key = Ed25519PrivateKey.generate()
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                                           serialization.NoEncryption()))
    key_path.chmod(0o600)
key = serialization.load_ssh_private_key(key_path.read_bytes(),password=None)
public = key.public_key().public_bytes(serialization.Encoding.OpenSSH,serialization.PublicFormat.OpenSSH)
key_path.with_suffix('.pub').write_bytes(public+b' streambot-colab-transfer\n')
(data / 'colab_host_key.pub').write_text(Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text())
try:
    pwd.getpwnam('colab-encode')
except KeyError:
    run('sudo', 'useradd', '--create-home', '--shell', '/usr/sbin/nologin', '--comment',
        'Streambot forwarding-only Colab transfer', 'colab-encode')
home=Path(pwd.getpwnam('colab-encode').pw_dir)
run('sudo', 'install', '-d', '-m', '700', '-o', 'colab-encode', '-g', 'colab-encode', str(home/'.ssh'))
line = ('restrict,port-forwarding,permitopen="127.0.0.1:8768",command="/usr/bin/false" ' +
        key_path.with_suffix('.pub').read_text().strip() + '\n')
destination=home/'.ssh/authorized_keys'
existing=''
if subprocess.run(['sudo','test','-f',str(destination)]).returncode==0:
    existing=subprocess.check_output(['sudo','cat',str(destination)],text=True)
if line.strip() not in existing.splitlines():
    with tempfile.NamedTemporaryFile(mode='w',prefix='stream-studio-authorized-',delete=False) as out:
        out.write(existing.rstrip()+'\n'+line if existing else line);authorized=Path(out.name)
    try:
        run('sudo','install','-m','600','-o','colab-encode','-g','colab-encode',str(authorized),str(destination))
    finally:authorized.unlink(missing_ok=True)
configuration = '/etc/ssh/sshd_config'
original = subprocess.check_output(['sudo', 'cat', configuration], text=True)
marker = '# Streambot: forwarding-only Colab account'
block = '''
# Streambot: forwarding-only Colab account
Match User colab-encode
    AuthenticationMethods publickey
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    AllowTcpForwarding local
    PermitOpen 127.0.0.1:8768
    AllowStreamLocalForwarding no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTTY no
    PermitTunnel no
    ForceCommand /usr/bin/false
Match all
'''
if marker not in original:
    run('sudo', 'cp', '-p', configuration, configuration + '.streambot-before-colab')
    run('sudo', 'tee', '-a', configuration, input=block, text=True, stdout=subprocess.DEVNULL)
    try:
        run('sudo', '/usr/sbin/sshd', '-t')
    except Exception:
        run('sudo', 'cp', '-p', configuration + '.streambot-before-colab', configuration)
        raise
    run('sudo', 'systemctl', 'reload', 'ssh')
print('Restricted SSH identity installed; existing SSH users remain unchanged.')
