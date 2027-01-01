# Shared Blood modules

The standalone clients share the argument parser, response decoder, event encoder,
context accounting, editor logic and project checks in this directory. Build the
[Windows client](../native/README.md) or the [Linux and Apple Silicon client](../posix/README.md).
Each uses its platform host and static LuaJIT. The [document reader](../../reader/blood/README.md)
uses Blood. The inference engine runs separately.

The [Rust reference tree](https://github.com/jenissimo/zarya-local/tree/b126132da895cd5099b636d1fe01f167d1380665) keeps historical hybrid builds for controlled comparisons. Install a reference executable in a separate directory.

### When to compare releases

The final comparison is deferred until the full agent can run from a clean build
without Cargo, rustc, the Rust session archive or a prebuilt Rust reader. A single
executable alone is insufficient because it can contain statically linked Rust.
Keep LuaJIT and the CUDA engine. Verify protected tool execution, permissions,
recovery, private sessions, resume, the reader and interactive controls before
running a release comparison. Until then, rely on correctness and isolation tests.

The [optional profiler](../test/blood_profile.py) lives outside normal builds and
checks. Its fixed scenario exercises seven real tool calls on synthetic JSONL data
with a scripted local responder. Both clients run the same trusted `bjq.exe`
with a literal argument list and write the result through the file tool.
With `--live URL --spec`, both clients receive the same read-only specification
fixture and write the same report under an already running loopback model.
The profiler requires a successful direct `bjq` invocation on the input with
correct counts on stdout, a matching `write`, then a successful `read` of the
saved report. In spec mode the complete specification must be read before
the count. Only outer calls and a successful outer end qualify. The report
keeps profiles with different validation rules separate. Timings cover pairs
where both clients passed, so check the failure counts alongside them.
The model chooses the exact sequence of calls and token counts. Retain failed attempts, alternate run order, exclude
the first pair as warm-up and check the input bytes and independently counted
output. Keep the tool directory and model settings common to both clients.
Use a shared trusted Lua resource tree to isolate client changes when both
versions support the same plug-in API. Also check each release's own defaults.

The [offline viewer](../test/blood_report.py) reads local profiles of the same
client pair. The Windows counters refer to the main process. Descendant memory
is sampled and can miss short jobs. IO counts include pipes and sockets. GPU
samples cover the device, server memory covers only the supplied processes.
Use the counters-only control to detect interference from sampling. The viewer
embeds input metadata, so only process trusted local logs.
