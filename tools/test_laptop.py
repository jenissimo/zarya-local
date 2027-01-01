"""Exercise profile decisions and process cleanup with no real model or network."""
import argparse
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import laptop as l


def windows(free=14400):
    return dict(os='Windows',arch='x86_64',gpus=[dict(index=1,free_mib=free,total_mib=16384)],
                ram=dict(total_mib=65536,unified=None),
                profile=dict(id='nvidia-16gb',gpu_index=1))


def mac():
    return dict(os='Darwin',arch='arm64',gpus=[],ram=dict(total_mib=16384,unified=True),
                profile=dict(id='apple-silicon-16gb',gpu_index=None))


class Profiles(unittest.TestCase):
    def test_windows(self):
        w=l.select(windows())
        l.check_memory(w,windows())
        self.assertEqual(w.files,(l.IQ3,l.L3))
        self.assertEqual(w.context,8192)
        self.assertEqual(l.environment(w)['CUDA_VISIBLE_DEVICES'],'1')
        cmd=l.command('server',w,Path('space here'),18095)
        self.assertIn('draft-dflash2',cmd)
        self.assertIn(str(Path('space here')/l.L3.path),cmd)
        self.assertEqual(cmd[cmd.index('--host')+1],'127.0.0.1')
        self.assertIn('--no-mmproj',cmd)
        self.assertIn('--offline',cmd)
        self.assertEqual(cmd[cmd.index('-np')+1],'1')

    def test_memory_guard(self):
        for free in (0,13000,None):
            with self.assertRaises(ValueError):
                l.check_memory(l.select(windows()),windows(free))
        small=l.select(windows(),True)
        l.check_memory(small,windows(13000))
        self.assertEqual(small.files,(l.IQ3,))
        self.assertNotIn('--model-draft',l.command('server',small,Path('w'),18095))

    def test_shared(self):
        x=l.select(mac())
        l.check_memory(x,mac())
        self.assertEqual(x.files,(l.IQ2,))
        self.assertEqual(x.context,4096)
        self.assertNotIn('draft-dflash2',l.command('server',x,Path('w'),18095))
        with self.assertRaisesRegex(ValueError,'Rosetta'):
            l.select({**mac(),'arch':'x86_64'})
        with self.assertRaises(ValueError):
            l.select({**mac(),'profile':dict(id='external')})

    def test_plan_only(self):
        args=argparse.Namespace(action='plan',cache=Path('.'),no_draft=False,context=None,server=None)
        with patch('builtins.print'),patch.object(l.hardware,'detect',return_value=mac()),\
             patch.object(l.hardware,'format_report'),patch.object(l.posix_setup,'install') as setup,\
             patch.object(l.llama_runtime,'ensure') as install:
            self.assertEqual(l.execute(args),0)
            setup.assert_not_called()
            install.assert_not_called()

    def test_windows_native_build_and_reuse_without_cargo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            prefix = root / 'install'
            source = root / 'source.crate'
            args = argparse.Namespace(target=root/'target', download=False,
                                      compiler=root/'blood.exe', luajit_source=source)
            def build(repo, compiler, archive, dest):
                self.assertEqual((compiler, archive), (args.compiler, source))
                dest.mkdir()
                (dest/'zarya.exe').write_bytes(b'fixture')
                (dest/'native-blood.txt').write_bytes(l.native_setup.MARKER)
            with patch.object(l.posix_setup, 'install') as posix, \
                 patch.object(l.native_setup, 'build_client', side_effect=build) as native, \
                 patch.object(l.native_setup, 'smoke') as smoke:
                l.prepare_client(args, prefix, windows())
                self.assertEqual((prefix/'start.py').read_bytes(), (l.ROOT/'tools/start.py').read_bytes())
                native.assert_called_once()
                smoke.assert_called_once_with(prefix)
                l.prepare_client(args, prefix, windows())
                self.assertEqual(native.call_count, 1)
                self.assertEqual(smoke.call_count, 2)
                posix.assert_not_called()

    def test_windows_rejects_invalid_client_before_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            args = argparse.Namespace(target=None, download=False, compiler=None, luajit_source=None)
            with patch.object(l.posix_setup, 'install') as posix, \
                 patch.object(l.native_setup, 'build_client') as build, \
                 patch.object(l.native_setup, 'smoke') as smoke:
                with self.assertRaises(ValueError):
                    l.prepare_client(args, prefix, windows())
                (prefix/'zarya.exe').write_bytes(b'fixture')
                (prefix/'native-blood.txt').write_bytes(b'wrong')
                with self.assertRaises(ValueError):
                    l.prepare_client(args, prefix, windows())
                (prefix/'native-blood.txt').write_bytes(l.native_setup.MARKER)
                (prefix/'start.py').write_bytes(b'foreign')
                with self.assertRaises(ValueError):
                    l.prepare_client(args, prefix, windows())
                smoke.assert_not_called()
                build.assert_not_called()
                posix.assert_not_called()

    def test_windows_failing_smoke_does_not_install_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            (prefix/'zarya.exe').write_bytes(b'fixture')
            (prefix/'native-blood.txt').write_bytes(l.native_setup.MARKER)
            args = argparse.Namespace(target=None, download=False, compiler=None, luajit_source=None)
            with patch.object(l.native_setup, 'smoke', side_effect=ValueError('bad client')):
                with self.assertRaisesRegex(ValueError, 'bad client'):
                    l.prepare_client(args, prefix, windows())
            self.assertFalse((prefix/'start.py').exists())

    def test_mac_installs_and_reuses_checked_posix_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)/'client'
            args = argparse.Namespace(objects=Path('objects'), luajit_source=Path('lua.crate'))
            def install(root, path, **kwargs):
                self.assertEqual(root, l.ROOT)
                self.assertEqual(kwargs, dict(objects=args.objects, compiler=None, clang=None,
                                              luajit_source=args.luajit_source))
                path.mkdir()
                (path/'zarya-posix').touch()
            exe = prefix/'zarya-posix'
            with patch.object(l.posix_setup, 'install', side_effect=install) as build, \
                 patch.object(l.posix_setup, 'preview_executable', return_value=exe) as check, \
                 patch.object(l.posix_setup, 'smoke') as smoke, \
                 patch.object(l.native_setup, 'build_client') as native:
                l.prepare_client(args, prefix, mac())
                self.assertEqual((prefix/'start.py').read_bytes(), (l.ROOT/'tools/start.py').read_bytes())
                l.prepare_client(args, prefix, mac())
                build.assert_called_once()
                check.assert_called_once_with(prefix)
                smoke.assert_called_once_with(exe)
                native.assert_not_called()
                (prefix/'start.py').write_bytes(b'foreign')
                with self.assertRaisesRegex(ValueError, 'differs'):
                    l.prepare_client(args, prefix, mac())
                smoke.assert_called_once()

    def test_mac_existing_prefix_fails_before_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            with patch.object(l.posix_setup, 'preview_executable', return_value=prefix/'zarya-posix'), \
                 patch.object(l.posix_setup, 'smoke', side_effect=ValueError('bad client')):
                with self.assertRaisesRegex(ValueError, 'bad client'):
                    l.prepare_client(argparse.Namespace(), prefix, mac())
            self.assertFalse((prefix/'start.py').exists())

    def test_windows_prepare_uses_native_client_and_preserves_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            prefix = root/'client'
            prefix.mkdir()
            (prefix/'zarya.exe').write_bytes(b'client')
            (prefix/'native-blood.txt').write_bytes(l.native_setup.MARKER)
            profile = {'port': 18095, 'model': l.select(windows()).alias, 'context': 8192}
            (prefix/l.start.NAME).write_text(json.dumps(profile), encoding='utf8')
            server = root/'server.exe'
            server.write_bytes(b'server')
            args = argparse.Namespace(action='prepare', cache=root/'cache', no_draft=False,
                context=None, server=server, seconds=240, prefix=prefix, out=None,
                port=18095, target=None, download=False, compiler=None, luajit_source=None)
            with patch('builtins.print'), patch.object(l.hardware, 'detect', return_value=windows()), \
                 patch.object(l.hardware, 'format_report'), patch.object(l.posix_setup, 'install') as posix, \
                 patch.object(l.native_setup, 'smoke') as smoke, \
                 patch.object(l, 'check_device') as device, \
                 patch.object(l.model_cache, '_ensure_files') as weights:
                self.assertEqual(l.execute(args), 0)
                posix.assert_not_called()
                smoke.assert_called_once_with(prefix)
                device.assert_called_once()
                self.assertFalse(weights.call_args.kwargs['download'])
            self.assertEqual(json.loads((prefix/l.start.NAME).read_bytes()), profile)
            self.assertTrue((prefix/'start.py').is_file())

    def test_windows_rejects_profile_mismatch_before_client_or_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prefix = root/'client'
            prefix.mkdir()
            (prefix/l.start.NAME).write_text('{}', encoding='utf8')
            args = argparse.Namespace(action='prepare', cache=root/'cache', no_draft=False,
                context=None, server=None, seconds=240, prefix=prefix, out=None,
                port=18095, target=None, download=False, compiler=None, luajit_source=None)
            with patch('builtins.print'), patch.object(l.hardware, 'detect', return_value=windows()), \
                 patch.object(l.hardware, 'format_report'), patch.object(l, 'prepare_client') as client, \
                 patch.object(l.llama_runtime, 'ensure') as runtime:
                with self.assertRaisesRegex(ValueError, 'different model profile'):
                    l.execute(args)
                client.assert_not_called()
                runtime.assert_not_called()

    def test_native_summary_requires_exact_paths_and_order(self):
        events = [dict(type='inference', completion_tokens=4, first_delta_s=.2),
                  dict(type='call', name='read', args={'path':'orders.json'}),
                  dict(type='result', bad=False),
                  dict(type='call', name='write', args={'path':'totals.json','content':'{}'}),
                  dict(type='result', bad=False),
                  dict(type='answer', finish='stop'), dict(type='end', trouble=None)]
        raw = lambda: b'\n'.join(json.dumps(e).encode() for e in events)
        self.assertTrue(l.trial.summarize(raw(), 0, 1.0, True, native=True)['passed'])
        events[1]['args']['path'] = 'other.json'
        self.assertFalse(l.trial.summarize(raw(), 0, 1.0, True, native=True)['passed'])
        events[1]['args']['path'] = 'orders.json'
        events[3]['args']['path'] = '../totals.json'
        self.assertFalse(l.trial.summarize(raw(), 0, 1.0, True, native=True)['passed'])
        self.assertFalse(l.trial.summarize(raw()+b'\n{', 0, 1.0, True, native=True)['passed'])

    def test_posix_launcher_and_trial_prefer_blood_over_leftover_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            exe = prefix/'zarya-posix'
            exe.touch()
            (prefix/'zarya').touch()
            server = {'port':18095, 'model':'model', 'context':8192}
            l.start.save(prefix, server)
            with patch.object(l.start.os, 'name', 'posix'), patch.object(l.start, 'BASE', prefix), \
                 patch.object(l.start, 'discover', return_value=server), \
                 patch.object(l.subprocess, 'call', return_value=0) as run:
                self.assertEqual(l.start.launch(), 0)
                self.assertEqual(run.call_args.args[0][0], exe)
            with patch.object(l.start, 'client_path', return_value=exe), \
                 patch.object(l.trial, 'profile', return_value=server), \
                 patch.object(l.subprocess, 'run', return_value=Mock(stdout=b'', returncode=1)) as run:
                self.assertFalse(l.trial.run(prefix, True, 'xhigh', 20)['passed'])
                cmd = run.call_args.args[0]
                self.assertEqual(cmd[:3], [exe, '--allow-write', 'totals.json'])
                self.assertNotIn('--protect', cmd)
                self.assertIn('ZARYA_LUA', run.call_args.kwargs['env'])

    def test_native_trial_uses_restricted_project_without_lua_or_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            (prefix/l.trial.PROGRAM).write_bytes(b'fixture')
            (prefix/'native-blood.txt').write_bytes(l.native_setup.MARKER)
            events = [dict(type='inference', completion_tokens=4),
                      dict(type='call', name='read', args={'path':'orders.json'}),
                      dict(type='result', bad=False),
                      dict(type='call', name='write', args={'path':'totals.json','content':'{}'}),
                      dict(type='result', bad=False), dict(type='answer', finish='stop'),
                      dict(type='end', trouble=None)]
            def run(cmd, **kw):
                self.assertIn('--protect', cmd)
                self.assertEqual(cmd[cmd.index('--allow-write')+1], 'totals.json')
                self.assertNotIn('--sandbox', cmd)
                self.assertNotIn('ZARYA_LUA', kw['env'])
                self.assertEqual(json.loads((kw['cwd']/'orders.json').read_bytes()), l.trial.ORDERS)
                (kw['cwd']/'totals.json').write_text(json.dumps(l.trial.EXPECTED), encoding='utf8')
                return Mock(returncode=0, stdout=b'\n'.join(json.dumps(e).encode() for e in events))
            server = {'port':18095, 'model':'model', 'context':8192}
            with patch.object(l.trial.start, 'client_path', return_value=prefix/l.trial.PROGRAM), \
                 patch.object(l.trial, 'profile', return_value=server), \
                 patch.object(l.subprocess, 'run', side_effect=run):
                result = l.trial.run(prefix, True, 'xhigh', 20)
            self.assertTrue(result['passed'])
            self.assertEqual(result['mode'], 'live')
            self.assertEqual(result['context'], 8192)

    def test_bad_runtime(self):
        for device in (b'  MTL0: Apple M1',b'Metal: Apple M1'):
            with patch.object(l.subprocess,'run',return_value=Mock(returncode=0,stdout=device,stderr=b'')):
                l.check_device(Path('server'),l.select(mac()))
        with patch.object(l.subprocess,'run',return_value=Mock(returncode=0,stdout=b'CPU',stderr=b'')):
            with self.assertRaisesRegex(ValueError,'device'):
                l.check_device(Path('server'),l.select(mac()))

    def test_cleanup_after_connection_or_trial_error(self):
        for fail in (False,True):
            r=l.select(mac())
            proc=Mock()
            proc.poll.return_value=None
            http=Mock()
            http.getresponse.return_value.status=200
            http.getresponse.return_value.read.return_value=b'{"status":"ok"}'
            with patch.object(l,'idle_port'),patch.object(l.subprocess,'Popen',return_value=proc),\
                 patch.object(l.http.client,'HTTPConnection',return_value=http),\
                 patch.object(l.start,'discover',side_effect=ValueError if fail else None,
                              return_value={'context':r.context}):
                with self.assertRaises(ValueError):
                    with l.server(Path('server'),r,Path('m'),18095):
                        self.assertFalse(fail)
                        raise ValueError('trial failed')
                proc.terminate.assert_called_once()
                proc.wait.assert_called_once()

    def test_small_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            f=l.model_cache.ModelFile(Path('sample.gguf'),'unused',3,
                  'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
            (root/f.path).write_bytes(b'abc')
            self.assertEqual(l.model_cache._ensure_files(root,[f],report=lambda s:None),root.resolve())
            (root/f.path).write_bytes(b'ABC')
            with self.assertRaisesRegex(ValueError,'SHA-256'):
                l.model_cache._ensure_files(root,[f],report=lambda s:None)
            with self.assertRaises(ValueError):
                l.model_cache._ensure_files(root,[l.gguf('../x',0,'')])


if __name__ == "__main__":
    unittest.main()
