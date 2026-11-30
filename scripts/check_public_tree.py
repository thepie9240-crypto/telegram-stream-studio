"""Check publishable filenames/content without printing possible secret values."""
import re,subprocess,sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
PATTERNS={
    'GitHub token':re.compile(r'gh[pousr]_'+r'[A-Za-z0-9_]{30,}|github_pat_'+r'[A-Za-z0-9_]{30,}'),
    'Telegram bot token':re.compile(r'\b\d{7,12}:[A-Za-z0-9_-]{30,}\b'),
    'private key':re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----'),
}

def files():
    if (ROOT/'.git').exists():
        data=subprocess.check_output(['git','ls-files','--cached','--others','--exclude-standard','-z'],cwd=ROOT)
        return [ROOT/name.decode() for name in data.split(b'\0') if name]
    skipped={'.git','.venv','.calls-venv','.tools','__pycache__','data','logs','work'}
    return [p for p in ROOT.rglob('*') if p.is_file() and not skipped.intersection(p.relative_to(ROOT).parts)]

def main():
    failures=[];count=0
    for path in files():
        relative=path.relative_to(ROOT);count+=1
        if path.name=='.env' or path.name.startswith('.env.') and path.name!='.env.example' or path.suffix in ('.key','.pem','.enc','.session') or path.name in ('PRIVATE_SESSION.txt','connect_colab.py') or {'data','logs','work'}.intersection(relative.parts):
            failures.append((str(relative),'private runtime file'));continue
        if path.suffix=='.ttf':continue
        try:content=path.read_text(encoding='utf-8')
        except UnicodeDecodeError:failures.append((str(relative),'unexpected binary'));continue
        for label,pattern in PATTERNS.items():
            if pattern.search(content):failures.append((str(relative),label))
        if path.suffix=='.ipynb':
            import json
            book=json.loads(content)
            if any(c.get('outputs') or c.get('execution_count') is not None for c in book['cells'] if c['cell_type']=='code'):
                failures.append((str(relative),'saved notebook outputs'))
    for path,label in failures:print('FAIL',path,label)
    print('Public tree:',count,'files;',len(failures),'findings. Secret values are never printed.')
    raise SystemExit(bool(failures))

if __name__=='__main__':main()
