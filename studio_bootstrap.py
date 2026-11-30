# Copy this private script from your bot into a Colab T4 cell and Run.
import base64, hashlib, io, json, socket, subprocess, sys, tempfile, zlib
def _connect_studio():
    c={}; t=ws=None
    try:
        subprocess.run([sys.executable,'-m','pip','install','-q','paramiko>=3.5,<5','websocket-client>=1.8,<2'],check=True)
        import paramiko,websocket
        c=json.loads(zlib.decompress(base64.b64decode('__STUDIO_CONNECTION__')))
        if c.get('v')!=2 or c.get('user')!='colab-encode' or c.get('ws_port')!=8768:raise ValueError('Get a fresh script from Bot → Connect Colab.')
        t=paramiko.Transport(socket.create_connection((c['host'],22),timeout=30))
        t.connect(hostkey=paramiko.Ed25519Key(data=base64.b64decode(c['host_key'].split()[1])),username=c['user'],pkey=paramiko.Ed25519Key.from_private_key(io.StringIO(c['key'])))
        t.set_keepalive(30)
        ch=t.open_channel('direct-tcpip',('127.0.0.1',8768),('127.0.0.1',0),timeout=30)
        ws=websocket.create_connection('ws://127.0.0.1:8768/',socket=ch,timeout=960,suppress_origin=True)
        ws.send(json.dumps({'token':c['token'],'version':2}))
        reply=ws.recv()
        if not reply:raise RuntimeError('Connection expired or used. Bot → Connect Colab → new script.')
        r=json.loads(reply)
        if r.get('type')!='runtime':raise RuntimeError('Connection rejected. Get a new script.')
        bundle=base64.b64decode(r['bundle'])
        if hashlib.sha256(bundle).hexdigest()!=c['runtime_sha256']:raise RuntimeError('Runtime checksum mismatch')
        c.clear()
        with tempfile.TemporaryDirectory(prefix='studio-runtime-') as tmp:
            path=tmp+'/runtime.zip'
            with open(path,'wb') as f:f.write(bundle)
            sys.path.insert(0,path)
            try:
                for module in ('progress_eta','unified_media','encode_profiles','studio_client','subtitle_tools','downloader','colab_one_cell'):sys.modules.pop(module,None)
                import studio_client
                studio_client.main(ws)
            finally:sys.path.remove(path)
    except KeyboardInterrupt:
        print('⏹ Colab disconnected. Completed library videos kept; unfinished preparation cancelled.')
    finally:
        if ws:
            try:ws.close()
            except Exception:pass
        if t:t.close()
        c.clear()
_connect_studio()
