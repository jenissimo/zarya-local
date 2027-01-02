"""One model and owner per process. No saved messages, audio, pixels or cross-process KV."""
import hashlib
import json
from array import array
import math
import secrets
from contextlib import closing
import time
import uuid

from . import MODEL
from .glimmer import Glimmer, schemas
from .vision import extract, expand

SAMPLING = {"temperature": 1., "top_p": .95, "top_k": 64, "min_p": 0.,
            "presence_penalty": 0., "frequency_penalty": 0., "seed": None}
EXTRA = {"model","messages","tools","stream","stream_options","reasoning_effort","max_tokens",
         "max_completion_tokens","cache_prompt","user","steering_scale","n","tool_choice","parallel_tool_calls"}


def normalize(body):
    if not isinstance(body,dict) or body.get("model") != MODEL or type(body.get("n",1))!=int or body.get("n",1)!=1:
        raise ValueError("Expected a single Zarya Glimmer completion")
    if set(body)-EXTRA-SAMPLING.keys():
        raise ValueError("Unsupported request field")
    if body.get("tool_choice","auto") != "auto" or body.get("parallel_tool_calls",True) is not True:
        raise ValueError("This engine supports automatic tool choice")
    if not isinstance(body.get("messages"),list) or not body["messages"]:
        raise ValueError("Expected messages")
    if not all(isinstance(m,dict) and isinstance(m.get("role"),str) for m in body["messages"]):
        raise ValueError("Invalid message")
    if body.get("reasoning_effort","xhigh") not in ("low","medium","high","xhigh"):
        raise ValueError("Unsupported reasoning effort")
    if any(type(body.get(k, False)) is not bool for k in ("cache_prompt","stream")):
        raise ValueError("Expected boolean option")
    if not isinstance(body.get("user",""),str):
        raise ValueError("Invalid session ID")
    if body.get("tools") is not None and not isinstance(body.get("tools"),list):
        raise ValueError("Invalid tools")
    opts = {**SAMPLING, "reasoning_effort":"xhigh", **body}
    if "seed" not in body:
        opts["seed"] = secrets.randbits(31)
    for k in (*SAMPLING.keys(),"steering_scale"):
        v = opts.get(k, 0)
        if type(v) not in (float,int) or not math.isfinite(v):
            raise ValueError("Invalid numeric option")
    if type(opts["seed"]) != int or type(opts["top_k"]) != int:
        raise ValueError("Expected integer seed and top_k")
    return opts


class Prefix:
    """Decide whether reuse may be attempted. Backends still compare actual token IDs."""
    def __init__(self):
        self.scope = None
        self.previous = ()

    def begin(self, scope, ids, enabled, reset):
        previous_scope, self.scope = self.scope, None
        if not enabled or previous_scope != scope:
            self.previous = ()
            reset()
        old = self.previous
        return next((i for i,(left,right) in enumerate(zip(old,ids)) if left != right), min(len(old),len(ids)))

    def end(self, scope, ids, enabled):
        self.scope = scope if enabled else None
        self.previous = tuple(ids) if enabled else ()


class Session:
    def __init__(self, backend, plan, *, reuse=True, formatter=None):
        self.backend, self.plan, self.reuse = backend, plan, reuse
        self.native = plan.backend=="native"
        # Direct backends yield token IDs into the same in-process Glimmer
        # protocol.  CUDA constructs its formatter from the Meta directory;
        # Apple uses the tokenizer of the selected GGUF or TCQ model.
        self.token_backend = self.native or bool(getattr(backend,"token_backend",False))
        self.fmt = ((formatter or Glimmer(backend.cfg.model)) if self.native else
                    backend.formatter if self.token_backend else None)
        self.prefix = Prefix()
        self.stats = []
        self.identity = (backend.fingerprint if self.token_backend else
                         (plan.backend,plan.target,plan.draft))

    def reset(self):
        self.prefix = Prefix()
        self.backend.reset()

    def describe(self):
        info = dict(status="ok", model=MODEL, backend=self.plan.backend, target=self.plan.target,
                    drafter=self.plan.draft, max_context=self.plan.context, reuse=self.reuse,
                    capabilities=dict(images=bool(self.token_backend and
                                                   getattr(self.backend.cfg,"vision",False)),
                                      steering=bool(self.token_backend and
                                                     getattr(self.backend.cfg,"vector",False)),
                                      dflash2=bool(self.plan.draft), tools=True, video=False),
                    fallback=list(self.plan.reasons), requests=len(self.stats))
        if self.plan.backend == "hybrid":
            info.update(self.plan.layer_placement())
        if self.plan.backend == "tcq":
            cached = getattr(self.backend, "cached_layers", 0)
            info.update(self.plan.layer_placement(cached))
            info.update(cached_layers=cached, draft_block=self.backend.cfg.draft_block)
            if self.plan.tcq_mapped:
                info["tcq_warm_embeddings"] = self.plan.tcq_warm_embeddings
        return info

    def run(self, body, *, progress=False):
        started = time.perf_counter()
        data = normalize(body)
        direct, engine = self.token_backend, self.backend
        enabled = data.pop("cache_prompt",True) and self.reuse
        user = data.pop("user","")
        scale = data.pop("steering_scale",0.)
        images = extract(data["messages"], direct and getattr(engine.cfg,"vision",False))
        scope = (self.identity, getattr(engine,"fingerprint",None), user, scale, tuple(pic.key for pic in images))
        spec = schemas(data.get("tools"))
        if direct:
            engine.steer(scale)
            ids = self.fmt.encode(data)
            if images and self.native:
                ids = expand(engine,self.fmt.tok,ids,images)
            elif images:
                from . import apple_vision
                budget = data.get("max_completion_tokens", data.get("max_tokens", 256))
                ids, images = apple_vision.expand(self.fmt.tok, ids, images, self.plan.context, budget)
                scope = (*scope, images.key)
        else:
            if scale:
                raise ValueError("Steering is unavailable on the portable profile")
            ids = engine.tokenize(data)
        n = len(ids)
        input_hash = hashlib.sha256(array("I",ids)).hexdigest()
        if not 0<n<self.plan.context:
            raise ValueError("Context exhausted")
        limit = data.pop("max_completion_tokens", data.get("max_tokens",self.plan.context-n))
        if type(limit) != int or limit <= 0:
            raise ValueError("Expected a positive token limit")
        limit = data["max_tokens"] = min(limit, self.plan.context-n)
        allow_cache = enabled and self.prefix.scope == scope
        match = self.prefix.begin(scope, ids, enabled, engine.reset)
        if direct:
            reply = []
            stream = engine.generate(ids,limit,temp=data["temperature"],top_p=data["top_p"],
                     top_k=data["top_k"],min_p=data["min_p"],seed=data["seed"],
                     presence=data["presence_penalty"],frequency=data["frequency_penalty"], images=images)
            def record():
                for token in stream:
                    if not reply and engine.last.get("reused",0)>match:
                        raise RuntimeError("Unexpected cache reuse beyond previous exchange")
                    reply.append(token)
                    yield token
            with closing(stream):
                yield from self._native(record(),spec,progress=progress and data.get("stream",False))
            st = dict(engine.last)
            if st["reused"] > match:
                # The native backend may retain older conversations. Only the last
                # exchange is eligible here; do not accept an unaccounted prefix.
                engine.reset()
                raise RuntimeError("Unexpected cache reuse beyond previous exchange")
            ids.extend(reply)
        else:
            st = {}
            def account(chunk):
                if chunk.get("usage"):
                    st.update(chunk["usage"])
                    reused=(st.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                    if reused and (not allow_cache or not 0 <= reused <= n):
                        raise RuntimeError("Unexpected portable cache reuse")
            with engine.request(data, cache_prompt=enabled) as resp:
                if resp.status != 200:
                    resp.read(2048)
                    raise ValueError("Portable backend rejected request")
                if data.get("stream"):
                    done=False
                    for line in resp:
                        if not line.startswith(b"data:"):
                            continue
                        event=line[5:].strip()
                        if event==b"[DONE]":
                            done=True
                            continue
                        chunk=json.loads(event)
                        if chunk.get("error"):
                            raise RuntimeError("Portable inference failed")
                        account(chunk)
                        yield chunk
                    if not done:
                        raise RuntimeError("Truncated portable response")
                else:
                    chunk=json.load(resp)
                    account(chunk)
                    yield chunk
            st = dict(prompt=n,completion=st.get("completion_tokens"),
                      reused=(st.get("prompt_tokens_details") or {}).get("cached_tokens"))
        self.prefix.end(scope, ids, enabled)
        # IDs or their digests never leave this process except in controlled benchmark reports.
        st.update(request_s=time.perf_counter()-started, prefix_match=match,
                  prompt_sha256=input_hash, seed=data["seed"], temperature=data["temperature"])
        self.stats.append(st)
        if len(self.stats)>2048:
            del self.stats[:1024]

    def _native(self, record, spec, *, progress=False):
        request_id = "chatcmpl-" + uuid.uuid4().hex
        common = {"id":request_id,"model":MODEL,"created":int(time.time()),"object":"chat.completion.chunk"}
        def chunk(delta, finish=None):
            return dict(common,choices=[dict(index=0, delta=delta,finish_reason=finish)])
        seen = False
        yield chunk({"role":"assistant"})
        for delta in self.fmt.events(record,spec,progress=progress):
            seen |= "tool_calls" in delta
            yield chunk(delta)
        info = self.backend.last
        finish = info["finish"]
        if seen and finish=="stop":
            finish = "tool_calls"
        yield chunk({}, finish)
        n,m,r = info["prompt"],info["completion"],info["reused"]
        yield dict(common,choices=[], usage=dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m,
                     prompt_tokens_details=dict(cached_tokens=r)),timings=dict(prompt_n=n-r,cache_n=r,
                     prompt_ms=info["first_s"]*1000, predicted_n=max(0,m-1),
                     predicted_ms=(info["elapsed_s"]-info["first_s"])*1000,
                     draft_n=info["drafted"], draft_n_accepted=info["accepted"]))

    def complete(self, body):
        if not self.token_backend:
            events=list(self.run(dict(body,stream=False)))
            return events[0]
        msg, finish = {"role":"assistant","content":""}, None
        for item in self.run(dict(body,stream=False)):
            if not item["choices"]:
                continue
            c=item["choices"][0]
            finish=c["finish_reason"] or finish
            for k,v in c["delta"].items():
                if k=="tool_calls":
                    msg.setdefault(k,[]).extend({name:part for name,part in call.items() if name!="index"} for call in v)
                elif k!="role":
                    msg[k]=msg.get(k,"")+v
        return dict(item,object="chat.completion",choices=[dict(index=0,message=msg,finish_reason=finish)])
