import ast,base64,json,zlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from studio_bridge import connection_script, StudioBridge

class Tests(unittest.IsolatedAsyncioTestCase):
    async def test_inline_config_roundtrip_without_prompt(self):
        config={'v':2,'token':'private-test','runtime_sha256':'a'*64,'key':'test-key'}
        code=connection_script(config)
        compile(code,'connect_colab.py','exec')
        self.assertNotIn('getpass',code)
        self.assertNotIn('__STUDIO_CONNECTION__',code)
        constants=[n.value for n in ast.walk(ast.parse(code)) if isinstance(n,ast.Constant) and isinstance(n.value,str)]
        found=[]
        for value in constants:
            try: found.append(json.loads(zlib.decompress(base64.b64decode(value))))
            except Exception: pass
        self.assertIn(config,found)

    async def test_offer_sends_script_without_ticket_message(self):
        app=SimpleNamespace(busy=True,state={'videos':[]},send=AsyncMock())
        bridge=StudioBridge(app)
        config={'v':1,'key':'test','host_key':'test'}
        bridge.ticket=lambda token:base64.urlsafe_b64encode(json.dumps(config).encode()).decode()
        await bridge.offer()
        self.assertEqual(app.send.await_count,2)
        self.assertNotIn('PRIVATE CONNECTION TICKET',''.join(c.args[0] for c in app.send.await_args_list))
        self.assertIn('zlib.decompress',app.send.await_args_list[-1].args[0])
