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
             patch.object(l.hardware,'format_report'),patch.object(l.project,'setup') as setup,\
             patch.object(l.llama_runtime,'ensure') as install:
            self.assertEqual(l.execute(args),0)
            setup.assert_not_called()
            install.assert_not_called()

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
