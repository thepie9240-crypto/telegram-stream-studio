import json,unittest
from websockets.asyncio.client import connect
import test_studio

class SetupProtocolTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_studio.BridgeTests.asyncSetUp
    asyncTearDown=test_studio.BridgeTests.asyncTearDown

    async def test_package_failure_has_correct_bot_message(self):
        async with connect(self.url) as ws:
            await ws.send(json.dumps({'token':'test-token','version':2}))
            self.assertEqual(json.loads(await ws.recv())['type'],'runtime')
            await ws.send(json.dumps({'type':'setup_error','stage':'packages'}))
            error=json.loads(await ws.recv())
            self.assertEqual(error['type'],'error')
            self.assertIn('packages / fonts',error['message'])
            self.assertIn('T4 connection error එකක් නොවේ',error['message'])
        self.assertFalse(self.bridge.ready)
