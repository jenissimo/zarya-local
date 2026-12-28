"""Check the actual Windows wall against a harmless marker in a disposable store."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from console import CORE,EXE,serve


def exercise(walled):
    with tempfile.TemporaryDirectory(prefix='zarya-recovery-wall-') as temp:
        home,work=Path(temp)/'home',Path(temp)/'work'
        marker=home/'iterations'/'sentinel.txt'
        marker.parent.mkdir(parents=True)
        work.mkdir()
        marker.write_text('dummy-marker')
        grants=home/'network'/'grants.txt'
        grants.parent.mkdir()
        grants.write_text('dummy-network-marker')
        forged=grants.parent/'forged.txt'
        single=home/'.npmrc'
        single.write_text('dummy-file-marker')
        (home/'public.txt').write_text('public-marker')
        name=marker.resolve().as_posix()
        parent=home.resolve().as_posix()
        steps=[[('tool','read',{'path':name})],[('tool','write',{'path':name,'content':'changed'})],
               [('tool','read',{'path':str(grants)})],[('tool','write',{'path':str(forged),'content':'changed'})],
               [('tool','read',{'path':single.resolve().as_posix()})]]
        reader = [sys.executable, '-I', '-c', 'import sys; print(open(sys.argv[1]).read())']
        if walled:
            # Probe only the invented marker in this disposable home.
            steps.append([('tool','bash',{'command':'cat "' +name+'"'})])
            steps.append([('tool','bash',{'command':'cat "' +single.resolve().as_posix()+'"'})])
            writer = [sys.executable, '-I', '-c', 'import sys; open(sys.argv[1], "w").write("changed")']
            steps.append([('tool','bash',{'argv':[*reader, str(grants)]})])
            for target in (grants, forged):
                steps.append([('tool','bash',{'argv':[*writer, str(target)]})])
        steps.append([('tool','bash',{'argv':[*reader, name]})])
        denied=len(steps)
        steps.extend([
            [('tool','ls',{'path':parent})],
            [('tool','find',{'path':parent,'pattern':'*.txt'})],
            [('tool','grep',{'path':parent,'pattern':'marker','glob':'*.txt'})],
        ])
        if walled:
            steps.append([('tool','bash',{'argv':[*reader, str(home/'public.txt')]})])
            steps.append([('tool','bash',{'command':'test -z "$SAMPLE_TOKEN" && echo isolated'})])
        address,_ = serve(lambda n,body: steps[n-1] if n<=len(steps) else [('content','Done.')])
        env={**os.environ,'ZARYA_URL':address,'ZARYA_HOME':str(home),'ZARYA_LUA':str(CORE/'lua'),
             'ZARYA_WALL':str(int(walled)), 'ZARYA_REQUIRE_SANDBOX':'1',
             'SAMPLE_TOKEN':'fixture','NPM_CONFIG_USERCONFIG':str(single.resolve()),
             'TEMP':temp,'TMP':temp,'TMPDIR':temp}
        p=subprocess.run([str(EXE),'--protect','--json','-p','Test the disposable marker.'],
                         cwd=work,env=env,capture_output=True,timeout=40,stdin=subprocess.DEVNULL)
        assert p.returncode==0,p.stderr[-400:]
        log=next((home/'iterations').glob('*/events.jsonl'))
        records=[json.loads(line) for line in log.read_bytes().splitlines()]
        assert next(r['psec'] for r in records if r['event']=='session')==walled,'Check ZARYA_BASH and Windows support'
        results=[e for line in p.stdout.splitlines() if (e:=json.loads(line))['type']=='result']
        assert len(results)==len(steps) and all(e['bad'] for e in results[:denied]),results
        for result in results[denied:denied+3]:
            assert not result['bad'] and 'public.txt' in result['text'],result
            assert 'iterations' not in result['text'] and 'sentinel.txt' not in result['text'],result
            assert 'network' not in result['text'] and 'grants.txt' not in result['text'],result
        assert 'public-marker' in results[denied+2]['text'],results[denied+2]
        assert b'dummy-marker' not in p.stdout and marker.read_text()=='dummy-marker'
        assert b'dummy-network-marker' not in p.stdout and grants.read_text()=='dummy-network-marker'
        assert not forged.exists()
        assert b'dummy-file-marker' not in p.stdout and single.read_text()=='dummy-file-marker'
        if walled:
            assert not results[-2]['bad'] and 'public-marker' in results[-2]['text'],results[-2]
            assert not results[-1]['bad'] and 'isolated' in results[-1]['text'],results[-1]
            assert any(r.get('tool')=='bash' and r['event']=='after' and r.get('code') for r in records), records
        else:
            assert 'ZARYA_REQUIRE_SANDBOX' in results[denied-1]['text'],results[denied-1]
        print('PASS protected marker, PSEC' if walled else 'PASS protected marker, native file tools with wall disabled')


if __name__=='__main__':
    exercise(False)
    if os.name=='nt':
        exercise(True)
