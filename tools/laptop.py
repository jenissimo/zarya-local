"""Plan, test or serve an experimental Glimmer laptop profile. Defaults to a read-only plan."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time

import hardware
import llama_runtime
import model_cache
import native_setup
import posix_setup
import start
import trial

ROOT = Path(__file__).resolve().parents[1]
CACHE = Path.home()/'.cache'/'zarya'/'laptop'
TARGET = 'ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF'
REV = '910b6e20c9764098ef08b708df2e2be98a3c8394'
DRAFT = 'ARRANCORE/DFlash2-Muse-Glimmer-1.5-30B-LowVRAM'
DREV = '203c933c7ae1b715a1f860ae493473481ebaf31e'


def gguf(name, size, sha, repo=TARGET, rev=REV):
    return model_cache.ModelFile(Path(name),f'https://huggingface.co/{repo}/resolve/{rev}/{name}',size,sha)


IQ3 = gguf('Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS.gguf',12627774976,
           '744d7b43e7b256047920671588dc3e6ad6fb23b99f5cc68e512cfc856c620762')
IQ2 = gguf('Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_XS.gguf',10989277440,
           '06ad2611f6118d314d478f52d9b99bc74e58e6185b6f7fe923e3d97ce81f9484')
L3 = gguf('DFlash2-Muse-Glimmer-1.5-30B-LowVRAM-L3.gguf',903473312,
          'e0642d7fee440b86a2426f4143ca257664e699ccbba25eae573be4aed22b649f',DRAFT,DREV)


@dataclass(frozen=True)
class Recipe:
    backend: str
    context: int
    draft: bool
    index: int | None = None

    @property
    def files(self):
        if self.backend=='metal':
            return (IQ2,)
        return (IQ3,L3) if self.draft else (IQ3,)

    @property
    def alias(self):
        return 'zarya-iq2-xs' if self.backend=='metal' else 'zarya-iq3-xxs'+('-l3' if self.draft else '')


def select(report, no_draft=False, context=None):
    profile=report['profile']
    if (report['os'],report['arch'])==('Windows','x86_64') and profile['id'] in ('nvidia-16gb','nvidia-24gb'):
        return Recipe('cuda',context or 8192,not no_draft,profile['gpu_index'])
    if report['os']=='Darwin' and profile['id']=='apple-silicon-16gb':
        if report['arch']!='arm64':
            raise ValueError('Use native arm64 Python and Rust on Apple Silicon. Check for Rosetta.')
        return Recipe('metal',context or 4096,False)
    raise ValueError('No supported laptop profile. Use the unified launcher with a supported profile.')


def check_memory(recipe, report):
    if recipe.backend=='cuda':
        gpu = next((g for g in report['gpus'] if g['index']==recipe.index),None)
        if not gpu or gpu['free_mib'] is None:
            raise ValueError('Cannot confirm free VRAM with nvidia-smi.')
        # Experimental floor, based on observed CUDA allocations. Fit is not guaranteed.
        floor = (13440 if recipe.draft else 12544)+(256 if recipe.context>8192 else 0)
        if gpu['free_mib']<floor:
            raise ValueError(f'GPU {recipe.index} has {gpu["free_mib"]} MiB free. '
                             f'This trial needs at least {floor} MiB. Close GPU workloads or try --no-draft.')
    elif not report['ram']['unified'] or (report['ram']['total_mib'] or 0)<16384:
        raise ValueError('Expected at least 16 GiB of shared memory on Apple Silicon.')


def plan(recipe, runtime, cache):
    print('Experimental',recipe.backend,'with',recipe.context,'tokens, one slot, text only.')
    for item in recipe.files:
        print(f'{item.path}   {item.size:,} bytes')
    size = sum(f.size for f in recipe.files)
    if not runtime:
        size+=llama_runtime.DOWNLOAD_BYTES[recipe.backend]
    extra = ', plus any Rust dependencies' if recipe.backend == 'metal' else ''
    print(f'Full download {size/1024**3:.2f} GiB{extra}. Cache: {cache}')
    if recipe.backend=='metal':
        print('macOS and apps share this memory. Close large apps and monitor memory pressure and swap.')
    print('See docs/LAPTOPS.md for upstream terms, memory estimates and the test protocol.')


def environment(recipe):
    env={k:v for k,v in os.environ.items() if not k.upper().startswith(('LLAMA_','GGML_','ZARYA_'))}
    if recipe.backend=='cuda':
        env['CUDA_DEVICE_ORDER']='PCI_BUS_ID'
        env['CUDA_VISIBLE_DEVICES']=str(recipe.index)
    return env


def check_device(exe,recipe):
    probe=subprocess.run([exe,'--list-devices'],env=environment(recipe),cwd=exe.parent,
                         capture_output=True,stdin=subprocess.DEVNULL,timeout=40)
    marker=rb'CUDA0\s*:' if recipe.backend=='cuda' else rb'(?:MTL|Metal)\d*\s*:'
    if probe.returncode or not re.search(marker,probe.stdout+b'\n'+probe.stderr,re.I):
        raise ValueError(f'llama-server did not list a {recipe.backend} device. Check build and drivers.')


def command(exe,recipe,weights,port):
    cmd=[str(exe),'-m',str(weights/recipe.files[0].path),'--alias',recipe.alias,
         '--host','127.0.0.1','--port',str(port),'--offline','--no-ui','--no-mmproj',
         '--jinja','--no-context-shift','--fit','off','-ngl','99','-fa','on','-np','1',
         '-c',str(recipe.context),'-ub','256','-t','1' if recipe.backend=='cuda' else '4',
         '-ctk','f16','-ctv','f16','--reasoning-effort','xhigh','--temp','1','--top-p','0.95',
         '--top-k','64','--min-p','0']
    if recipe.draft:
        cmd+=['--model-draft',str(weights/L3.path),'-ngld','99','-ctkd','f16','-ctvd','f16',
              '--spec-type','draft-dflash2','--spec-draft-n-max','4','--spec-draft-p-min','0',
              '--spec-draft-sampling','probabilistic']
    return cmd


def idle_port(port):
    if not 1024<=port<=65535:
        raise ValueError('Use an unprivileged local port.')
    with socket.socket() as s:
        if os.name=='nt':
            s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        s.bind(('127.0.0.1',port))


@contextmanager
def server(exe,recipe,weights,port):
    idle_port(port)
    began=time.monotonic()
    with tempfile.TemporaryFile() as log:
        proc=subprocess.Popen(command(exe,recipe,weights,port),stdin=subprocess.DEVNULL,
                              stdout=log,stderr=subprocess.STDOUT,cwd=exe.parent,env=environment(recipe))
        try:
            while True:
                if proc.poll() is not None:
                    log.seek(max(0,log.seek(0,2)-1800))
                    raise RuntimeError('llama-server exited during startup. '+log.read().decode(errors='replace'))
                if time.monotonic()-began>240:
                    raise RuntimeError('Server was not ready within 240 s. Check memory pressure and drivers.')
                try:
                    conn=http.client.HTTPConnection('127.0.0.1',port,timeout=2)
                    try:
                        conn.request('GET','/health')
                        response=conn.getresponse()
                        if response.status==200 and json.loads(response.read(4096)).get('status')=='ok':
                            break
                    finally:
                        conn.close()
                except (OSError,http.client.HTTPException):
                    pass
                time.sleep(.5)
            profile=start.discover(port,recipe.alias,recipe.context)
            if proc.poll() is not None or profile['context']!=recipe.context:
                raise RuntimeError('Unexpected local model or context.')
            yield proc,profile,round(time.monotonic()-began,3)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(12)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def metric(recipe):
    if recipe.backend=='metal':
        raw=hardware._read('/usr/sbin/sysctl','-n','vm.swapusage') or ''
        found=re.search(r'used\s*=\s*(\d+(?:\.\d+)?)\s*([MGT])',raw)
        if found:
            return round(float(found[1])*{'M':1,'G':1024,'T':1048576}[found[2]])
        return None
    cards=hardware._gpus('Windows',[])
    for gpu in cards:
        if gpu['index']==recipe.index and None not in (gpu['total_mib'],gpu['free_mib']):
            return gpu['total_mib']-gpu['free_mib']
    return None


@contextmanager
def readings(recipe):
    samples=[]
    stop=threading.Event()
    def tick():
        value=metric(recipe)
        if value is not None:
            samples.append(value)
    def worker():
        while not stop.wait(1):
            tick()
    tick()
    thread=threading.Thread(target=worker,daemon=True)
    thread.start()
    try:
        yield samples
    finally:
        stop.set()
        thread.join()
        tick()


def prepare_client(args, prefix, machine):
    """Check the native client and launcher before provisioning a model."""
    apple = (machine['os'], machine['arch']) == ('Darwin', 'arm64')
    if not apple and (machine['os'], machine['arch']) != ('Windows', 'x86_64'):
        raise ValueError('Unsupported laptop client architecture.')
    launcher = prefix / 'start.py'
    expected = (ROOT / 'tools/start.py').read_bytes()
    existing = prefix.exists() or prefix.is_symlink()
    if existing:
        if not prefix.is_dir() or prefix.is_symlink():
            raise ValueError('Choose a new prefix or an existing standalone Blood client.')
        if launcher.is_symlink() or (launcher.exists() and
                (not launcher.is_file() or launcher.read_bytes() != expected)):
            raise ValueError('The existing start.py differs. Choose a new prefix.')
    lua = getattr(args, 'luajit_source', None) or Path(os.environ.get(
        'ZARYA_LUAJIT_SOURCE', str(ROOT / 'out/luajit-src.crate')))
    if apple:
        if existing:
            posix_setup.smoke(posix_setup.preview_executable(prefix))
        else:
            posix_setup.install(ROOT, prefix, objects=getattr(args, 'objects', None),
                                compiler=getattr(args, 'compiler', None), clang=getattr(args, 'clang', None),
                                luajit_source=lua)
    elif existing:
        if ((prefix / 'zarya.exe').is_symlink() or not (prefix / 'zarya.exe').is_file() or
                (prefix / 'native-blood.txt').is_symlink() or not (prefix / 'native-blood.txt').is_file() or
                (prefix / 'native-blood.txt').read_bytes() != native_setup.MARKER):
            raise ValueError('Choose a new prefix or an existing standalone Blood client.')
    else:
        native_setup.build_client(ROOT, getattr(args, 'compiler', None), lua, prefix)
    # Validate the binary before creating a launcher or touching its profile.
    if not apple:
        native_setup.smoke(prefix)
    if not launcher.exists():
        with launcher.open('xb') as dest:
            dest.write(expected)


def execute(args):
    cache=args.cache.expanduser().absolute()
    machine=hardware.detect(cache)
    print(hardware.format_report(machine))
    recipe=select(machine,args.no_draft,args.context)
    plan(recipe,args.server,cache)
    if args.action=='plan':
        return 0
    if args.seconds<1 or args.seconds>3600:
        raise ValueError('Use a time limit of 1 to 3600 s.')
    if cache.resolve().is_relative_to(ROOT) or model_cache._status(cache) and not cache.is_dir():
        raise ValueError('Use an external cache directory.')
    if args.prefix.is_symlink():
        raise ValueError('Choose a standalone installation directory, not a symlink.')
    prefix=args.prefix.resolve()
    if args.out and (args.action!='test' or args.out.exists() or args.out.is_symlink() or not args.out.parent.is_dir()):
        raise ValueError('Choose a new --out JSON path for test in an existing folder.')
    if args.action!='prepare':
        idle_port(args.port)
        check_memory(recipe,machine)
    if (prefix/start.NAME).exists():
        expected={'port':args.port,'model':recipe.alias,'context':recipe.context}
        if json.loads((prefix/start.NAME).read_bytes())!=expected:
            raise ValueError('This prefix has a different model profile. Specify a fresh --prefix.')
    prepare_client(args,prefix,machine)
    exe=(args.server.expanduser().resolve(strict=True) if args.server else
         llama_runtime.ensure(recipe.backend,cache,download=args.download))
    check_device(exe,recipe)
    weights=model_cache._ensure_files(cache/'gguf',recipe.files,download=args.download)
    if args.action=='prepare':
        print('Client, server device and weight files checked. No model loaded.')
        return 0
    check_memory(recipe,hardware.detect(cache))
    print('Starting llama-server on loopback...',flush=True)
    with readings(recipe) as samples,server(exe,recipe,weights,args.port) as (proc,profile,load):
        start.save(prefix,profile)
        if args.action=='serve':
            print('Server ready. From the project folder use',sys.executable,
                  '"'+str(prefix/'start.py')+'"', '--read-only' if recipe.backend=='metal' else '--protect',
                  '-p "Task"',flush=True)
            print('Press Ctrl+C in this terminal to unload the model.',flush=True)
            return proc.wait()
        result=trial.run(prefix,True,'xhigh',args.seconds)
    label='system_swap_mib' if recipe.backend=='metal' else 'device_used_mib'
    result.update(profile=machine['profile']['id'],backend=recipe.backend,
                  engine='custom' if args.server else 'llama.cpp-b13502',model=recipe.alias,
                  dflash2=recipe.draft,load_s=load,
                  memory=dict(metric=label,samples=len(samples),before=samples[0] if samples else None,
                              peak=max(samples,default=None),after=samples[-1] if samples else None))
    body=json.dumps(result,indent=2,allow_nan=False)
    if args.out:
        with args.out.open('x',encoding='utf8',newline='\n') as f:
            f.write(body+'\n')
    print(body)
    return 0 if result['passed'] else 1


def main():
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument('action',choices=('plan','prepare','test','serve'),default='plan',nargs='?')
    p.add_argument('--download',action='store_true',help='Allow runtime and model downloads')
    p.add_argument('--cache',type=Path,default=CACHE)
    p.add_argument('--server',type=Path,help='Use a trusted local llama-server binary instead of the pinned build')
    p.add_argument('--port',type=int,default=18095)
    p.add_argument('--prefix',type=Path,default=ROOT/'out/zarya')
    p.add_argument('--objects',type=Path,help='Trusted Blood project objects for Apple Silicon')
    p.add_argument('--clang',type=Path,help='Clang for local Apple Silicon Blood compilation')
    p.add_argument('--compiler',type=Path,help='Blood compiler (pair with --clang on macOS)')
    p.add_argument('--luajit-source',type=Path,help='Pinned LuaJIT source archive')
    p.add_argument('--seconds',type=int,default=240)
    p.add_argument('--context',type=int,choices=(4096,8192,16384))
    p.add_argument('--no-draft',action='store_true',help='Run CUDA without the optional L3 assistant')
    p.add_argument('--out',type=Path,help='Save the sanitized trial result to a new file')
    return execute(p.parse_args())


if __name__=='__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError,http.client.HTTPException) as err:
        sys.exit(str(err))
