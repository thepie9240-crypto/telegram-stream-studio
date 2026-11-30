import subprocess,sys
from pathlib import Path
import unittest

class Tests(unittest.TestCase):
    def test_direct_errors_keep_details_under_real_main_module_identity(self):
        script=r'''
import ast,asyncio,sys,types
from pathlib import Path
from unittest.mock import AsyncMock,patch
p=Path(sys.argv[1]);sys.path.insert(0,str(p.parent))
tree=ast.parse(p.read_text())
# Load the actual entrypoint without starting its Telegram service loop.
tree.body=tree.body[:-1]
m=types.ModuleType('__main__');m.__file__=str(p)
sys.modules['__main__']=m
exec(compile(tree,str(p),'exec'),m.__dict__)
import bot,direct_video
assert bot is m
async def check():
 app=object.__new__(m.StreamBot);app.send=AsyncMock();app.video_path=lambda info:Path('unused.mkv')
 meta={'streams':[{'codec_type':'video','codec_name':'hevc'},{'codec_type':'audio','codec_name':'aac'}]}
 with patch.object(direct_video,'inspect_media',AsyncMock(return_value=meta)):
  try:await direct_video.prepare(app,{},'watch')
  except m.UserError as error:await app.report_error(error)
  else:raise AssertionError('Expected codec rejection')
 text=app.send.call_args.args[0]
 assert 'hevc' in text and 'Opus' in text,text
 print('PASS: direct codec error details preserved under python bot.py entrypoint')
asyncio.run(check())
'''
        result=subprocess.run([sys.executable,'-c',script,str(Path(__file__).with_name('bot.py').resolve())],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
