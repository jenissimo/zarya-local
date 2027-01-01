"""Offline checks for the laptop trial. No client, server or weights required."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import trial


class Trial(unittest.TestCase):
    def setUp(self):
        self.events = [
            dict(type='inference',completion_tokens=22,first_delta_s=.25,
                 timings=dict(predicted_n=21,predicted_ms=70),id='private'),
            dict(type='call',name='read_orders',args={'path':'private'}),
            dict(type='result',bad=False,text='private'),
            dict(type='inference',completion_tokens=10,timings=dict(predicted_n=9,predicted_ms=30)),
            dict(type='call',name='save_totals',args={'content':'private'}),
            dict(type='result',bad=False,text='private'),
            dict(type='answer',finish='stop',text='private'),
            dict(type='end',trouble=None),
        ]

    def summary(self,code=0,correct=True,partial=b''):
        raw = b''.join(json.dumps(e).encode()+b'\n' for e in self.events)+partial
        return trial.summarize(raw,code,4.5,correct)

    def test_grade(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'result'
            self.assertFalse(trial.accepted(path))
            for data in ('{"fern":350,"blue":455,"red":0}','{"fern":350.0,"blue":455}',
                         '{"blue":9,"blue":455,"fern":350}', '[]', '{', ' '*4100, 'null'):
                path.write_text(data,encoding='utf8')
                self.assertFalse(trial.accepted(path))
            path.write_text('{"fern":350,"blue":455}\n', encoding='utf8')
            self.assertTrue(trial.accepted(path))

    def test_summary(self):
        row=self.summary()
        self.assertTrue(row['passed'])
        self.assertEqual(row['first_delta_s'],.25)
        self.assertEqual(row['completion_tokens'],32)
        self.assertEqual(row['decode_tps'],300)
        self.assertNotIn('private',json.dumps(row))
        self.events[0].update(completion_tokens='private',first_delta_s='private',timings=None)
        self.assertTrue(all(self.summary()[k] is None for k in
                            ('completion_tokens','first_delta_s','decode_tps')))

    def test_failure(self):
        self.assertFalse(self.summary(correct=False)['passed'])
        self.assertTrue(self.summary(code=None)['timeout'])
        self.assertFalse(self.summary(code=None)['passed'])
        self.assertFalse(self.summary(partial=b'{"type"')['normal_stop'])
        self.events[-1]['trouble']='private'
        self.assertFalse(self.summary()['passed'])
        self.events[-1]['trouble']=None
        self.events[-2]['finish']='length'
        self.assertFalse(self.summary()['normal_stop'])
        self.events[-2]['finish']='stop'
        self.events[2]['bad']=True
        self.assertFalse(self.summary()['passed'])
        self.events[2]['bad']=False
        self.events[1]['name']='bash'
        self.assertFalse(self.summary()['passed'])

    def test_native_summary_checks_actual_names_and_paths(self):
        self.events[1] = dict(type='call', name='read', args={'path':'orders.json'})
        self.events[4] = dict(type='call', name='write', args={'path':'totals.json', 'content':'{}'})
        raw = lambda: b'\n'.join(json.dumps(e).encode() for e in self.events)
        self.assertTrue(trial.summarize(raw(), 0, 1.0, True, native=True)['passed'])
        self.assertFalse(trial.summarize(raw(), 0, 1.0, True)['passed'])
        self.events[4]['args']['path'] = '../totals.json'
        self.assertFalse(trial.summarize(raw(), 0, 1.0, True, native=True)['passed'])
        self.events[4]['name'] = 'save_totals'
        self.assertFalse(trial.summarize(raw(), 0, 1.0, True, native=True)['passed'])

    def test_marker_selection_and_legacy_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            (prefix/trial.PROGRAM).write_bytes(b'fixture')
            profile = {'port':1234, 'model':'fixture', 'context':8192}
            def child(cmd, **kw):
                self.assertNotIn('--allow-write', cmd)
                self.assertIn('ZARYA_LUA', kw['env'])
                self.assertTrue((Path(kw['env']['ZARYA_LUA'])/'trial.lua').is_file())
                (kw['cwd']/'totals.json').write_text(json.dumps(trial.EXPECTED), encoding='utf8')
                return Mock(returncode=0, stdout=b'\n'.join(json.dumps(e).encode() for e in self.events))
            with patch.object(trial, 'profile', return_value=profile) as select, \
                 patch.object(trial.subprocess, 'run', side_effect=child):
                self.assertTrue(trial.run(prefix, True, 'xhigh', 10, reference=True)['passed'])
                self.assertFalse(select.call_args.kwargs['native'])
            (prefix/'zarya-posix').touch()
            (prefix/'native-blood.txt').write_bytes(b'bad')
            with patch.object(trial, 'profile') as select:
                with self.assertRaisesRegex(ValueError, 'marker'):
                    trial.run(prefix, True, 'xhigh', 10)
                select.assert_not_called()

    def test_missing_blood_does_not_run_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            (prefix / trial.PROGRAM).write_bytes(b'fixture')
            with patch.object(trial, 'profile') as profile, patch.object(trial.subprocess, 'run') as child:
                with self.assertRaisesRegex(ValueError, 'Blood|installation'):
                    trial.run(prefix, True, 'xhigh', 10)
                profile.assert_not_called()
                child.assert_not_called()

    def test_only_saved_loopback(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(trial.start,'discover') as discover:
            path = Path(tmp)/trial.start.NAME
            path.write_text('{"model":"x","context":4096,"port":123,"host":"other"}')
            with self.assertRaises(ValueError):
                trial.profile(path.parent,True)
            discover.assert_not_called()
            path.write_text('{"model":"x","context":4096,"port":123}')
            trial.profile(path.parent,True)
            discover.assert_called_once_with(port=123,context=4096,model='x')

    @patch.object(trial,'run')
    def test_explicit_mode_and_fresh_report(self,run):
        with tempfile.TemporaryDirectory() as tmp,contextlib.redirect_stderr(io.StringIO()),\
                contextlib.redirect_stdout(io.StringIO()):
            out = Path(tmp)/'report.json'
            with self.assertRaises(SystemExit):
                trial.main([])
            run.assert_not_called()
            run.return_value=self.summary()
            self.assertEqual(trial.main(['--self-test','--out',str(out)]),0)
            self.assertEqual(json.loads(out.read_bytes()),run.return_value)
            with self.assertRaises(SystemExit):
                trial.main(['--live','--out',str(out)])
            self.assertEqual(run.call_count,1)


if __name__=='__main__':
    unittest.main()
