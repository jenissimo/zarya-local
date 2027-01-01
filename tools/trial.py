"""Check a small temporary project with the installed client.

Use --self-test for scripted responses or --live for the saved local server.
Windows Blood may write only totals.json. POSIX Blood and legacy clients use fixed-path
Lua tools. Neither mode offers a shell or runs model-generated code.
"""
import argparse
from contextlib import ExitStack
import http.client
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import native_setup
import start

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = 'zarya.exe' if os.name == 'nt' else 'zarya'
ORDERS = [
    ['blue', 3, 125, 'paid'], ['fern', 1, 230, 'paid'],
    ['fern', 2, 150, 'cancelled'], ['red', 9, 250, 'cancelled'],
    ['blue', 2, 40, 'paid'], ['fern', 4, 30, 'paid']
]
EXPECTED = {'blue': 455, 'fern': 350}
PROMPT = ('Read orders.json. Each row contains item, quantity, unit price in cents, '
          'and status. Sum quantity times unit price per item for paid rows only. '
          'Omit items with no paid rows. Save totals.json as one JSON object mapping '
          'each item to integer cents. Then give a short final answer and stop.')

# Supply the whole extension set, including the prompt. Never interpolate a
# model-selected path into a native tool or import a user extension.
LUA = """
zarya.prompt(function()
  return "Use read_orders to inspect the input and save_totals to submit the result."
end)
zarya.tool {
  name = "read_orders", description = "Read orders.json in the temporary project.",
  run = function() return zarya.read {path = "orders.json"} end,
}
zarya.tool {
  name = "save_totals", description = "Write the JSON string to totals.json.",
  args = {{"content", "string", "A JSON object encoded as text, without Markdown."}},
  run = function(a)
    if type(a.content) ~= "string" or #a.content > 4096 then
      return {bad = true, text = "Supply up to 4096 bytes of JSON."}
    end
    return zarya.write {path = "totals.json", content = a.content}
  end,
}
"""


def accepted(path):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError('Duplicate field')
        return dict(pairs)

    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
            return False
        value = json.loads(path.read_text(encoding='utf8'), object_pairs_hook=unique)
        return value == EXPECTED and all(type(v) is int for v in value.values())
    except (OSError, ValueError, RecursionError):
        return False


def profile(prefix, live, native=False, cleanup=None):
    if live:
        config = json.loads((prefix / start.NAME).read_bytes())
        if (not isinstance(config, dict) or set(config) != {'port','model','context'}
                or not isinstance(config['model'], str) or not start.valid_int(config['context'], 2**31-1)):
            raise ValueError('Missing profile')
        return start.discover(**config)

    sys.path.insert(0, str(ROOT/'core/test'))
    try:
        from console import serve
    finally:
        sys.path.pop(0)
    steps = ([('tool','read',{'path':'orders.json'}),
              ('tool','write',{'path':'totals.json','content':json.dumps(EXPECTED)}),
              ('content','Saved.')] if native else
             [('tool','read_orders',{}), ('tool','save_totals',{'content':json.dumps(EXPECTED)}),
              ('content','Saved.')])
    address, calls = serve(lambda n,_: [steps[min(n, len(steps))-1]], cleanup=cleanup)
    return dict(port=int(address.split(':')[1].split('/')[0]), model='scripted',
                context=8192, calls=calls)


def amount(value):
    return type(value) is int and 0 <= value <= 2**63-1


def duration(value):
    return type(value) in (int,float) and 0 <= value <= 1e9 and math.isfinite(value)


def summarize(raw, code, elapsed, correct, native=False):
    # Construct the entire public report from a closed set of fields. Never
    # copy request IDs, model names, messages, filenames or exception strings.
    rows = []
    malformed = False
    for line in raw.splitlines():
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError('Malformed event')
            rows.append(event)
        except (ValueError, RecursionError):
            malformed = True
    requests = [e for e in rows if e.get('type') == 'inference']
    first = requests[0].get('first_delta_s') if requests else None
    usage = [e.get('completion_tokens') for e in requests]
    tokens = sum(usage) if usage and all(map(amount, usage)) else None
    timings = [e.get('timings') for e in requests]
    rate = None
    if timings and all(isinstance(t, dict) and amount(t.get('predicted_n')) and
                       duration(t.get('predicted_ms')) and t['predicted_ms'] > 0 for t in timings):
        rate = round(1000*sum(t['predicted_n'] for t in timings)/sum(t['predicted_ms'] for t in timings), 2)
    answers = [r for r in rows if r.get('type') == 'answer' and not r.get('inner')]
    normal = bool(code == 0 and not malformed and answers and answers[-1].get('finish') == 'stop'
                  and rows[-1].get('type') == 'end' and rows[-1].get('trouble') is None)
    calls = [r for r in rows if r.get('type') == 'call']
    def key(row):
        name = row.get('name')
        if not native:
            return (name, None)
        args = row.get('args')
        return (name, args.get('path') if isinstance(args, dict) else None)
    read = ('read', 'orders.json') if native else ('read_orders', None)
    write = ('write', 'totals.json') if native else ('save_totals', None)
    good = []
    pending = None
    for row in rows:
        if row.get('type') == 'call':
            pending = key(row)
        elif row.get('type') == 'result':
            if row.get('bad') is False and pending:
                good.append(pending)
            pending = None
    sequence = (read in good and write in good and good.index(read) < good.index(write)
                and all(key(call) in (read, write) for call in calls))
    return dict(passed=normal and correct and sequence and bool(requests), correct=correct,
                normal_stop=normal, timeout=code is None, tool_sequence=sequence, calls=len(calls),
                tool_errors=sum(bool(e.get('bad')) for e in rows if e.get('type')=='result'),
                requests=len(requests), elapsed_s=round(elapsed,3), completion_tokens=tokens,
                first_delta_s=round(first,3) if duration(first) else None, decode_tps=rate)


def run(prefix, live, effort, seconds, *, reference=False):
    prefix = prefix.resolve()
    program = start.client_path(prefix, reference=reference)
    posix = program.name == 'zarya-posix'
    if program.is_symlink() or not program.is_file():
        raise ValueError('Missing installation')
    marker = prefix/'native-blood.txt'
    native = marker.exists() or marker.is_symlink()
    if native and (posix or marker.is_symlink() or not marker.is_file() or marker.read_bytes() != native_setup.MARKER):
        raise ValueError('Invalid native client marker')
    with ExitStack() as cleanup:
        server = profile(prefix, live, native=native, cleanup=cleanup)
        with tempfile.TemporaryDirectory(prefix='zarya-trial-') as tmp:
            base = Path(tmp).resolve()
            work, home = base/'work', base/'state'
            work.mkdir()
            home.mkdir()
            env = {k:v for k,v in os.environ.items() if not k.upper().startswith('ZARYA_')}
            env.update(ZARYA_HOME=str(home), ZARYA_CONTEXT=str(server['context']),
                       ZARYA_URL=f"http://127.0.0.1:{server['port']}/v1", ZARYA_MODEL=server['model'],
                       TEMP=tmp, TMP=tmp, TMPDIR=tmp)
            args = [program, '--allow-write', 'totals.json'] if posix else [program, '--protect']
            if posix:
                env.update(HOME=str(home), USERPROFILE=str(home))
            if native:
                env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home))
                args.extend(['--allow-write', 'totals.json'])
            else:
                lua = base/'lua'
                if os.pathsep in str(lua):
                    raise ValueError('Invalid extension path')
                lua.mkdir()
                (lua/'trial.lua').write_text(LUA, encoding='utf8')
                env['ZARYA_LUA'] = str(lua)
            source = json.dumps(ORDERS).encode()
            (work/'orders.json').write_bytes(source)
            args.extend(['--json', '--effort', effort, '-p', PROMPT])
            began = time.monotonic()
            try:
                p = subprocess.run(args, cwd=work, env=env, timeout=seconds, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                raw, code = p.stdout, p.returncode
            except subprocess.TimeoutExpired as err:
                raw, code = err.output or b'', None
            elapsed = time.monotonic()-began
            correct = accepted(work/'totals.json') and (work/'orders.json').read_bytes() == source
            result = summarize(raw, code, elapsed, correct, native=native)
            if not live:
                scripted = server['calls']
                expected = {'read','ls','find','grep','edit','write'} if native else {'read_orders','save_totals'}
                if len(scripted)!=3 or any({t['function']['name'] for t in r.get('tools',[])} != expected
                                          for r in scripted):
                    raise ValueError('Invalid scripted exchange')
            return dict(task='orders-v1', mode='live' if live else 'scripted',
                        platform=sys.platform if sys.platform in ('win32','darwin','linux') else 'other',
                        context=server['context'], effort=effort, limit_s=seconds, **result)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    choice = p.add_mutually_exclusive_group(required=True)
    choice.add_argument('--self-test',action='store_true',help='Use the scripted loopback fixture')
    choice.add_argument('--live',action='store_true',help='Run with the saved local server in a temporary project')
    p.add_argument('--prefix',type=Path,default=ROOT/'out/zarya')
    p.add_argument('--seconds',type=int,default=180)
    p.add_argument('--effort',choices=('low','medium','high','xhigh'),default='xhigh')
    p.add_argument('--out',type=Path,help='Also save the summary to a new JSON file')
    args = p.parse_args(argv)
    if not 1 <= args.seconds <= 3600:
        p.error('Choose a time limit from 1 through 3600 seconds')
    if args.out and (args.out.exists() or args.out.is_symlink() or not args.out.parent.is_dir()):
        p.error('Choose a new report file in an existing directory')
    result = run(args.prefix, args.live, args.effort, args.seconds)
    body = json.dumps(result, allow_nan=False, indent=2)
    if args.out:
        with args.out.open('x',encoding='utf8',newline='\n') as f:
            f.write(body+'\n')
    print(body)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,subprocess.SubprocessError,http.client.HTTPException):
        sys.exit('Trial unavailable. Check the installation, local model profile and output file.')
