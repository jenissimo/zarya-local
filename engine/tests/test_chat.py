# SPDX-License-Identifier: Apache-2.0
"""CPU checks for the Glimmer protocol, image jobs and local HTTP transport."""
import base64
from contextlib import redirect_stderr
import http.client
import io
import json
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, call, patch

from ze import MODEL, glimmer, server, session, vision


def tool(name="save"):
    fields = dict(type="object", required=["content"], additionalProperties=False,
                  properties={"content": {"type": "string"}, "count": {"type": "integer"}})
    return {"type": "function", "function": {"name": name, "parameters": fields}}


def invoke(*pairs):
    params = "".join(f'<atem:parameter name="{k}">{v}</atem:parameter>' for k, v in pairs)
    return f'<atem:function_calls><atem:invoke name="save">{params}</atem:invoke></atem:function_calls>'


class Chat(unittest.TestCase):
    def setUp(self):
        self.spec = glimmer.schemas([tool()])
        self.msg = invoke(("content", "17"), ("count", "4"))
        self.pieces = {1: "assistant to=user", 2: "to=self", 3: "to=save", 4: "to=not_a_tool",
                       5: self.msg, 6: "ok", 7: "thought", 8: "<|message|>to=save", 9: "a"}
        self.fmt = object.__new__(glimmer.Glimmer)
        self.fmt.markers = {100: "start", 101: "message", 102: "eom", 103: "eot", 104: "end_of_text"}
        self.fmt.tok = SimpleNamespace(decode=lambda ids, **_: "".join(self.pieces[t] for t in ids))

    def events(self, ids):
        return list(self.fmt.events(iter(ids), self.spec))

    def test_reasoning_and_text_never_become_tool_calls(self):
        events = self.events([100, 2, 101, 7, 102, 100, 1, 101, 8, 5, 103])
        self.assertEqual(events, [{"reasoning_content": "thought"}, {"content": "<|message|>to=save" + self.msg}])
        # Decode chunks on a long reply, then flush the final short text.
        chunks = self.events([1, 101] + [9] * 13)
        self.assertEqual("".join(c["content"] for c in chunks), "a" * 13)

    def test_tool_recipient_and_indices(self):
        rows = self.events([3, 101, 5, 102, 100, 3, 101, 5, 103])
        calls = [row["tool_calls"][0] for row in rows]
        self.assertEqual([c["index"] for c in calls], [0, 1])
        self.assertNotEqual(calls[0]["id"], calls[1]["id"])
        self.assertEqual(calls[0]["function"]["name"], "save")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"content": "17", "count": 4})

    def test_progress_counts_reply_and_current_call_without_previewing_arguments(self):
        before, after = invoke(("content","@")).split("@")
        self.pieces.update({10: before, 11: "private text", 12: after})
        intro = [100, 2, 101, 7, 102]
        draft = [100, 3, 101, 10] + [11] * 33 + [12]
        stream = iter(intro + draft + [102, 100, 3, 101, 5, 103])
        events = self.fmt.events(stream, self.spec, progress=True)
        self.assertEqual(next(events), {"reasoning_content":"thought", "zarya_tokens":len(intro)})
        for n in (1, 16, 32):
            self.assertEqual(next(events), {"tool_progress":dict(name="save",index=0,
                                                              tokens=len(intro)+3+n,draft_tokens=n)})
        call = next(events)["tool_calls"][0]
        self.assertEqual(json.loads(call["function"]["arguments"]), {"content":"private text" * 33})
        self.assertEqual(next(events), {"tool_progress":dict(name="save",index=1,
                                                         tokens=len(intro)+len(draft)+5,draft_tokens=1)})
        self.assertEqual(next(events)["tool_calls"][0]["index"],1)
        self.assertEqual(list(events),[])

    def test_text_progress_counts_generated_ids_instead_of_chunks(self):
        ids = [2,101] + [7]*9 + [102,100,1,101] + [6]*9
        events = list(self.fmt.events(ids,self.spec,progress=True))
        self.assertEqual([event.pop("zarya_tokens") for event in events], [10,12,23,24])
        self.assertEqual(events, self.events(ids))
        self.assertEqual(events[0], {"reasoning_content":"thought"*8})
        self.assertEqual(events[-1], {"content":"ok"})

    def test_progress_is_not_a_tool_call(self):
        # Even a complete ATEM payload cannot be committed without its end marker.
        self.assertEqual(list(self.fmt.events([3,101,5], self.spec, progress=True)),
                         [{"tool_progress":dict(name="save",index=0,tokens=3,draft_tokens=1)}])
        invalid = self.fmt.events([4,101,5,103],self.spec,progress=True)
        with self.assertRaisesRegex(ValueError, "Invalid recipient"):
            next(invalid)

    def test_missing_boundary_never_submits(self):
        for ids in ([3], [3, 101], [3, 101, 5]):
            with self.subTest(ids=ids):
                self.assertEqual(self.events(ids), [])
        for ids in ([4, 101, 5, 102], [3, 101, 6, 102], [1, 101, 100], [102], [9] * 161):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                self.events(ids)

    def test_ambiguous_calls(self):
        for value in (self.msg[:-8], self.msg.replace('name="save"', 'name="other"'),
                      invoke(), invoke(("content", "a"), ("content", "b")),
                      invoke(("content", "a"), ("extra", "b")),
                      invoke(("content", "a"), ("count", "4a")),
                      self.msg + self.msg, "prose " + self.msg):
            with self.subTest(value=value), self.assertRaises(ValueError):
                glimmer.parse_call("save", value, self.spec)

    def test_wrong_json_type(self):
        for raw in ('"oops"', "true", "[]", "null"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                glimmer.parse_call("save", invoke(("content", "ok"), ("count", raw)), self.spec)

    def test_reserved_untrusted_or_duplicate_names(self):
        for bad in ([tool("user")], [tool("self")], [tool("commentary")],
                    [tool("unsafe\nname")], [tool("a"), tool("a")]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                glimmer.schemas(bad)

    def test_history_round_trip(self):
        generated = glimmer.parse_call("save", self.msg, self.spec)
        history = [{"role": "assistant", "tool_calls": [generated]},
                   {"role": "tool", "tool_call_id": generated["id"], "content": "ok"}]
        clean = glimmer.prepare(history)
        self.assertEqual(clean[-1]["name"], "save")
        self.assertNotIn("name", history[-1])
        self.assertIsInstance(generated["function"]["arguments"], str)
        self.assertEqual(clean[0]["tool_calls"][0]["function"]["arguments"]["count"], 4)
        self.assertEqual(glimmer.prepare([{"role": "tool", "name": "save", "content": "ok"}])[0]["name"], "save")
        history[1]["name"] = "save"
        self.assertEqual(glimmer.prepare(history), clean)
        history[1]["name"] = "other"
        with self.assertRaises(ValueError):
            glimmer.prepare(history)
        with self.assertRaises(ValueError):
            glimmer.prepare([history[0], history[0]])

    def test_malformed_history(self):
        for message in ({"role": "unknown"}, {"role": "tool", "tool_call_id": "missing"},
                        {"role": "tool", "name": "save", "tool_call_id": "missing"},
                        {"role": "assistant", "tool_calls": [{"function": {"name": "save", "arguments": "[]"}}]}):
            with self.subTest(message=message), self.assertRaises(ValueError):
                glimmer.prepare([message])


def image_part(url):
    return {"role": "user", "content": [{"type": "image_url", "image_url": url}]}


class Images(unittest.TestCase):
    def test_no_remote_or_filesystem_access(self):
        for uri in ("file:///tmp/picture", "http://localhost/photo", "/tmp/example.png",
                    "data:image/svg+xml;base64,QQ==", None):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                vision.extract([image_part(uri)], True)
        with self.assertRaises(ValueError):
            vision.extract([image_part("data:image/png;base64,QQ==")], False)
        self.assertEqual(vision.extract([{"content": [{"type": "text", "text": "ok"}]}], False), [])

    def test_inline_pixel_identity(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is optional on the portable profile")

        def inline(size, rgb):
            buffer = io.BytesIO()
            Image.new("RGB", size, rgb).save(buffer, "PNG")
            return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()

        a = inline((1, 2), (3, 1, 4))
        b = inline((2, 1), (3, 1, 4))
        c = inline((1, 2), (3, 1, 5))
        imgs = vision.extract([image_part(a), image_part({"url": a}), image_part(b), image_part(c)], True)
        self.assertEqual(imgs[0].key, imgs[1].key)
        self.assertEqual(imgs[0].pixels, imgs[2].pixels)
        self.assertEqual(len({i.key for i in imgs}), 3)
        with self.assertRaises(ValueError):
            vision.extract([image_part(a)] * 9, True)
        for bad in ("VGVzdA==", "??"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                vision.extract([image_part("data:image/png;base64," + bad)], True)

    def test_placeholder_count_and_image_range(self):
        runtime = SimpleNamespace(h=1, lib=Mock())
        tok = SimpleNamespace(token_to_id={"<|patch|>": 7, "<|image_start|>": 8, "<|image_end|>": 9}.get)
        pictures = [vision.Image(1, 1, b"rgb", b"a" * 32)]
        with self.assertRaises(ValueError):
            vision.expand(runtime, tok, [7, 7], pictures)
        for n in (0, 1025):
            runtime.lib.qe_vision_tokens.return_value = n
            with self.assertRaises(ValueError):
                vision.expand(runtime, tok, [7], pictures)
        runtime.lib.qe_vision_tokens.return_value = 2
        result = vision.expand(runtime, tok, [3, 7, 4], pictures)
        self.assertEqual(result[:2] + result[-2:], [3, 8, 9, 4])
        self.assertTrue(all(1 << 30 <= t < 1 << 31 for t in result[2:4]))
        self.assertEqual(result, vision.expand(runtime, tok, [3, 7, 4], pictures))

    def test_join_releases_held_vision_jobs(self):
        pictures = [vision.Image(1, 1, b"rgb", key * 32) for key in (b"a", b"b")]
        for jobs, expected in [([3, 5, 8], [3, 5]), ([3, -1], [3]), ([3, 5, -1], [3, 5])]:
            runtime = SimpleNamespace(h=7, lib=Mock())
            runtime.lib.qe_vision_submit.side_effect = jobs
            if jobs[-1] < 0:
                with self.assertRaises(RuntimeError):
                    vision.submit(runtime, pictures)
            else:
                self.assertEqual(vision.submit(runtime, pictures), jobs[-1])
            self.assertEqual(runtime.lib.qe_vision_release.call_args_list, [call(7, j) for j in expected])
        single = SimpleNamespace(h=7, lib=Mock())
        single.lib.qe_vision_submit.return_value = 12
        self.assertEqual(vision.submit(single, pictures[:1]), 12)
        single.lib.qe_vision_release.assert_not_called()


class Transport(unittest.TestCase):
    def setUp(self):
        self.session = Mock(plan=SimpleNamespace(context=4096))
        self.session.describe.return_value = {"model": MODEL, "status": "ok"}
        self.log = self.enterContext(redirect_stderr(io.StringIO()))
        self.http = self.enterContext(server.Server(self.session, 0))
        thread = threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)

    def request(self, method="POST", path="/v1/chat/completions", body=b'{"stream":true}', **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        try:
            conn.request(method, path, body=body, headers={"Content-Type": "application/json", **headers})
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def test_discovery_and_boundary(self):
        self.assertEqual(json.loads(self.request("GET", "/health")[1])["status"], "ok")
        listing = json.loads(self.request("GET", "/v1/models")[1])
        self.assertEqual(listing["data"][0]["max_model_len"], 4096)
        self.assertEqual(self.request("GET", "/unavailable")[0], 404)
        self.assertEqual(self.request(Host="untrusted.invalid")[0], 403)
        self.assertEqual(self.request(Origin="https://untrusted.invalid")[0], 403)
        self.assertEqual(self.request(**{"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(self.request(body=b"[]")[0], 400)
        self.assertEqual(self.request(body=b"{")[0], 400)
        self.session.run.assert_not_called()

    def test_sse_closure(self):
        closed = []
        def reply(_):
            try:
                yield {"choices": []}
            finally:
                closed.append(True)
        self.session.run.side_effect = reply
        status, raw = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(raw, b'data: {"choices":[]}\n\ndata: [DONE]\n\n')
        self.assertEqual(closed, [True])

    def test_native_progress_requires_header_and_stream_and_preserves_accounting(self):
        # Exercise the real SSE, native session and ATEM parser with a CPU token source.
        fmt = object.__new__(glimmer.Glimmer)
        fmt.markers = {101:"message", 103:"eot"}
        pieces = {1:"assistant to=save", 2:invoke(("content","hidden"))}
        fmt.tok = SimpleNamespace(decode=lambda ids, **_: "".join(pieces[t] for t in ids))
        fmt.encode = lambda body: [4,5]
        backend = Mock(fingerprint="test",cfg=SimpleNamespace(vision=False,model=None))
        backend.generate.side_effect = lambda *a,**kw: (t for t in (1,101,2,103))
        backend.last = dict(finish="stop",prompt=2,completion=4,reused=0,first_s=.1,elapsed_s=.2,
                            drafted=3,accepted=1)
        with patch.object(session,"Glimmer",return_value=fmt):
            native = session.Session(backend,SimpleNamespace(backend="native",context=128))
        self.http.session = native
        body = dict(model=MODEL,messages=[dict(role="user",content="go")],tools=[tool()])
        for header in ("1", "0", None):
            headers = {"X-Zarya-Progress":header} if header else {}
            status, raw = self.request(body=json.dumps(dict(body,stream=True)), **headers)
            self.assertEqual(status,200)
            self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))
            chunks = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith(b"data: {")]
            choices = [item["choices"][0] for item in chunks[:-1]]
            updates = [c["delta"] for c in choices if "tool_progress" in c["delta"]]
            self.assertEqual(updates, [{"tool_progress":dict(name="save",index=0,tokens=3,draft_tokens=1)}]
                             if header == "1" else [])
            self.assertEqual(choices[-1]["finish_reason"],"tool_calls")
            self.assertEqual(len(choices[-2]["delta"]["tool_calls"]),1)
            self.assertEqual(chunks[-1]["usage"]["completion_tokens"],4)
            self.assertEqual(native.stats[-1]["completion"],4)
            self.assertEqual(native.prefix.previous,(4,5,1,101,2,103))
        status, raw = self.request(body=json.dumps(body), **{"X-Zarya-Progress":"1"})
        self.assertEqual(status,200)
        self.assertNotIn(b"tool_progress",raw)
        self.assertEqual(len(json.loads(raw)["choices"][0]["message"]["tool_calls"]),1)
        backend.formatter = fmt
        backend.token_backend = True
        self.http.session = session.Session(backend, SimpleNamespace(backend="hybrid",context=128))
        status, raw = self.request(body=json.dumps(dict(body,stream=True)), **{"X-Zarya-Progress":"1"})
        self.assertEqual(status, 200)
        self.assertIn(b'"tool_progress"', raw)

    def test_stream_failure_not_completed_or_reflected(self):
        def broken(_):
            yield {"choices": []}
            raise RuntimeError("secret details")
        self.session.run.side_effect = broken
        status, raw = self.request()
        self.assertEqual(status, 200)
        self.assertIn(b'"error"', raw)
        self.assertNotIn(b"[DONE]", raw)
        self.assertNotIn(b"secret", raw)
        self.assertNotIn("secret", self.log.getvalue())

    def test_connection_loss_invalidates_session(self):
        closed = []
        def disconnected(_):
            try:
                yield {"choices": []}
                raise ConnectionResetError("dropped")
            finally:
                closed.append(True)
        self.session.run.side_effect = disconnected
        status, raw = self.request()
        self.assertEqual(status, 200)
        self.assertNotIn(b"[DONE]", raw)
        self.assertEqual(closed, [True])
        self.session.reset.assert_called_once_with()

    def test_error_codes_before_first_chunk(self):
        for exc, expected in ((ValueError("secret"), 400), (RuntimeError("secret"), 500)):
            self.session.complete.side_effect = exc
            status, body = self.request(body=b"{}")
            self.assertEqual(status, expected)
            self.assertNotIn(b"secret", body)


if __name__ == "__main__":
    unittest.main()
