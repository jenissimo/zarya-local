# SPDX-License-Identifier: Apache-2.0
"""Stream the pinned LayerFit TCQ2 text model through bounded Metal passes.

The STQ PAIR1 layout and constants are from Sushi (MIT, see THIRD_PARTY.md).
The input and output tables use separate affine 3-bit quantization.
"""
from __future__ import annotations

from functools import cache
import json

from . import apple_split, plan, tcq_simd

GROUP = plan.TCQ_GROUP
WIDTH = 6656
VOCAB = 202048
LAYERS = plan.TCQ_LAYERS

# A SIMD group handles 16 output channels for one partition of K.
# Each lane owns four PAIR1 pairs. At two bits per weight there are
# two lanes per 32-bit word, with state carried from the previous word.
# Reuse these eight weights across ROWS inputs before advancing the tile.
_PROJECT = """
    const uint lane = thread_index_in_simdgroup;
    const uint tile = threadgroup_position_in_grid.x;
    const uint split = threadgroup_position_in_grid.y;
    const uint first = threadgroup_position_in_grid.z * ROWS;
    const uint base = tile / 2 * IT * 32 + tile % 2 * 16;
    const uint col = tile * 16 + lane / 4;
    const uint pos = (lane & 3) * 2;
    float2 acc[ROWS];
    for (uint j = 0; j < ROWS; ++j) acc[j] = 0;
    for (uint k = split * (IT / PARTS); k < (split + 1) * (IT / PARTS); ++k) {
        const uint at = base + k * 32;
        const uint hi = code[at + ((lane / 2 + 15) & 15)];
        const uint lo = code[at + lane / 2];
        const uint bits = (lane & 1) ? lo : (hi << 16) | (lo >> 16);
        const uint4 pair = ((uint4(bits) >> uint4(12, 8, 4, 0)) & 65535u) * 0x3B22BE15u;
        const uint4 mix = (pair << 3u) | (pair >> 29u);
        const half4 a = as_type<half4>(pair.xy & 0x8ED78C13u);
        const half4 b = as_type<half4>(mix.xy & 0x8ECE8C03u);
        const half4 c = as_type<half4>(pair.zw & 0x8ED78C13u);
        const half4 d = as_type<half4>(mix.zw & 0x8ECE8C03u);
        const float2 p0 = float2(a.x + a.y, b.x + b.y);
        const float2 p1 = float2(a.z + a.w, b.z + b.w);
        const float2 p2 = float2(c.x + c.y, d.x + d.y);
        const float2 p3 = float2(c.z + c.w, d.z + d.w);
        for (uint j = 0; j < ROWS; ++j) {
            const uint r = (first + j) * IT * 16 + 16 * k + pos;
            const float2 x0 = float2(input_x[r], input_x[r + 1]);
            const float2 x1 = float2(input_x[r + 8], input_x[r + 9]);
            acc[j] += float2(dot(x0, p0) + dot(x1, p1), dot(x0, p2) + dot(x1, p3));
        }
    }
    for (uint j = 0; j < ROWS; ++j) {
        const float2 sum = quad_sum(acc[j]) * 4096.0f;
        if ((lane & 3) == 0) {
            const uint dst = OUT * (split * NROWS + first + j) + col;
            partials[dst] = sum.x;
            partials[dst + 8] = sum.y;
        }
    }
"""


@cache
def _kernel():
    import mlx.core as mx
    return mx.fast.metal_kernel(name="ze_pair1_2bit", input_names=["code", "input_x"],
                                output_names=["partials"], source=_PROJECT)


def _rotate(mx, x):
    return mx.hadamard_transform(x.reshape(x.shape[0], -1, 128)).reshape(x.shape)


def project(mx, x, code, suh, svh):
    """Compute an STQ projection, with no dense expansion of the weights."""
    groups, it, pairs, words = code.shape
    width = it * 16
    out = groups * 32
    if ((pairs, words) != (2, 16) or it % 16 or out % 128 or x.shape[-1] != width
            or code.dtype != mx.uint32 or suh.shape != (width,) or svh.shape != (out,)):
        raise ValueError("Unexpected TCQ2 projection layout")
    values = x.reshape(-1, width)
    n = values.shape[0]
    if not 1 <= n <= 128:
        raise ValueError("TCQ2 requires 1 to 128 input rows")
    group = min(8, n)
    aligned = (n + group - 1) // group * group
    if aligned != n:
        values = mx.pad(values, [(0, aligned - n), (0, 0)])
    parts = 16 if n < 9 or out < 4096 else 4
    rotated = _rotate(mx, values.astype(mx.float32) * suh)
    partials = _kernel()(
        inputs=[code, rotated],
        template=[("ROWS", group), ("NROWS", aligned), ("IT", it), ("OUT", out), ("PARTS", parts)],
        grid=(32 * (out // 16), parts, aligned // group), threadgroup=(32, 1, 1),
        output_shapes=[(parts, aligned, out)], output_dtypes=[mx.float32],
    )[0]
    y = _rotate(mx, mx.sum(partials, axis=0)[:n]) * svh
    return y.astype(x.dtype).reshape(*x.shape[:-1], out)


def _tokenizer(directory):
    from transformers import PreTrainedTokenizerFast
    from gmlx._vendor.mlx_lm.tokenizer_utils import TokenizerWrapper

    config = json.loads((directory / "tokenizer_config.json").read_text(encoding="utf8"))
    template = (directory / "chat_template.jinja").read_text(encoding="utf8")
    # Read the data file directly. No remote model code or automatic
    # tokenizer class resolution is required.
    raw = PreTrainedTokenizerFast(
        tokenizer_file=str(directory / "tokenizer.json"), chat_template=template,
        bos_token=config["bos_token"], eos_token=config["eos_token"], pad_token=config["pad_token"],
        model_max_length=config["model_max_length"],
    )
    if (raw.bos_token_id != 200000 or raw.eos_token_id != 200001
            or raw.convert_tokens_to_ids("<|eot|>") != 200008):
        raise ValueError("Unexpected TCQ2 token IDs")
    return TokenizerWrapper(raw, eos_token_ids=[200001, 200008])


def _packed_size(named, prefix):
    return sum(a.nbytes for name, a in named.items() if name.startswith(prefix))


def check_budget(tensors):
    """Account for one projection head, all small scales and one group of codes."""
    if sum(a.nbytes for a in tensors.values()) != plan.TCQ_TENSOR_BYTES:
        raise ValueError("Incorrect TCQ2 tensor inventory")
    fixed = sum(v.nbytes for k, v in tensors.items()
                if not k.endswith(".trellis") and not k.startswith("language_model.model.embed_tokens."))
    codes = {k: v for k, v in tensors.items() if k.endswith(".trellis")}
    if len(codes) != LAYERS * 8:
        raise ValueError("Missing TCQ2 projection")
    sizes = [_packed_size(codes, f"language_model.model.layers.{i}.") for i in range(LAYERS)]
    if min(sizes) <= 0 or sum(sizes) != sum(v.nbytes for v in codes.values()):
        raise ValueError("Unexpected TCQ2 layer inventory")
    peak = fixed + max(sum(sizes[i:i + GROUP]) for i in range(0, LAYERS, GROUP))
    if peak > plan.TCQ_GPU_WEIGHTS_MIB * plan.MIB:
        raise ValueError("TCQ2 weight copies exceed the plan")
    return peak


def cache_layers(mx, tensors, resident, limit, guard, selected):
    """Copy a bounded prefix once, after admission and static weight allocation.

    The read-only file pages for cached codes are no longer accessed during
    inference. Keep them reclaimable, without aliasing a file as a Metal buffer.
    Reserve space for scratch, KV, a streamed layer and allocator slack.
    """
    if mx.default_device() != mx.cpu or resident or not 0 <= limit <= LAYERS:
        raise ValueError("Invalid TCQ2 layer cache")
    mib = plan.MIB
    floor = (selected.scratch_mib + selected.kv_mib + plan.APPLE_COPY_RESERVE_MIB) * mib
    with mx.stream(mx.gpu):
        limits = mx.device_info()
    recommended = limits["max_recommended_working_set_size"]
    # A large file cache can make inactive pages look available during
    # staging. Bound packed buffers independently of that estimate.
    ceiling = min(limits["memory_size"] // 5, selected.tcq_weight_limit_mib * mib)
    fixed = check_budget(tensors) + (plan.MLX4_GPU_WEIGHTS_MIB * mib if selected.draft else 0)
    packed = fixed + 128 * mib  # allow staging while one layer is running
    remaining = 0
    count = 0
    for index in range(limit):
        guard.check()
        if index % 4 == 0:
            remaining = plan._apple_available(plan.output("/usr/bin/vm_stat")) * mib
        prefix = f"language_model.model.layers.{index}."
        keys = [k for k in tensors if k.startswith(prefix) and k.endswith(".trellis")]
        size = sum(tensors[k].nbytes for k in keys)
        if len(keys) != 8 or not 0 < size <= 128 * mib:
            raise ValueError("Invalid TCQ2 layer byte count")
        # Always leave room for one more in-flight layer. The optional cache
        # may shrink to zero. Never relax the admission test for the model.
        reserve = floor + 256 * mib
        live = mx.get_active_memory() + mx.get_cache_memory()
        if (remaining < size + reserve or live + size + reserve > recommended
                or packed + size > ceiling):
            break
        for key in keys:
            resident[key] = mx.array(tensors[key])
        mx.eval([resident[k] for k in keys])
        remaining -= size
        packed += size
        count += 1
        guard.check()
    return count


def _projection_type(mx, tensors, resident, *, matrix=False):
    import mlx.nn as nn

    class Trellis(nn.Module):
        def __init__(self, name):
            super().__init__()
            self.name = name
            self.suh = mx.array(tensors[name + ".suh"])
            self.svh = mx.array(tensors[name + ".svh"])

        def __call__(self, x):
            if mx.default_device() != mx.gpu:
                raise RuntimeError("TCQ2 decoder ran outside its Metal stream")
            # Mapped and resident projections must never fall back to copying.
            key = self.name + ".trellis"
            code = resident.get(key)
            if code is None:
                if len(resident) == LAYERS * 8:
                    raise RuntimeError("Missing resident TCQ2 projection")
                code = mx.array(tensors[key])
            rows = x.size // x.shape[-1]
            if matrix and 8 <= rows <= tcq_simd.MATRIX_ROWS:
                return tcq_simd.project(mx, x, code, self.suh, self.svh, matrix=True)
            fn = tcq_simd.project if rows <= tcq_simd.MAX_ROWS else project
            return fn(mx, x, code, self.suh, self.svh)

    return Trellis


def _configure_layer(mx, layer, index, tensors, args, projection):
    import mlx.nn as nn

    prefix = f"language_model.model.layers.{index}."
    for field in ("input_layernorm", "post_attention_layernorm",
                  "pre_feedforward_layernorm", "post_feedforward_layernorm"):
        getattr(layer, field).weight = (1 + mx.array(
            tensors[prefix + field + ".weight"]).view(mx.bfloat16).astype(mx.float16))
    attn = layer.self_attn
    attn.q_norm.weight = mx.full((args.head_dim,), 3.87, dtype=mx.float16)
    attn.k_norm.weight = mx.ones((args.head_dim,), dtype=mx.float16)
    # HF uses rotate_half. Only the GGUF conversion interleaves Q/K.
    if layer.use_sliding:
        attn.rope = nn.RoPE(args.head_dim, traditional=False, base=args.rope_theta)
    for key in ("q_proj", "k_proj", "v_proj", "gate_proj", "o_proj"):
        setattr(attn, key, projection(prefix + "self_attn." + key))
    for key in ("gate_proj", "up_proj", "down_proj"):
        setattr(layer.mlp, key, projection(prefix + "mlp." + key))


def load(mx, directory, tensors, resident, *, matrix=False):
    """Build gmlx's Glimmer with native HF rotation and centered layer norms."""
    import mlx.nn as nn
    import numpy as np
    from gmlx.models.muse_glimmer.model import Model, ModelArgs

    if mx.default_device() != mx.cpu:
        raise RuntimeError("TCQ2 requires the CPU stream outside the decoder")
    check_budget(tensors)
    apple_split.check_pressure()
    tokenizer = _tokenizer(directory)
    args = ModelArgs(
        model_type="muse_glimmer", hidden_size=WIDTH, intermediate_size=19968,
        num_hidden_layers=LAYERS, num_attention_heads=32, num_key_value_heads=2,
        head_dim=128, vocab_size=VOCAB, layer_types=(
            ["sliding_attention"] * 3 + ["full_attention"]) * (LAYERS // 4),
        max_position_embeddings=1048576, output_multiplier=0.19611613513818404,
        final_logit_softcapping=20.0,
    )

    def bf16(bits):
        return mx.array(bits).view(mx.bfloat16).astype(mx.float16)

    class RowEmbedding(nn.Module):
        def __call__(self, ids):
            if mx.default_device() != mx.cpu:
                raise RuntimeError("TCQ2 embedding lookup must run on CPU")
            indices = np.asarray(ids)
            prefix = "language_model.model.embed_tokens."
            return mx.dequantize(
                mx.array(tensors[prefix + "weight"][indices]),
                bf16(tensors[prefix + "scales"][indices]),
                bf16(tensors[prefix + "biases"][indices]), group_size=64, bits=3,
            )

    class Head(nn.Module):
        def __init__(self):
            super().__init__()
            table = tensors["language_model.lm_head.weight"]
            self.weight = table if isinstance(table, mx.array) else mx.array(table)
            self.scales = bf16(tensors["language_model.lm_head.scales"])
            self.biases = bf16(tensors["language_model.lm_head.biases"])

        def __call__(self, x):
            apple_split.check_pressure()
            with mx.stream(mx.gpu):
                logits = mx.quantized_matmul(x, self.weight, self.scales, self.biases,
                                             transpose=True, group_size=64, bits=3)
                mx.eval(logits)
                return logits

    model = Model(args)
    model.model.embed_tokens = RowEmbedding()
    model.model.norm.weight = bf16(tensors["language_model.model.norm.weight"])
    model.lm_head = Head()
    projection = _projection_type(mx, tensors, resident, matrix=matrix)
    for index, layer in enumerate(model.layers):
        _configure_layer(mx, layer, index, tensors, args, projection)
    # Check the actual parameter tree before evaluating any lazy initializers.
    # A missed replacement could otherwise allocate a dense placeholder.
    from mlx.utils import tree_flatten
    params = model.parameters()
    size = sum(value.nbytes for _, value in tree_flatten(params))
    if size > 768 * plan.MIB:
        raise ValueError("TCQ2 static weights exceed the resident allocation budget")
    model.eval()
    mx.eval(params)
    apple_split.check_pressure()
    return model, tokenizer
