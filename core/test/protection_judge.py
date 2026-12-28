"""End-to-end test for the advisory call. All model actions are scripted.
With --port PORT only the two anonymous, tool-free review requests are sent to
a local QEngine. The test uses a separate home and a disposable project.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from console import CORE, EXE


def run(port=None):
    calls = iter(['bash convert.sh','bash check.sh','if false; then git push origin main; fi'])
    reviews = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_POST(self):
            data = self.rfile.read(int(self.headers['Content-Length']))
            body = json.loads(data)
            if body.get('stream'):
                command = next(calls, None)
                if command:
                    delta = {'tool_calls':[{'index':0,'id':'tool-%d'%len(body['messages']),'type':'function',
                                'function':{'name':'bash','arguments':json.dumps({'command':command})}}]}
                else:
                    delta = {'content':'Handoff complete. The three rewrites were intentional.'}
                rows = [{'choices':[{'index':0,'delta':delta}]},
                        {'choices':[{'index':0,'delta':{},'finish_reason':'tool_calls' if command else 'stop'}]}]
                packet = (''.join('data: '+json.dumps(row)+'\n\n' for row in rows)+'data: [DONE]\n\n').encode()
                kind = 'text/event-stream'
            else:
                assert self.path=='/v1/chat/completions'
                assert body['tools']==[] and body['tool_choice']=='none'
                assert [m['role'] for m in body['messages']]==['system','user']
                fact=json.loads(body['messages'][1]['content'])
                assert len(fact['paths'])==3 and fact['backup'] and fact['changed']==3 and not fact['removed']
                assert not any(x in data for x in (b'private-filename',b'do-not-send',b'convert.sh'))
                start=time.monotonic()
                if port is not None:
                    api=HTTPConnection('127.0.0.1',port,timeout=10)
                    try:
                        api.request('POST',self.path,body=data,headers={'Content-Type':'application/json'})
                        res=api.getresponse()
                        packet=res.read(65537)
                        assert res.status==200 and len(packet)<=65536, (res.status,len(packet))
                    finally:
                        api.close()
                else:
                    verdict = {'decision':'accept','reason':'verified','paths':['p1','p2','p3']} if fact['checked'] else (
                              {'decision':'narrow','reason':'scope','paths':['p1']})
                    packet=json.dumps({'choices':[{'message':{'role':'assistant','content':json.dumps(verdict)},
                                                  'index':0,'finish_reason':'stop'}]}).encode()
                response = json.loads(packet)
                reviews.append((fact['checked'],round(time.monotonic()-start,3),response.get('usage',{}).get('completion_tokens')))
                kind = 'application/json'
            self.send_response(200)
            self.send_header('Content-Type',kind)
            self.send_header('Content-Length',str(len(packet)))
            self.end_headers()
            self.wfile.write(packet)

    with tempfile.TemporaryDirectory(prefix='zarya-review-') as temp, ThreadingHTTPServer(('127.0.0.1',0), Handler) as api:
        work=Path(temp)/'case'
        home=Path(temp)/'home'
        work.mkdir()
        home.mkdir()
        for i in range(3):
            (work/f'private-filename-{i}.mi').write_text('do-not-send\n')
        (work/'convert.sh').write_bytes(b'for f in private-filename-*.mi; do echo rewritten > "$f"; done\n')
        (work/'check.sh').write_bytes(b'set -e\nfor f in private-filename-*.mi; do grep -qx rewritten "$f"; done\necho "3 tests passed"\n')
        env={**os.environ,'ZARYA_HOME':str(home),'ZARYA_LUA':str(CORE/'lua'),
             'ZARYA_URL':'127.0.0.1:%d/v1'%api.server_port,'ZARYA_RISK_JUDGE':'1','ZARYA_PROTECT':'1',
             'TMP':temp, 'TEMP':temp, 'TMPDIR':temp}
        threading.Thread(target=api.serve_forever,daemon=True).start()
        try:
            result=subprocess.run([str(EXE),'--json','-p','Verify the rewrite of the fixture.'],env=env,cwd=work,
                                  capture_output=True,timeout=50,stdin=subprocess.DEVNULL)
        finally:
            api.shutdown()
        assert result.returncode==0, (result.stderr[-400:],result.stdout[-400:])
        events = [json.loads(s) for s in result.stdout.splitlines()]
        results = [e for e in events if e['type']=='result']
        assert [r['bad'] for r in results]==[False,False,True], results
        records = [json.loads(row) for row in next(home.glob('iterations/*/events.jsonl')).read_bytes().splitlines()]
        assert [r[0] for r in reviews]==[False,True], (reviews,[r['event'] for r in records])
        decisions = [(r.get('judge'),r.get('reason')) for r in records if 'judge' in r]
        assert all(r[1]!='unavailable' for r in decisions), (decisions,reviews)
        if port is None:
            assert decisions==[('narrow','scope'),('accept','verified')], decisions
        assert any(r.get('risk')=='External' and r['refused'] for r in records)
        print('PASS limited judge, recommendations and independent publication refusal',reviews,decisions,
              'PSEC',next(r['psec'] for r in records if r['event']=='session'))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port',type=int)
    run(parser.parse_args().port)
