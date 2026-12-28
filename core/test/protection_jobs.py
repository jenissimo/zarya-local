"""Exercise protected helpers and unwaited checks with the local debug client.

Run with python -B test/protection_jobs.py. ZARYA_EXE can override the build.
Only a disposable project and a scripted loopback endpoint are used.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from console import CORE, serve


EXE = Path(os.environ.get('ZARYA_EXE', CORE.parent / 'target/debug' /
                          ('zarya.exe' if os.name == 'nt' else 'zarya'))).resolve()
INPUT = b'fixture-token-1842\n'


def exercise(answer, verify, quiet):
    with tempfile.TemporaryDirectory(prefix='zarya-protected-job-') as tmp:
        root = Path(tmp).resolve()
        work, home = root / 'work', root / 'home'
        work.mkdir()
        home.mkdir()
        (work / 'asset.mi').write_bytes(INPUT)
        (work / 'check.sh').write_bytes(
            b"set -eu\ntest -s asset.mi\nsleep 0.5\ntest -f asset.mi\necho '2 tests passed'\n")
        address, requests = serve(answer)
        env = {**os.environ, 'ZARYA_HOME': str(home), 'ZARYA_LUA': str(CORE / 'lua'),
               'ZARYA_URL': address, 'ZARYA_RISK_JUDGE': '0', 'ZARYA_LANG': 'en',
               'ZARYA_QUIET': str(quiet), 'ZARYA_PROTECT': '0',
               'TEMP': tmp, 'TMP': tmp, 'TMPDIR': tmp}
        p = subprocess.run([str(EXE), '--protect', '--json', '-p', 'Check the disposable fixture.'],
                           cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
        assert p.returncode == 0, (p.returncode, p.stderr[-700:], p.stdout[-500:])
        events = [json.loads(line) for line in p.stdout.splitlines()]
        assert events[-1]['type'] == 'end' and not events[-1].get('trouble'), events[-1]
        logs = list((home / 'iterations').glob('*/events.jsonl'))
        assert len(logs) == 1, logs
        raw = logs[0].read_bytes()
        assert INPUT.strip() not in raw
        records = [json.loads(line) for line in raw.splitlines()]
        verify(work, events, records, requests)


def background(n, body):
    if n == 1:
        return [('tool', 'bash', {'command': 'bash check.sh'})]
    # Simulate time spent on the next answer. Finishing must account for the
    # completed group even though no further tool (in particular job) is called.
    return [1.8 if n == 2 else 0, ('content', 'Finished checking the fixture.')]


def verify_background(work, events, records, requests):
    assert [e['name'] for e in events if e['type'] == 'call'] == ['bash']
    result, = [e for e in events if e['type'] == 'result']
    assert not result['bad'] and 'Still running after' in result['text'], result
    after = [r for r in records if r['event'] == 'after']
    assert len(after) == 1, records
    row = after[0]
    assert row['tool'] == 'bash' and f"This is job {row['job']}:" in result['text'], row
    assert row['status'] == 'checked' and row['suite'] and row['code'] == 0 and row['evidence'], row
    assert not (row['overlap'] or row['stopped'] or row['timed_out']), row
    finals = [r for r in records if r['event'] == 'final']
    assert finals and all(r['checked'] == row['after'] and not r['pending'] for r in finals), finals
    assert (work / 'asset.mi').read_bytes() == INPUT
    print('PASS background check without job wait, one verified completion', row['job'])


def is_worker(body):
    return 'You are a worker' in body['messages'][0]['content']


def delegate(n, body):
    if n == 1:
        return [('tool', 'subagent', {'agent': 'worker', 'task': 'Rename only asset.mi to retained.backup.'})]
    if is_worker(body):
        if not any(m['role'] == 'tool' for m in body['messages']):
            return [('tool', 'bash', {'command': 'mv asset.mi retained.backup'})]
        # Keep the fixture name out of the answer, so any feedback about the
        # missing path must come from the shared protection state.
        return [('content', 'Finished the requested rename.')]
    return [('content', 'The fixture rename was intentional.')]


def verify_delegate(work, events, records, requests):
    calls = [(e['name'], e.get('inner', False)) for e in events if e['type'] == 'call']
    assert calls == [('subagent', False), ('bash', True)], calls
    results = [e for e in events if e['type'] == 'result']
    assert len(results) == 2 and not any(e['bad'] for e in results), results
    assert not (work / 'asset.mi').exists() and (work / 'retained.backup').read_bytes() == INPUT
    before, = [r for r in records if r['event'] == 'before' and r['tool'] == 'bash']
    after, = [r for r in records if r['event'] == 'after' and r['tool'] == 'bash']
    incident, = [r for r in records if r['event'] == 'incident']
    assert after['before'] == incident['before'] == before['id'], records
    assert after['after'] == incident['after'] and after['removed'] == 1, records
    assert after['code'] == 0 and after['job'] and not after['overlap'], after
    finals = [r for r in records if r['event'] == 'final']
    assert finals and all('asset.mi' in r['missing'] and not r['pending'] for r in finals), finals
    assert any('asset.mi' in m.get('content', '') and 'missing' in m['content'].lower()
               for r in requests if not is_worker(r) for m in r['messages'] if m['role'] == 'user'), (
                   'the parent did not receive the missing input notice', finals)
    print('PASS subagent rename, shared incident, parent notified', after['job'])


if __name__ == '__main__':
    exercise(background, verify_background, quiet=0.08)
    exercise(delegate, verify_delegate, quiet=15)
