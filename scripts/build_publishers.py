"""Reproducible source builds; optional checksum-verified local Go installation."""
import argparse,hashlib,json,os,platform,re,shutil,subprocess,tarfile,tempfile,urllib.request
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
VERSION='1.26.4'

def version(binary):
    try:
        output=subprocess.check_output([str(binary),'version'],text=True)
        match=re.search(r'go(\d+)\.(\d+)\.(\d+)',output)
        return tuple(map(int,match.groups())) if match else (0,0,0)
    except (OSError,subprocess.CalledProcessError):return (0,0,0)

def toolchain(download):
    local=ROOT/'.tools/go/bin/go'
    for candidate in (shutil.which('go'),str(local)):
        if candidate and version(candidate)>=(1,26,4):return str(candidate)
    if not download:raise SystemExit('Install Go >=1.26.4 or rerun with --download-go (Linux only).')
    if platform.system()!='Linux':raise SystemExit('Automatic Go setup supports Linux. Install Go manually on this platform.')
    architecture={'x86_64':'amd64','aarch64':'arm64'}.get(platform.machine())
    if not architecture:raise SystemExit('Automatic Go setup supports amd64 and arm64.')
    if (ROOT/'.tools/go').exists():raise SystemExit('An older local Go exists; upgrade it manually before retrying.')
    with urllib.request.urlopen('https://go.dev/dl/?mode=json&include=all',timeout=60) as response:releases=json.load(response)
    release=next(r for r in releases if r['version']=='go'+VERSION)
    item=next(f for f in release['files'] if f['os']=='linux' and f['arch']==architecture and f['kind']=='archive')
    tools=ROOT/'.tools';tools.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tools,prefix='go-download-') as directory:
        archive=Path(directory)/'sdk.tar.gz';digest=hashlib.sha256()
        with urllib.request.urlopen('https://go.dev/dl/'+item['filename'],timeout=60) as response,archive.open('wb') as out:
            while block:=response.read(1024**2):out.write(block);digest.update(block)
        if digest.hexdigest()!=item['sha256']:raise RuntimeError('Go checksum mismatch')
        with tarfile.open(archive) as package:package.extractall(tools,filter='data')
    return str(local)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--download-go',action='store_true');parser.add_argument('--tests',action='store_true');args=parser.parse_args()
    go=toolchain(args.download_go)
    env={**os.environ,'CGO_ENABLED':'0','GOMAXPROCS':'2','GOFLAGS':'-p=1'}
    for folder in ('unified-publisher','direct-publisher','hd-publisher'):
        print('Building',folder,flush=True)
        subprocess.run([go,'build','-trimpath','-ldflags=-s -w','-o','packetizer-linux','.'],cwd=ROOT/folder,env=env,check=True)
    if args.tests:
        subprocess.run([go,'test','-count=1','./...'],cwd=ROOT/'unified-publisher',env=env,check=True)
        subprocess.run([go,'test','-c','-o',str(ROOT/'control-test-linux'),'.'],cwd=ROOT/'unified-publisher',env=env,check=True)
    print('Publishers built from source. No prebuilt executables were downloaded.')

if __name__=='__main__':main()
