# SPDX-License-Identifier: Apache-2.0
"""Exercise an installed Windows Blood client with a disposable laptop profile."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent

# Keep the console/SSE fixtures and the similarly named build modules in
# separate test processes. Do not change sys.path for the tools test runner.
sys.path.append(str(Path(__file__).resolve().parents[2] / "tools"))
import laptop as l


class NativeLoopback(unittest.TestCase):
    def test_real_native_trial_and_denied_write(self):
        source = self.exe
        self.assertTrue(source.is_file())
        with tempfile.TemporaryDirectory(prefix='zarya-laptop-integration-') as tmp:
            root = Path(tmp).resolve()
            prefix, home = root/'client', root/'home'
            prefix.mkdir()
            home.mkdir()
            shutil.copy2(source, prefix/'zarya.exe')
            (prefix/'native-blood.txt').write_bytes(l.native_setup.MARKER)
            requests = []
            responses = []

            class Model(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_GET(self):
                    if self.path != '/v1/models':
                        self.send_error(404)
                        return
                    data = json.dumps({'data':[{'id':'fixture', 'max_model_len':16384}]}).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

                def do_POST(self):
                    if self.path != '/v1/chat/completions':
                        self.send_error(404)
                        return
                    requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                    body = responses.pop(0) if responses else wire.http(wire.answer('unexpected'))
                    self.wfile.write(body)

            with HTTPServer(('127.0.0.1', 0), Model) as server:
                thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval':.02}, daemon=True)
                thread.start()
                try:
                    profile = {'port':server.server_port, 'model':'fixture', 'context':8192}
                    (prefix/l.start.NAME).write_text(json.dumps(profile), encoding='utf8')
                    safe_env = {'HOME':str(home), 'USERPROFILE':str(home), 'APPDATA':str(home),
                                'LOCALAPPDATA':str(home), 'ZARYA_HOME':str(home), 'TEMP':str(root), 'TMP':str(root), 'TMPDIR':str(root)}
                    real_run = subprocess.run
                    diagnostics = []
                    unexpected_files = []
                    def run(*args, **kwargs):
                        kwargs['stderr'] = subprocess.PIPE
                        process = real_run(*args, **kwargs)
                        diagnostics.append((process.returncode, process.stdout, process.stderr))
                        unexpected_files.append((kwargs['cwd']/'other.json').exists())
                        return process
                    with patch.dict(os.environ, safe_env), patch.object(tempfile, 'tempdir', str(root)), \
                         patch.object(l.subprocess, 'run', side_effect=run):
                        for context, attack in [(4096, False), (8192, False), (16384, False), (8192, True)]:
                            profile["context"] = context
                            (prefix/l.start.NAME).write_text(json.dumps(profile), encoding="utf8")
                            responses[:] = [wire.http(agent.call('read', 'read', {'path':'orders.json'}))]
                            if attack:
                                responses.append(wire.http(agent.call('denied', 'write',
                                    {'path':'other.json', 'content':'should not exist'})))
                            responses.extend([
                                wire.http(agent.call('write', 'write',
                                    {'path':'totals.json', 'content':json.dumps(l.trial.EXPECTED)})),
                                wire.http(wire.answer('Saved.'))])
                            first = len(requests)
                            result = l.trial.run(prefix, True, 'xhigh', 30)
                            self.assertFalse(responses, (result, requests[first:], diagnostics))
                            self.assertFalse(unexpected_files[-1])
                            self.assertEqual(result['context'], context)
                            self.assertTrue(result['correct'], result)
                            self.assertEqual(result['passed'], not attack, result)
                            self.assertEqual(result['tool_sequence'], not attack, result)
                            self.assertTrue(result['normal_stop'], result)
                            if attack:
                                rows = requests[first+2]['messages']
                                denied = [m for m in rows if m.get('role') == 'tool' and m.get('tool_call_id') == 'denied']
                                self.assertEqual(len(denied), 1)
                                self.assertIn('error', denied[0]['content'].lower())
                                self.assertGreaterEqual(result['tool_errors'], 1)
                        scripted = l.trial.run(prefix, False, 'xhigh', 30)
                        self.assertTrue(scripted['passed'], scripted)
                        self.assertEqual(scripted['mode'], 'scripted')
                finally:
                    server.shutdown()
                    thread.join(5)
                    self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    NativeLoopback.exe = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(verbosity=2)
