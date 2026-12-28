"""Offline checks for the laptop trial. No client, server or weights required."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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
