"""Portable installation defaults, private config generation and disabled export."""
import asyncio,base64,importlib.util,json,os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch

ROOT=Path(__file__).resolve().parent

class ConfigurationTests(unittest.TestCase):
    def test_configure_generates_private_keys_without_overwriting(self):
        spec=importlib.util.spec_from_file_location('public_configure',ROOT/'scripts/configure.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            with patch.object(module,'ROOT',folder),patch('builtins.input',side_effect=['12345','example.invalid','']),patch.object(module.getpass,'getpass',side_effect=['1'*32,'12345:placeholder']),patch('builtins.print'):
                module.main()
            from dotenv import dotenv_values
            values=dotenv_values(folder/'.env')
            self.assertEqual(values['COLAB_VPS_HOST'],'example.invalid');self.assertEqual(values['DATABASE_GROUP_ID'],'0')
            from cryptography.fernet import Fernet
            Fernet(values['CONFIG_KEY'].encode());self.assertGreater(len(values['PAIRING_CODE']),24)
            self.assertEqual((folder/'.env').stat().st_mode&0o077,0)
            before=(folder/'.env').read_bytes()
            with patch.object(module,'ROOT',folder),self.assertRaises(SystemExit):module.main()
            self.assertEqual((folder/'.env').read_bytes(),before)

    def test_colab_requires_the_operators_host(self):
        import gpu_bridge
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'data').mkdir()
            (root/'data/colab_transfer_key').write_text('fixture')
            (root/'data/colab_host_key.pub').write_text('ssh-ed25519 fixture')
            with patch.object(gpu_bridge,'__file__',str(root/'gpu_bridge.py')),patch.dict(os.environ,{'COLAB_VPS_HOST':''}):
                with self.assertRaises(gpu_bridge.GpuError):gpu_bridge.GpuBridge(NS()).ticket('fixture')
            with patch.object(gpu_bridge,'__file__',str(root/'gpu_bridge.py')),patch.dict(os.environ,{'COLAB_VPS_HOST':'example.invalid'}):
                result=gpu_bridge.GpuBridge(NS()).ticket('fixture')
                payload=json.loads(base64.urlsafe_b64decode(result+'='*(-len(result)%4)))
                self.assertEqual(payload['host'],'example.invalid')

class DisabledExportTests(unittest.IsolatedAsyncioTestCase):
    async def test_zero_database_disables_registration_and_messages(self):
        import database_export
        app=NS(state={'owner':42},bot=NS(get_input_entity=AsyncMock(),send_message=AsyncMock()))
        event=NS(raw_text='/vps_telegram',is_private=False,chat_id=0,sender_id=42)
        with patch.object(database_export,'DATABASE_GROUP',0):
            await database_export.register(app)
            self.assertTrue(await database_export.message(app,event))
        app.bot.get_input_entity.assert_not_awaited();app.bot.send_message.assert_not_awaited()
