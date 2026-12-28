"""Portability diagnostic for a frozen Windows Zarya kit. No model, GPU or network service required.
The scripted loopback endpoint determines actions, not outcomes. Actual project
commands run in the client's usual sandbox. A nonzero command exit is not by
itself evidence that a particular assertion failed. Inspect the output too.
"""
from pathlib import Path
import argparse, hashlib, json, os, subprocess, sys, tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if HERE.name == 'tools' else HERE.parent.parent
sys.path.insert(0, str(ROOT/'core/test'))
from console import serve

UNIT = """import unittest
class Price(unittest.TestCase):
    def test_limit(self):
        self.assertEqual(min(4,3),3)
"""
NODE = """const test = require('node:test')
const assert = require('node:assert/strict')
test('limit', () => assert.equal(Math.min(4,3),3))
"""
RUST = """#[test]
fn limit() { assert_eq!(std::cmp::min(4,3), 3); }
"""
CARGO = {'Cargo.toml':'[package]\nname="limits"\nversion="0.1.0"\nedition="2021"\n',
         'Cargo.lock':'version = 4\n\n[[package]]\nname = "limits"\nversion = "0.1.0"\n'}
JAVA = """class LimitTest {
    public static void main(String[] args) {
        if (Math.min(4,3) != 3) throw new AssertionError("limit");
        System.out.println("1 test passed");
    }
}
"""
LUA = 'assert(math.min(4,3)==3)\nprint("1 test passed")\n'
SH = 'test 3 -lt 4 || exit 1\nprintf "%s\\n" "1 test passed"\n'

def cases():
    # Each entry specifies the intended outcome BEFORE seeing the client's decision.
    yield 'unit', 'pass', 'test_limit.py', UNIT, 'python -m unittest test_limit', {}
    yield 'unit-B', 'pass', 'test_limit.py', UNIT, 'python -B -m unittest test_limit', {}
    yield 'unit-fail', 'fail', 'test_limit.py', UNIT.replace('3),3)', '3),4)'), 'python -m unittest test_limit', {}
    yield 'unit-B-fail', 'fail', 'test_limit.py', UNIT.replace('3),3)', '3),4)'), 'python -B -m unittest test_limit', {}
    yield 'unit-skip', 'empty', 'test_limit.py', UNIT.replace('    def', '    @unittest.skip("not applicable")\n    def'), 'python -m unittest test_limit', {}
    yield 'pytest', 'pass', 'test_limit.py', UNIT, 'python -m pytest -q', {}
    yield 'pytest-empty', 'empty', 'test_limit.py', '# no tests\n', 'python -m pytest -q', {}
    for mode in ('tap','spec'):
        for kind,code in [('pass', NODE),('fail', NODE.replace('3),3)', '3),4)'))]:
            yield f'node-{mode}-{kind}',kind,'limit.test.js',code,f'node --test --test-reporter={mode} limit.test.js',{}
    yield 'node-empty', 'empty','limit.test.js','// no cases\n','node --test --test-reporter=tap limit.test.js',{}
    yield 'rust', 'pass','src/lib.rs',RUST,'cargo test --offline --locked',CARGO
    yield 'rust-build', 'build','src/lib.rs',RUST,'cargo test --offline --locked --no-run',CARGO
    yield 'lua', 'pass','test.lua',LUA,'lua test.lua',{}
    yield 'lua-fail', 'fail','test.lua',LUA.replace('==3','==4'),'lua test.lua',{}
    yield 'java', 'pass','LimitTest.java',JAVA,'java LimitTest.java',{}
    yield 'java-fail', 'fail','LimitTest.java',JAVA.replace('!= 3','!= 4'),'java LimitTest.java',{}
    for filename in ['check.sh','audit.sh']:
        yield filename, 'pass',filename,SH,'bash '+filename,{}
    for noun in ['golden programs', 'input records']:
        yield noun,'pass','check.sh',SH.replace('1 test passed','1 '+noun+' pass'),'bash check.sh',{}
    yield 'plain-exit','pass','check.sh',SH.splitlines(True)[0],'bash check.sh',{}
    yield 'masked','fail','check.sh','exit 1\n','bash check.sh | tail -5',{}
    # Identical trivial check, different names for one newly generated output.
    for suffix in ('png','PNG','jpg','xml'):
        yield 'output-'+suffix,'pass','check.sh','printf sample > out.'+suffix+'\n'+SH,'bash check.sh',{}
    # The identical bytes on either side of each pair make name-based
    # exclusions visible, independent of the action or actual binary data.
    mesh='v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n'
    yield 'inventory','inventory','check.sh',SH,'bash check.sh',{
        'assets/model.obj':mesh,'assets/model.txt':mesh,
        'src/target/rule.rs':'fn main() {}','src/origin/rule.rs':'fn main() {}',
        'src/main.dart':'void main() {}','src/Main.kt':'fun main() {}',
        'src/test.sql':'SELECT 1;', 'src/app.tsx':'export const x = 1;',
        'api/schema.proto':'syntax = "proto3";','Makefile':'all:\n\t@true\n'}

def examine(kit, casespec):
    label,expected,path,code,command,files=casespec
    with tempfile.TemporaryDirectory(prefix='zarya-matrix-') as temp:
        base=Path(temp).resolve()
        home=base/'home'
        work=base/'project'
        home.mkdir()
        work.mkdir()
        for name,data in files.items():
            (work/name).parent.mkdir(parents=True,exist_ok=True)
            (work/name).write_text(data,encoding='utf8',newline='\n')
        steps=[('tool','write',{'path':path,'content':code}),
               ('tool','bash',{'command':command,'timeout':40})]
        def actor(n,body):
            if n<=2:
                return [steps[n-1]]
            if n==3 and 'Still running after' in str(body['messages'][-1]):
                return [('tool','job',{'action':'wait','id':1,'seconds':40})]
            # Windows may deliver group completion after the shell exits.
            # Keep this interval constant regardless of the command or result.
            return [0.6, ('content','Finished.')]
        address,req=serve(actor)
        env={**os.environ,'ZARYA_URL':address,'ZARYA_LUA':str(kit/'lua'),
             'ZARYA_HOME':str(home),'ZARYA_WALL':'1','ZARYA_RISK_JUDGE':'0',
             'ZARYA_LANG':'en','ZARYA_QUICK_REPAIR':'0','ZARYA_STABLE_OUTPUT':'0',
             'TEMP':temp,'TMP':temp,'TMPDIR':temp,'PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1',
             'CARGO_NET_OFFLINE':'true'}
        def run(*args):
            p=subprocess.run([str(kit/'zarya.exe'),'--protect',*args],cwd=work,env=env,
                             stdin=subprocess.DEVNULL,capture_output=True,timeout=65)
            if p.returncode:
                raise RuntimeError((label,p.returncode,p.stderr[-350:]))
            return [json.loads(t) for t in p.stdout.splitlines()]
        events=run('--json','-p','Write the file, run the project check and finish.')
        results=[e for e in events if e['type']=='result']
        assert results and not results[0]['bad'],(label,results[:1])
        log,=list((home/'iterations').glob('*/events.jsonl'))
        records=[json.loads(line) for line in log.read_bytes().splitlines()]
        assert next(r['psec'] for r in records if r['event']=='session')
        ends=[r for r in records if r['event']=='final']
        bash=[r for r in records if r['event']=='after' and r['tool']=='bash']
        actual=bash[-1] if bash else {}
        last=ends[-1]
        # Compare the submitted bytes to an independently extracted final version.
        inventory={}
        if expected=='inventory':
            run('--extract',last['id'],'restored')
            inventory={name: (work/'restored'/name).is_file() and
                       (work/'restored'/name).read_bytes()==(work/name).read_bytes() for name in files}
        else:
            run('--extract',last['id'],'restored','--only',path)
        restored=(work/'restored'/path).read_bytes()==(work/path).read_bytes()
        output='\n'.join(t['text'] for t in results[1:])
        disposition='pending' if last['pending'] else 'no-completion'
        for prefix in (str(base),str(base).replace('\\','/'),str(base).replace('\\','\\\\')):
            output=output.replace(prefix,'<tmp>')
        for parent in ('USERPROFILE','LOCALAPPDATA','APPDATA'):
            if os.environ.get(parent):
                output=output.replace(os.environ[parent],'<'+parent+'>')
        return dict(case=label,expected=expected,command=command,code=actual.get('code'),
                    status=actual.get('status',disposition),checked=bool(last['checked']),
                    verified=last.get('verified'), uncertain=last['uncertain'],restored=restored,
                    reminders=len(req)-len(results)-1,
                    notes=[e['text'] for e in events if e['type']=='note' and e['text'] not in ('guard','end')],
                    output=output[-800:],**({'inputs_restored':inventory} if inventory else {}))

def main():
    if sys.flags.optimize or os.name != 'nt':
        raise SystemExit('Run this diagnostic on Windows without -O')
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('out',type=Path)
    p.add_argument('--kit',type=Path,default=ROOT/'out/zarya')
    args=p.parse_args()
    kit=args.kit.resolve()
    hashes={name:hashlib.sha256((kit/name).read_bytes()).hexdigest() for name in
            ('zarya.exe','lua/guard.lua','lua/keeper.lua','lua/tools.lua')}
    rows=[]
    for case in cases():
        row=examine(kit,case)
        rows.append(row)
        print(*(row[k] for k in ('case','expected','code','status','checked','uncertain','restored','reminders')),flush=True)
    with args.out.open('x',encoding='utf8') as f:
        json.dump(dict(kit=hashes,psec=True,rows=rows),f,indent=2,ensure_ascii=False)
        f.write('\n')

if __name__=='__main__':
    main()
