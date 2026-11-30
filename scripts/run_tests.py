"""Offline tests with fresh fake credentials. Never load an operator .env."""
import importlib,inspect,os,secrets,sys,tempfile,unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
os.environ['PYTHON_DOTENV_DISABLED']='1'
os.environ.update(API_ID='12345',API_HASH='0'*32,BOT_TOKEN='not-a-real-bot-token',
    PAIRING_CODE=secrets.token_urlsafe(24),COLAB_VPS_HOST='example.invalid',DATABASE_GROUP_ID='-1001234567890')
from cryptography.fernet import Fernet
os.environ['CONFIG_KEY']=Fernet.generate_key().decode()

def main():
    # Fixtures replace DATA themselves. Module-level import side effects must
    # also stay outside the operator's real encrypted state and login DB.
    with tempfile.TemporaryDirectory(prefix='stream-studio-tests-') as folder:
        import bot
        bot.DATA=Path(folder);bot.DOWNLOADS=bot.DATA/'downloads';bot.DOWNLOADS.mkdir()
        suite=unittest.TestSuite();loader=unittest.TestLoader()
        modules=sys.argv[1:] or [p.stem for p in sorted(ROOT.glob('test_*.py'))]
        for name in modules:
            module=importlib.import_module(name)
            for _,cls in inspect.getmembers(module,inspect.isclass):
                if issubclass(cls,unittest.TestCase) and cls.__module__==module.__name__:suite.addTests(loader.loadTestsFromTestCase(cls))
        print('Offline suite:',suite.countTestCases(),'tests; no real Telegram login, messages or group calls.',flush=True)
        result=unittest.TextTestRunner(verbosity=1).run(suite)
        raise SystemExit(not result.wasSuccessful())

if __name__=='__main__':main()
