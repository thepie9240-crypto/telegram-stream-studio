import sys,unittest,subprocess,os,tempfile,zipfile,json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import studio_client

class SetupTests(unittest.TestCase):
    def test_installed_runtime_skips_network_installers(self):
        def version(name):return {'telethon':'1.45.0','cryptg':'0.5.2','tqdm':'4.67.1','fonttools':'4.55.0'}[name]
        with patch('importlib.metadata.version',side_effect=version),patch.object(studio_client.shutil,'which',return_value='/usr/bin/tool'),patch.object(studio_client.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='Noto Sans Sinhala')),patch.object(studio_client,'setup_step') as installer:
            studio_client.setup()
            installer.assert_not_called()

    def test_missing_system_fonts_never_runs_apt(self):
        def version(name):return '1.45.0' if name=='telethon' else '0.5.2'
        with patch('importlib.metadata.version',side_effect=version),patch.object(studio_client.shutil,'which',return_value='/usr/bin/tool'),patch.object(studio_client.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='DejaVu Sans')),patch.object(studio_client,'setup_step') as installer:
            studio_client.setup()
            installer.assert_not_called()

    def test_bundle_fonts_render_without_fontconfig_commands(self):
        from studio_bridge import runtime_bundle
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory);archive=folder/'runtime.zip';archive.write_bytes(runtime_bundle())
            script='''import os,sys,subprocess
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
import studio_client,subtitle_tools
studio_client.install_bundled_fonts()
folder=Path(sys.argv[2]);source=folder/'sub.srt'
source.write_text('1\\n00:00:00,000 --> 00:00:01,000\\nසිංහල පිල්ලම් English\\n',encoding='utf8')
with patch.object(subtitle_tools.shutil,'which',return_value=None):
    graph=subtitle_tools.prepare_subtitle(source,folder)
assert 'shaping=complex' in graph
result=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=s=1280x720:r=30','-vf',graph,'-frames:v','1','-f','null','-'],capture_output=True)
assert result.returncode==0,result.stderr.decode()
assert (folder/'fonts/sinhala-0.ttf').is_file()
print('PASS: ZIP font assets render without apt, fc-list or fc-match')
'''
            result=subprocess.run([sys.executable,'-c',script,str(archive),str(folder)],capture_output=True,text=True,
                                  env={**os.environ,'HOME':str(folder)},timeout=45,cwd=directory)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_setup_failure_reports_packages_not_gpu(self):
        from unittest.mock import Mock
        ws=Mock()
        with patch.object(studio_client,'setup',side_effect=RuntimeError('install failed')):
            with self.assertRaises(RuntimeError):studio_client.main(ws)
        self.assertEqual(json.loads(ws.send.call_args.args[0]),{'type':'setup_error','stage':'packages'})

    def test_stalled_installer_is_bounded(self):
        with self.assertRaisesRegex(RuntimeError,'timed out'):
            studio_client.setup_step('Test installer',[sys.executable,'-c','import time; time.sleep(30)'],.1)

    def test_install_failure_includes_diagnostic(self):
        with self.assertRaisesRegex(RuntimeError,'test diagnostic'):
            studio_client.setup_step('Test installer',[sys.executable,'-c',"import sys; print('test diagnostic'); sys.exit(3)"],10)

if __name__=='__main__':unittest.main()
