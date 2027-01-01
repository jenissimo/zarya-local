"""Build and check a relocatable Zarya source release. Python 3.11+, standard library."""
import argparse
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import hardware
import model_cache
import start

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / 'core'
PROGRAM = 'zarya.exe' if os.name == 'nt' else 'zarya'
RESOURCES = ('lua', 'prompts', 'agents', 'skills', 'lang')


def run(args, **kw):
    return subprocess.run(args, check=True, stdin=subprocess.DEVNULL, **kw)


def minimal_env():
    # No connections to an inherited model, user extensions or model caches.
    return {k:v for k,v in os.environ.items()
            if not k.upper().startswith('ZARYA_') or k.upper() == 'ZARYA_BASH'}


def static_env(compiler):
    compiler = compiler.resolve()
    if not compiler.is_file():
        raise ValueError(f'Blood compiler not found at {compiler}')
    return {**minimal_env(), 'ZARYA_BLOOD_COMPILER': str(compiler)}


def build(args):
    prefix = args.prefix.resolve()
    if prefix.exists() or any((CORE/part).resolve() in prefix.parents for part in RESOURCES):
        raise ValueError('Choose a new installation directory outside the resource folders')
    target = (args.target or ROOT/'target').resolve()
    if prefix == target or target.is_relative_to(prefix) or prefix == target/'release':
        raise ValueError('Keep the install directory separate from the Cargo target')
    cargo = ['cargo', 'build', '--locked', '--release', '--target-dir', target]
    if args.offline:
        cargo.append('--offline')
    library = None
    if compiler := getattr(args, 'blood_static', None):
        run([*cargo, '--features', 'blood-static'], cwd=CORE, env=static_env(compiler))
    elif getattr(args, 'blood', False):
        # Use this build's exact OUT_DIR. Another feature set may have left
        # an older DLL under the same Cargo target.
        messages = run([*cargo, '--features', 'blood', '--message-format=json-render-diagnostics'],
                       cwd=CORE, stdout=subprocess.PIPE).stdout
        outputs = [Path(msg['out_dir']) for msg in map(json.loads, messages.splitlines())
                   if msg['reason'] == 'build-script-executed' and 'dylib=zarya_blood' in msg['linked_libs']]
        if len(outputs) != 1 or not (outputs[0]/'zarya_blood.dll').is_file():
            raise ValueError('Cargo did not produce a unique Blood DLL')
        library = outputs[0]/'zarya_blood.dll'
    else:
        run(cargo, cwd=CORE)
    prefix.mkdir(parents=True)
    shutil.copy2(target/'release'/PROGRAM, prefix/PROGRAM)
    if library:
        shutil.copy2(library, prefix/library.name)
    shutil.copy2(ROOT/'tools/start.py',prefix/'start.py')
    for part in RESOURCES:
        shutil.copytree(CORE/part, prefix/part)
    for name in ('LICENSE', 'THIRD_PARTY.md', 'SECURITY.md'):
        shutil.copy2(ROOT/name, prefix/name)
    shutil.copytree(ROOT/'LICENSES', prefix/'LICENSES')
    for name in ('pele','quickjs','pulldown-cmark'):
        license_file = Path('reader')/'vendor'/name/'LICENSE'
        (prefix/license_file).parent.mkdir(parents=True)
        shutil.copy2(ROOT/license_file, prefix/license_file)
    print('Installed',prefix/PROGRAM,flush=True)


def doctor(prefix):
    exe = prefix/PROGRAM
    missing = [part for part in RESOURCES if not (prefix/part).is_dir()]
    if missing or not exe.is_file():
        raise ValueError(f'Incomplete installation at {prefix}. Missing resources {missing}')
    run([exe,'--version'], env=minimal_env())
    print(hardware.format_report(hardware.detect(prefix)))
    print('Client and resource folders present')
    print('Bash override' if os.getenv('ZARYA_BASH') else 'Default Bash discovery')
    print('External HTTP endpoint configured' if os.getenv('ZARYA_URL')
          else 'Managed installation selected' if os.getenv('ZARYA_INSTALL')
          else 'Saved loopback profile for start.py' if (prefix/start.NAME).is_file()
          else 'Use setup --connect PORT or set ZARYA_URL for a live model')
    print('No connection to a model was attempted. Run demo for a sandbox status check.')


def setup(args):
    """Prepare a new client, optionally attaching to a specific trusted loopback port."""
    if args.connect is None and (args.model is not None or args.context is not None):
        raise ValueError('--model and --context require --connect PORT')
    if args.offline and args.download_models:
        raise ValueError('Cannot download models in offline mode')
    prefix=args.prefix.resolve()
    if prefix.exists():
        if not (prefix/'start.py').is_file() or (prefix/'start.py').read_bytes()!=(ROOT/'tools/start.py').read_bytes():
            raise ValueError('Choose a new prefix or an existing installation built by this tool')
    else:
        build(args)
    doctor(prefix)
    demo(prefix)
    if args.download_models or args.cache is not None:
        cache=args.cache or model_cache.DEFAULT_CACHE
        report=hardware.detect(cache)
        if args.download_models and report['profile']['id']!='nvidia-24gb':
            raise ValueError('Reference model download is disabled in setup for this hardware. '
                             'Use an existing server. See docs/HARDWARE.md')
        model_cache.ensure(cache,download=args.download_models)
        print('Verified the reference model cache. A compatible model server is still required.')
    if args.connect is not None:
        profile=start.discover(args.connect,args.model,args.context)
        start.save(prefix,profile)
        print('Loopback model', profile['model'], 'context',profile['context'])
        print('From your project run python', '"'+(prefix/'start.py').as_posix()+'"',
              '--protect -p "Your task"')
    elif sys.platform == 'darwin':
        import shlex
        print('Client ready. For the local Apple Silicon engine, check the profile from the repository root.')
        print(shlex.join([sys.executable, 'zarya.py', 'app', '--check', '--prefix', str(prefix)]))
        print('See docs/UNIFIED.md for the CPU and experimental Metal profiles.')
    elif not (prefix/start.NAME).exists():
        print('Client ready. For a running local server repeat setup with --connect PORT.')


def demo(prefix):
    """Exercise installed files through the actual headless protocol, outside the checkout."""
    if sys.flags.optimize:
        raise RuntimeError('Run without Python optimization so checks stay active')
    sys.path.insert(0, str(CORE/'test'))
    from console import serve
    steps = [('tool','write',{'path':'greeting.txt','content':'Hello from Zarya!\n'}),
             ('tool','read',{'path':'greeting.txt'})]
    address, requests = serve(lambda n,body: [steps[n-1] if n<=len(steps) else ('content','Finished.')])
    with tempfile.TemporaryDirectory(prefix='zarya first run ') as tmp:
        root=Path(tmp).resolve()
        work,home=root/'test project',root/'home'
        work.mkdir()
        home.mkdir()
        env={**minimal_env(),'ZARYA_HOME':str(home),'TEMP':tmp,'TMP':tmp,'TMPDIR':tmp}
        exe=prefix/PROGRAM
        def client(*args):
            return run([exe,*args],cwd=work,env=env,capture_output=True,timeout=40).stdout
        unconfigured=subprocess.run([exe,'-p','offline'],env=env,cwd=work,capture_output=True,
                                    timeout=10,stdin=subprocess.DEVNULL)
        assert unconfigured.returncode and b'ZARYA_URL' in unconfigured.stderr
        bad=subprocess.run([exe,'-p','offline'],env={**env,'ZARYA_URL':'https://invalid.invalid/v1'},
                           cwd=work,capture_output=True,timeout=10,stdin=subprocess.DEVNULL)
        assert bad.returncode and b'ZARYA_URL' in bad.stderr
        env['ZARYA_URL']=address
        stream=client('--protect','--json','-p','Write and read the greeting.')
        answers=[json.loads(line) for line in stream.splitlines()]
        results=[row for row in answers if row['type']=='result']
        assert len(requests)>=3 and len(results)==2 and all(not row['bad'] for row in results)
        assert 'Hello from Zarya!' in results[-1]['text'] and (work/'greeting.txt').is_file()
        points=json.loads(client('--iterations'))
        final=next(row for row in points if row['kind']=='final')
        client('--extract',final['id'],'recovered','--only','greeting.txt')
        assert (work/'recovered/greeting.txt').read_bytes()==(work/'greeting.txt').read_bytes()
        log,=(home/'iterations').glob('*/events.jsonl')
        records=[json.loads(line) for line in log.read_bytes().splitlines()]
        psec=next(e['psec'] for e in records if e['event']=='session')
        assert next(e for e in reversed(records) if e['event']=='final')['verified'] is False
        print('PASS   scripted loopback, file write, read and recovery',flush=True)
        print('Windows process isolation active' if psec else
              'No Windows process isolation. Use a disposable isolated environment for untrusted tasks.')


def check(args):
    if sys.flags.optimize:
        raise RuntimeError('Run checks without -O')
    cargo=['cargo','test','--locked','--target-dir',(args.target or ROOT/'target').resolve()]
    compiler = getattr(args, 'blood_static', None)
    if compiler:
        cargo.extend(['--features', 'blood-static'])
    elif (args.prefix/'zarya_blood.dll').is_file():
        cargo.extend(['--features', 'blood'])
    if args.offline:
        cargo.append('--offline')
    env=minimal_env()
    # Exercise the launcher against the copy under test, including relocated installations.
    run([sys.executable,'-B','-m','unittest','discover','-s','tools'],cwd=ROOT,
        env={**env, 'ZARYA_TEST_PREFIX': str(args.prefix.resolve())})
    run([*cargo,'--','--test-threads=2'],cwd=CORE,env=static_env(compiler) if compiler else env)
    prefix=args.prefix.resolve()
    demo(prefix)
    env.update(ZARYA_EXE=str(prefix/PROGRAM),ZARYA_LUA=str(prefix/'lua'))
    for suite in ('client_session','protection','protection_jobs','protection_judge','verification','reliability'):
        run([sys.executable,'-B','-X','utf8',CORE/'test'/(suite+'.py')],cwd=ROOT,env=env,timeout=180)
    if os.name=='nt':
        for suite in ('private_switch','tool_progress','spec_flow','thoughts','network','orbit','chart','themes','juice'):
            run([sys.executable,'-B','-X','utf8',CORE/'test'/(suite+'.py')],cwd=ROOT,env=env,timeout=90)
    if args.wall:
        if os.name!='nt':
            raise ValueError('--wall requires Windows and compatible Git Bash')
        run([sys.executable,'-B',CORE/'test/protection_wall.py'],cwd=ROOT,env=env,timeout=120)
    if args.lua:
        for suite in ('keeper','guard','themes','download'):
            run([args.lua,CORE/'test'/(suite+'.lua')],cwd=ROOT,env=env,timeout=60)
        for suite in ('chart','juice','orbit'):
            run([args.lua,CORE/'test'/(suite+'.lua')],cwd=CORE,env=env,timeout=60)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    sub=ap.add_subparsers(dest='action',required=True)
    for name in ('build','check','demo','doctor','setup'):
        p=sub.add_parser(name,allow_abbrev=False)
        p.add_argument('--prefix',type=Path,default=ROOT/'out'/'zarya')
        if name in ('build','check','setup'):
            p.add_argument('--offline',action='store_true')
            p.add_argument('--target',type=Path)
        if name in ('build', 'check') and os.name == 'nt':
            backend = p.add_mutually_exclusive_group()
            if name == 'build':
                backend.add_argument('--blood', action='store_true', help='Build the experimental Blood DLL')
            backend.add_argument('--blood-static', type=Path, metavar='COMPILER',
                                 help='Link Blood statically using this patched Windows x64 compiler')
        if name=='setup':
            p.add_argument('--connect',type=int,metavar='PORT',help='trusted loopback server port')
            p.add_argument('--model')
            p.add_argument('--context',type=int)
            p.add_argument('--cache',type=Path,help='audit an existing external cache')
            p.add_argument('--download-models',action='store_true',help='fetch missing reference model files')
        if name=='check':
            p.add_argument('--wall',action='store_true')
            p.add_argument('--lua',help='Lua interpreter for additional rule tests')
    args=ap.parse_args()
    if args.action=='setup':
        setup(args)
    elif args.action=='build':
        build(args)
    elif args.action=='check':
        check(args)
    elif args.action=='doctor':
        doctor(args.prefix.resolve())
    else:
        demo(args.prefix.resolve())


if __name__=='__main__':
    sys.dont_write_bytecode=True
    try:
        main()
    except (OSError,ValueError,subprocess.SubprocessError,http.client.HTTPException) as err:
        if getattr(err,'stderr',None):
            print(err.stderr.decode(errors='replace')[-1600:],file=sys.stderr)
        sys.exit(str(err))
