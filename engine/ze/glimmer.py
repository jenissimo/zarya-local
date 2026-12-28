"""Muse Glimmer template and ATEM stream. Protocol after QEngine server/formats/
glimmer.py and template.py (MIT, licenses/QEngine.txt). Model template stays external.
Only real marker IDs can change the recipient. Values from tool arguments are data.
"""
from __future__ import annotations

from datetime import date
import html
import json
import re
import uuid

NAME = re.compile(r"[-a-zA-Z0-9_.:/]{1,128}")
RESERVED = {"user", "commentary", "self"}
INVOKE = re.compile(r'\s*<atem:function_calls>\s*<atem:invoke name="([^"]+)">\s*(.*?)\s*</atem:invoke>\s*</atem:function_calls>\s*', re.S)
PARAM = re.compile(r'<atem:parameter name="([^"]+)">(.*?)</atem:parameter>\s*', re.S)


def prepare(messages):
    names, result = {}, []
    for msg in messages:
        m = dict(msg)
        if m.get("role") not in {"system", "developer", "tool", "user", "assistant"}:
            raise ValueError("Unknown role")
        if m["role"] == "tool":
            if "tool_call_id" in m:
                known = names.get(m["tool_call_id"])
                if not known or (m.get("name") and m["name"] != known):
                    raise ValueError("Unmatched tool result")
                m["name"] = known
            if not m.get("name"):
                raise ValueError("Unmatched tool result")
        if m.get("tool_calls"):
            if m["role"] != "assistant":
                raise ValueError("Unexpected tool invocation in history")
            calls = []
            for c in m["tool_calls"]:
                func = dict(c["function"])
                args = func.get("arguments", {})
                if isinstance(args, str):
                    args = json.loads(args or "{}")
                if not isinstance(args, dict):
                    raise ValueError("Tool arguments must be objects")
                if c.get("id"):
                    if c["id"] in names:
                        raise ValueError("Duplicate tool call ID")
                    names[c["id"]] = func["name"]
                calls.append(dict(c, function=dict(func, arguments=args)))
            m["tool_calls"] = calls
        result.append(m)
    return result


def parse_call(to, text, spec):
    """Reject malformed, unknown and ambiguous calls. No scanning ordinary prose."""
    match = INVOKE.fullmatch(text)
    if not match or html.unescape(match[1]) != to or to not in spec:
        raise ValueError("Malformed or undeclared tool call")
    fields = spec[to].get("parameters", {})
    props = fields.get("properties", {})
    args, body, pos = {}, match[2], 0
    while pos < len(body):
        m = PARAM.match(body, pos)
        if not m:
            raise ValueError("Malformed ATEM parameter")
        key, value, pos = html.unescape(m[1]), m[2], m.end()
        if key in args or (key not in props and fields.get("additionalProperties") is False):
            raise ValueError("Duplicate or unknown tool argument")
        tp = props.get(key, {}).get("type", "string")
        allowed = tp if isinstance(tp,list) else [tp]
        if "string" not in allowed:
            value = json.loads(value)
            kinds = {int:("integer","number"), bool:("boolean",), float:("number",),
                     dict:("object",), list:("array",), type(None):("null",)}
            if not set(kinds.get(type(value),())).intersection(allowed):
                raise ValueError("Wrong tool argument type")
        args[key] = value
    if set(fields.get("required", [])) - args.keys():
        raise ValueError("Missing tool argument")
    return {"id": "call_" + uuid.uuid4().hex, "type": "function",
            "function": {"name": to, "arguments": json.dumps(args, ensure_ascii=False, allow_nan=False)}}


def schemas(tools):
    out = {}
    for item in tools or ():
        f = item["function"]
        name = f["name"]
        if not NAME.fullmatch(name) or name in RESERVED or name in out:
            raise ValueError("Invalid tool name")
        out[name] = f
    return out


def fail(reason):
    raise ValueError(reason)


class Glimmer:
    def __init__(self, model):
        from tokenizers import Tokenizer
        from jinja2.sandbox import ImmutableSandboxedEnvironment
        self.tok = Tokenizer.from_file(str(model / "tokenizer.json"))
        env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True,
                                          extensions=["jinja2.ext.loopcontrols"])
        env.globals["raise_exception"] = fail
        env.filters["tojson"] = lambda x, **kw: json.dumps(x, **{"ensure_ascii": False, **kw})
        source = (model / "chat_template.jinja").read_text(encoding="utf8")
        # The upstream tags request a training loss mask, unused for inference.
        source = re.sub(r"({%-?)\s*(?:end)?generation\s*(-?%})", r"\1 if true \2", source, count=1)
        source = re.sub(r"({%-?)\s*endgeneration\s*(-?%})", r"\1 endif \2", source)
        self.template = env.from_string(source)
        self.markers = {self.tok.token_to_id(f"<|{s}|>"): s
                        for s in ("start", "message", "eom", "eot", "end_of_text")}
        if self.tok.get_vocab_size() != 202048 or None in self.markers or self.markers.get(200008) != "eot":
            raise ValueError("Expected Muse Glimmer 1.5 tokenizer")

    def encode(self, body, today=None):
        messages = prepare(body["messages"])
        prompt = self.template.render(messages=messages, tools=body.get("tools") or None,
                                      current_date=today or date.today().isoformat(),
                                      reasoning_effort=body.get("reasoning_effort") or "xhigh",
                                      bos_token="<|begin_of_text|>", add_generation_prompt=True)
        return self.tok.encode(prompt, add_special_tokens=False).ids

    def events(self, stream, spec, *, progress=False):
        to, header, text, i = None, [], [], 0

        def words(value, count):
            delta = {"reasoning_content" if to == "self" else "content": value}
            if progress:
                # Cumulative output IDs, including routing markers. A single
                # decoded piece may span many tokens or a Unicode boundary.
                delta["zarya_tokens"] = count
            return delta

        for total, token in enumerate(stream, 1):
            tag = self.markers.get(token)
            if tag is None:
                if to is None:
                    header.append(token)
                    if len(header) > 160:
                        raise ValueError("Missing recipient")
                else:
                    text.append(token)
                    # Report counts only. The recipient has already been checked
                    # against the advertised tools. Wait for the message boundary
                    # and parse_call before publishing any arguments.
                    if progress and to not in RESERVED and (len(text) == 1 or len(text) % 16 == 0):
                        yield {"tool_progress": {"name": to, "index": i, "tokens": total,
                                                 "draft_tokens": len(text)}}
                    if to in RESERVED and len(text) >= 8:
                        value = self.tok.decode(text, skip_special_tokens=False)
                        if not value.endswith("\ufffd"):
                            yield words(value, total)
                            text.clear()
            elif tag == "start":
                if to is not None or header:
                    raise ValueError("Unexpected start marker")
            elif tag == "message":
                match = re.fullmatch(r"(?:assistant)?\s*to=(\S+)\s*", self.tok.decode(header))
                if to is not None or not match or match[1] not in RESERVED | spec.keys():
                    raise ValueError("Invalid recipient")
                to = match[1]
                header.clear()
            else:
                if to is None:
                    if header or tag == "eom":
                        raise ValueError("Unexpected end marker")
                    continue
                value = self.tok.decode(text, skip_special_tokens=False)
                if to in RESERVED:
                    if value:
                        yield words(value, total)
                else:
                    call = parse_call(to, value, spec)
                    yield {"tool_calls": [dict(call, index=i)]}
                    i += 1
                text.clear()
                to = None
        # Truncated calls must never be executed.
        if text and to in RESERVED:
            yield words(self.tok.decode(text, skip_special_tokens=False), total)
