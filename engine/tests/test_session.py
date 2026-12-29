# SPDX-License-Identifier: Apache-2.0
"""Exercise cache ownership, cancellation and metering on CPU without model files."""
from contextlib import contextmanager
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ze import MODEL, session


def request(**kw):
    return dict({"model": MODEL, "messages": [{"role": "user", "content": "ok"}]}, **kw)


def plan(backend):
    return SimpleNamespace(backend=backend, context=4096, target="IQ3_XXS",
                           draft=None if backend=="metal" else "L3", reasons=[])


class Native:
    def __init__(self):
        self.cfg = SimpleNamespace(vision=True, vector=True, model=None)
        self.fingerprint = "model-A"
        self.reused = self.resets = self.closed = 0
        self.scales = []
        self.reply = [7, 8]

    def reset(self):
        self.resets += 1

    def steer(self, value):
        self.scales.append(value)

    def generate(self, ids, limit, **kwargs):
        self.limit = limit
        self.last = dict(prompt=len(ids), completion=len(self.reply), reused=self.reused, finish="stop",
                         elapsed_s=0.25, first_s=0.125, drafted=4, accepted=1)
        try:
            yield from self.reply
        finally:
            self.closed += 1


class Formatter:
    tok = None

    def __init__(self):
        self.prompt = [1, 2, 3]
        self.content = {"content": "x"}

    def encode(self, body):
        self.effort = body["reasoning_effort"]
        return self.prompt.copy()

    def events(self, record, spec, *, progress=False):
        for _ in record:
            yield self.content


class DirectMetal(Native):
    token_backend = True

    def __init__(self):
        super().__init__()
        self.cfg = SimpleNamespace(vision=False, vector=False)
        self.formatter = Formatter()

    def steer(self, value):
        if value:
            raise ValueError("Steering is unavailable on Metal")


class Portable:
    def __init__(self):
        self.calls, self.resets, self.closed, self.status = [], 0, 0, 200
        self.cached, self.done = 0, True

    def reset(self):
        self.resets += 1

    def tokenize(self, payload):
        return [1, 2, 3, 4]

    @contextmanager
    def request(self, payload, *, cache_prompt):
        self.calls.append(cache_prompt)
        data = json.dumps({"choices": [{"index": 0, "finish_reason": "stop"}],
                           "usage": {"prompt_tokens": 4, "completion_tokens": 1,
                                     "prompt_tokens_details": {"cached_tokens": self.cached}}}).encode()
        if payload.get("stream"):
            data = b"data: " + data + b"\n\n"
            if self.done:
                data += b"data: [DONE]\n\n"
        with io.BytesIO(data) as response:
            response.status = self.status
            try:
                yield response
            finally:
                self.closed += 1


class Sessions(unittest.TestCase):
    def setUp(self):
        self.engine, self.fmt = Native(), Formatter()
        with patch.object(session, "Glimmer", return_value=self.fmt):
            self.s = session.Session(self.engine, plan("native"))

    def test_normalize_and_context(self):
        self.assertEqual(session.normalize(request())["reasoning_effort"], "xhigh")
        with patch.object(session.secrets, "randbits", side_effect=[12, 34]):
            self.assertEqual(session.normalize(request())["seed"], 12)
            self.assertEqual(session.normalize(request(seed=0))["seed"], 0)
            self.assertEqual(session.normalize(request())["seed"], 34)
        for value in ({"n": True}, {"n": 1.0}, {"n": 2}, {"stream": 1}, {"seed": False},
                      {"unsupported": 1}, {"user": []}, {"messages": [1]}, {"messages": []},
                      {"temperature": float("nan")}, {"steering_scale": float("inf")},
                      {"max_tokens": False}, {"max_completion_tokens": -1}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                list(self.s.run(request(**value)))
        self.fmt.prompt = [1] * self.s.plan.context
        with self.assertRaises(ValueError):
            self.s.complete(request())
        self.assertFalse(self.s.stats)
        self.fmt.prompt = [1] * (self.s.plan.context - 2)
        self.s.complete(request(max_tokens=500))
        self.assertEqual(self.engine.limit, 2)

    def test_failed_reset_cannot_authorize_an_old_scope(self):
        prefix = session.Prefix()
        prefix.end(("A",), [1, 2], True)
        with self.assertRaises(RuntimeError):
            prefix.begin(("B",), [1, 2], True, Mock(side_effect=RuntimeError("failed")))
        reset = Mock()
        self.assertEqual(prefix.begin(("A",), [1, 2], True, reset), 0)
        reset.assert_called_once()

    def test_exact_ids_include_reply_and_stop_at_first_difference(self):
        reply = self.s.complete(request())
        self.assertEqual(reply["choices"][0]["message"], {"role": "assistant", "content": "xx"})
        self.assertEqual(reply["usage"]["total_tokens"], 5)
        self.assertEqual(self.fmt.effort, "xhigh")
        self.fmt.prompt += [7, 8, 4]
        self.engine.reused = 5
        reply = self.s.complete(request())
        self.assertEqual(reply["timings"]["cache_n"], 5)
        self.assertEqual(reply["timings"]["prompt_n"], 1)
        self.assertEqual(reply["usage"]["prompt_tokens_details"]["cached_tokens"], 5)
        self.assertEqual(reply["timings"]["draft_n_accepted"], 1)
        self.fmt.prompt = [1, 2, 6, 7, 8, 4]
        self.engine.reused = 2
        self.s.complete(request())
        self.assertEqual([r["prefix_match"] for r in self.s.stats], [0, 5, 2])
        self.assertEqual(self.engine.resets, 1)
        self.assertEqual(self.s.describe()["requests"], 3)

    def test_tools_are_aggregated_without_chunk_indices(self):
        self.engine.reply = [7]
        self.fmt.content = {"tool_calls": [{"index": 0, "id": "call", "type": "function",
                                           "function": {"name": "read", "arguments": "{}"}}]}
        reply = self.s.complete(request(tools=[{"type": "function", "function": {"name": "read"}}]))
        choice = reply["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertNotIn("index", choice["message"]["tool_calls"][0])

    def test_user_vector_fingerprint_and_media_require_cold_start(self):
        self.s.complete(request())
        self.s.complete(request(user="team"))
        self.s.complete(request(user="team", steering_scale=1.5))
        self.engine.fingerprint = "model-B"
        self.s.complete(request(user="team", steering_scale=1.5))
        self.assertEqual(self.engine.resets, 4)
        self.assertEqual(self.engine.scales, [0, 0, 1.5, 1.5])
        with patch.object(session, "expand", side_effect=lambda engine, tok, ids, imgs: ids):
            for key in (b"a", b"a", b"b"):
                with patch.object(session, "extract", return_value=[SimpleNamespace(key=key)]):
                    self.s.complete(request(user="team", steering_scale=1.5))
        self.assertEqual(self.engine.resets, 6)
        self.assertEqual([r["prefix_match"] for r in self.s.stats], [0, 0, 0, 0, 0, 3, 0])

    def test_opt_out_and_explicit_reset(self):
        for flag in (True, False, False, True):
            self.s.complete(request(cache_prompt=flag))
        self.assertEqual(self.engine.resets, 4)
        self.assertEqual([r["prefix_match"] for r in self.s.stats], [0] * 4)
        self.s.reset()
        self.assertEqual(self.engine.resets, 5)
        self.assertEqual(self.s.prefix.previous, ())

    def test_cancelled_stream_closes_native_without_committing(self):
        stream = self.s.run(request(stream=True))
        next(stream)
        next(stream)
        stream.close()
        self.assertEqual(self.engine.closed, 1)
        self.assertEqual(self.s.stats, [])
        self.s.complete(request())
        self.assertEqual(self.s.stats[0]["prefix_match"], 0)
        self.assertGreaterEqual(self.engine.resets, 2)

    def test_unexpected_reuse_cannot_emit_content_or_commit(self):
        self.engine.reused = 1
        seen = []
        with self.assertRaises(RuntimeError):
            for chunk in self.s.run(request(stream=True)):
                for choice in chunk["choices"]:
                    seen.extend(set(choice["delta"]) - {"role"})
        self.assertEqual(seen, [])
        self.assertEqual(self.engine.closed, 1)
        self.assertEqual(self.s.stats, [])
        self.engine.reused = 0
        self.s.complete(request())
        self.assertGreaterEqual(self.engine.resets, 2)


class PortableSessions(unittest.TestCase):
    def setUp(self):
        self.backend = Portable()
        self.s = session.Session(self.backend, plan("metal"))

    def test_portable_scope_and_metering(self):
        self.assertFalse(self.s.describe()["capabilities"]["images"])
        self.s.complete(request())
        self.backend.cached = 3
        chunks = list(self.s.run(request(stream=True)))
        self.assertEqual(len(chunks), 1)
        self.assertEqual(self.s.stats[-1]["reused"], 3)
        self.backend.cached = 0
        self.s.complete(request(cache_prompt=False))
        self.s.complete(request(user="other"))
        self.assertEqual(self.backend.calls, [True, True, False, True])
        self.assertEqual(self.backend.resets, 3)
        with self.assertRaises(ValueError):
            self.s.complete(request(steering_scale=1))

    def test_cold_start_requires_zero_cached_tokens(self):
        self.backend.cached = 1
        for opts in ({"cache_prompt": False}, {"user": "different", "stream": True}):
            with self.subTest(opts=opts), self.assertRaises(RuntimeError):
                list(self.s.run(request(**opts)))
        self.assertEqual(self.s.stats, [])
        self.assertEqual(self.backend.closed, 2)

    def test_missing_done_and_http_errors_do_not_commit(self):
        self.backend.done = False
        with self.assertRaises(RuntimeError):
            list(self.s.run(request(stream=True)))
        self.backend.status = 400
        with self.assertRaises(ValueError):
            self.s.complete(request())
        self.assertEqual(self.s.stats, [])
        self.assertEqual(self.backend.closed, 2)
        self.assertGreaterEqual(self.backend.resets, 2)

    def test_abort_forces_fresh_request(self):
        stream = self.s.run(request(stream=True))
        next(stream)
        stream.close()
        self.assertEqual(self.backend.closed, 1)
        self.assertEqual(self.s.stats, [])
        self.s.complete(request())
        self.assertGreaterEqual(self.backend.resets, 2)


class DirectMetalSessions(unittest.TestCase):
    def test_embedded_backend_uses_token_protocol_without_native_paths(self):
        backend = DirectMetal()
        active = session.Session(backend, plan("metal"))
        answer = active.complete(request())
        self.assertTrue(active.token_backend)
        self.assertEqual(answer["choices"][0]["message"]["content"], "xx")
        self.assertEqual(answer["usage"]["completion_tokens"], 2)
        self.assertEqual(active.identity, "model-A")
        self.assertEqual(active.describe()["capabilities"],
                         {"images": False, "steering": False, "dflash2": False,
                          "tools": True, "video": False})
        with self.assertRaises(ValueError):
            active.complete(request(steering_scale=1))


if __name__ == "__main__":
    unittest.main()
