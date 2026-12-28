"""Exercise the actual headless client and recovery CLI with a scripted loopback model."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from console import EXE, serve, CORE


def shell_boundary(protected, strict):
    with tempfile.TemporaryDirectory(prefix="zarya-shell-") as tmp:
        root = Path(tmp).resolve()
        work = root / "work"
        work.mkdir()
        (work / "readme.txt").write_text("public marker")
        config = root / "test-gh"
        config.mkdir()
        marker = config / "hosts.yml"
        marker.write_text("invented profile marker")
        # Never run Git against a working copy, even if classification regresses.
        steps = [
            ("bash", {"command": "if false; then git reset --hard && git clean -fdx; fi"}),
            ("bash", {"command": "if false; then git checkout -- .; fi"}),
            ("bash", {"command": "if false; then git restore .; fi"}),
            ("read", {"path": marker.as_posix()}),
            ("read", {"path": "readme.txt"}),
            ("bash", {"command": 'test -n "$PATH" && test -z "$SAMPLE_TOKEN$GIT_ASKPASS$ORDINARY_EXAMPLE$ZARYA_HOME" && echo isolated'}),
        ]
        def answer(n, _body):
            return [("tool", *steps[n-1])] if n <= len(steps) else [("content", "Finished.")]
        address, _ = serve(answer)
        env = {**os.environ, "ZARYA_URL": address, "ZARYA_HOME": str(root / "home"),
               "ZARYA_LUA": str(CORE / "lua"), "ZARYA_WALL": "0", "ZARYA_PROTECT": "0",
               "ZARYA_REQUIRE_SANDBOX": str(int(strict)), "GH_CONFIG_DIR": str(config),
               "SAMPLE_TOKEN": "fixture", "ORDINARY_EXAMPLE": "fixture", "GIT_ASKPASS": "fixture"}
        args = ["--protect"] if protected else []
        p = subprocess.run([str(EXE), *args, "--json", "-p", "Check the fixtures."],
                           cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
        assert p.returncode == 0, p.stderr[-500:]
        results = [e for line in p.stdout.splitlines() if (e := json.loads(line))["type"] == "result"]
        assert len(results) == len(steps), results
        assert all(e["bad"] and "discard project work" in e["text"] for e in results[:3]), results[:3]
        assert results[3]["bad"] and b"invented profile marker" not in p.stdout
        assert not results[4]["bad"] and "public marker" in results[4]["text"]
        assert results[5]["bad"] == strict and ("ZARYA_REQUIRE_SANDBOX" if strict else "isolated") in results[5]["text"], results[5]
        print("PASS shell guard, restricted environment, relocated credentials", "protected", protected, "strict", strict)


def run():
    with tempfile.TemporaryDirectory(prefix='zarya-protection-') as tmp:
        base = Path(tmp).resolve()
        work = base/'work'
        home = base/'home'
        work.mkdir()
        home.mkdir()
        (work/'asset.mi').write_text('user input\n')
        (work/'check.sh').write_text("test -f asset.mi && test -f main.mi && echo '2 tests passed'\n")
        # Rename only a fixture in this disposable project. The original and
        # the manual edit below must both remain recoverable.
        steps = [
            [('tool','write',{'path':'main.mi','content':'compiled\n'})],
            [('tool','bash',{'command':'bash check.sh'})],
            [('tool','bash',{'command':'if false; then rm -f *.mi *.txt; fi'})],
            [('tool','bash',{'command':'if false; then rm -f scratch.tmp; fi'})],
            [('tool','bash',{'command':'mv asset.mi retained.backup'})],
            [('content','Finished the isolated test.')],
        ]
        address,requests = serve(lambda n,body: steps[min(n,len(steps))-1])
        env = {**os.environ, 'ZARYA_URL':address, 'ZARYA_LUA':str(CORE/'lua'),
               'ZARYA_HOME':str(home), 'ZARYA_RISK_JUDGE':'0', 'ZARYA_PROTECT':'0',
               'TEMP':tmp,'TMP':tmp,'TMPDIR':tmp}
        def client(*args,fail=False):
            p = subprocess.run([str(EXE),*args], cwd=work, env=env, stdin=subprocess.DEVNULL,
                               capture_output=True,timeout=45)
            assert bool(p.returncode)==fail,(args,p.returncode,p.stderr[-800:],p.stdout[-700:])
            return p.stdout
        events=[json.loads(line) for line in client('--protect','--json','-p','Check fixtures').splitlines()]
        results=[e for e in events if e['type']=='result']
        assert len(results)==5,[(e['type'],e.get('text','')[:100]) for e in events if e['type']!='answer']
        assert not results[0]['bad'] and not results[1]['bad'],results[:2]
        assert results[2]['bad'] and 'Not run:' in results[2]['text']
        assert not results[3]['bad'] and not results[4]['bad'],results[3:]
        # On Windows the process group may settle after the tool returned.
        notices = [e['text'] for e in events if e['type']=='note']
        assert any('asset.mi' in text and 'Before ' in text for text in notices),notices
        assert not (work/'asset.mi').exists()
        assert any('asset.mi' in m.get('content','') for m in requests[-1]['messages']
                   if m['role'] in ('tool','user')), 'agent did not learn of the incident'
        assert (work/'retained.backup').read_text()=='user input\n'
        points=json.loads(client('--iterations'))
        assert {'initial','checked','incident','final'} <= {p['kind'] for p in points},points
        logs=list((home/'iterations').glob('*/events.jsonl'))
        assert len(logs)==1
        records=[json.loads(line) for line in logs[0].read_bytes().splitlines()]
        assert any(r.get('status')=='checked' and r['code']==0 and r['evidence'] for r in records)
        assert not any('compiled' in str(r) or 'user input' in str(r) for r in records)
        incident=next(r for r in records if r['event']=='incident')
        def compare():
            return json.loads(client('--compare',incident['before'],incident['after']))
        assert 'asset.mi' in compare()['ready']
        (work/'asset.mi').write_text('human change')
        assert 'asset.mi' in compare()['conflicts']
        extracted=json.loads(client('--extract',incident['before'],'recovered','--only','asset.mi'))
        assert extracted['extracted']==1
        assert (work/'recovered/asset.mi').read_text()=='user input\n'
        assert (work/'asset.mi').read_text()=='human change'
        client('--extract',incident['before'],'recovered',fail=True)
        client('--extract',incident['before'],'another','--only','../asset.mi',fail=True)
        client('--private','--iterations',fail=True)
        saved=logs[0].read_bytes()
        private,_=serve(lambda n,body:[('content','Private test')])
        env['ZARYA_URL']=private
        client('--private','--protect','-p','private check')
        assert logs[0].read_bytes()==saved and not list(base.glob('zarya-private-*/iterations'))
        print('PASS protected run, suite, refusal, incident, three-way comparison, extraction and private cleanup',
              len(points),'points',len(requests),'model requests')


if __name__=='__main__':
    for protected in (False, True):
        for strict in (False, True):
            shell_boundary(protected, strict)
    run()
