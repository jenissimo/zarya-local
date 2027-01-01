# Security

**Windows x64 Blood build.** The [standalone client](core/native/README.md) uses IPv4 loopback for model requests. Automatic project instructions require explicit trust. Private chat has no project tools. File tools can modify project files in normal project mode. Shell commands require an explicit sandbox choice. They get read-only project access and can write in scratch space or specifically approved output directories. Failed sandbox setup stops command access.

Zarya lets a model read files, write code and run shell commands. Use a disposable project copy, an unprivileged account and an independent backup. Isolate unfamiliar code in a container or VM with only the required files, tools and network access. A build or test can run arbitrary project code.

## What to trust

* Install from a trusted source release. Check the [source inventory](SOURCE_FILES.txt), [component notices](THIRD_PARTY.md) and provider terms before downloading optional assets. Pinned sizes and SHA-256 values check bytes against the manifest you trust. A binary executable, DLL, Python environment or compiler can run code with your account permissions. Keep the checkout, package cache and any custom runtime paths out of the agent's project and away from untrusted writers.
* [Zarya Engine](engine/README.md) binds its public API to IPv4 loopback for one trusted local session. Local processes can submit requests without authenticating. Keep it off shared hosts, port forwards and public proxies. A model identifier, health check or free port alone cannot establish who owns a server. Stop the process when finished. Review local logs before sharing diagnostics.

The [POSIX Blood client](core/posix/README.md) uses a loopback HTTP server and scoped project filesystem tools. Linux provides an optional isolated build workspace and fixed filters. The macOS build offers file tools and LuaJIT profiles without a model shell. The [laptop trial](docs/LAPTOPS.md) limits its task to two fixed-path operations.

* Use a **trusted local inference server**. The client sends requests over plaintext HTTP. The client requires IPv4 loopback and uses plaintext HTTP without server authentication. Check `ZARYA_URL` and the model selection before starting. Never put credentials in the URL.
* The server can receive the task, conversation, local instructions, file content, images and command output. Server operators control forwarding, logs and caches. A local relay can also forward data.
* Review Lua extensions, agent instructions and skills before enabling them. Check `ZARYA_LUA` and the Lua directory under `ZARYA_HOME`. Keep the client and its configuration outside the project. Zarya loads `AGENTS.md` or `CLAUDE.md` from its own state directory. Project instructions require `--trust-project` or explicit consent in the Windows wizard. The client skips ancestor directories. Untrusted text in guides, files and tool results can influence the model.

## Network access

Each `fetch` grant covers anonymous HTTPS GET requests to one exact DNS name on port 443, including all paths and queries on that host. An approved URL can still disclose data or trigger a side effect. Review the full initial URL and prefer one-time grants. A redirect is checked before contact. The prompt omits long signed redirect queries. Approved responses are untrusted input. Never treat downloaded instructions as permission to execute commands, upload files or install software.

A task grant lasts until the current request finishes or stops. The optional `related_hosts` field proposes at most four additional hosts. Only the explicit group option approves the displayed set for the task. A redirect cannot expand the proposal. A refused host remains blocked for the task. Session and project options apply to the single requested host. Use `/network revoke HOST` to revoke a host in both scopes. Grants never open shell networking. Sandbox diagnostics are advisory and cannot change permissions or retry commands.

The host launches the system curl with a fixed argument list, cleared environment, configuration and proxies disabled, and one pinned IPv4 address per hop. It rejects literal IPs, local names, loopback, private and link-local addresses. VPN addresses in 198.18/15 remain supported. The downloader uses the system TLS trust store. It has no upload, arbitrary method, authentication or cookie interface. Project grants live under `ZARYA_HOME/network`. Clear them with `/network clear` before reusing an approved directory for an unrelated checkout.

On Windows, the PSEC policy requests denial of external traffic for agent commands and allows host loopback for development. Local services, including local proxies, may still be reachable. The downloader runs separately. Its grants never open network access for shell commands, package managers or installed software. If PSEC is unavailable, or you run a command yourself with `!`, this policy does not apply to that command. Use an external boundary when isolation is essential.

## Files and recovery

Windows project file tools use the active project and explicit file grants. POSIX grants apply to selected project-relative files. Trusting a project guide or resuming a conversation does not grant shell or file permissions.

Windows protected tasks can create [recovery points](docs/RECOVERY.md). POSIX replacements keep retained copies for operator review. Recovery covers project files selected by the client. Keep separate backups of other resources.

## Local data

By default `~/.zarya` contains state such as conversations, settings and saved permissions. `ZARYA_HOME` changes that location. Recovery points contain unencrypted project bytes. Logs, JSON output and temporary files can contain sensitive data. Restrict access and review retention before using real projects.

`--private` skips local conversation history and uses temporary storage for protected iterations. The Windows `/private` and `/incognito` commands open a new client with `--chat --private` after the current turn ends. Use the command alone and wait for the private indicator before sending sensitive text. The client keeps prior turns of this chat in memory, disables its trace and omits the prompt from temporary snapshot metadata. It cannot retroactively remove earlier history. Cleanup on normal exit cannot guarantee removal after a crash. Project edits, process output, external server records and other tools' logs may persist.

## Reporting a vulnerability

Use the repository's private vulnerability reporting option if the owner has enabled it. Otherwise ask the owner for a private channel without posting vulnerability details. Include the affected revision, component, operating system, isolation status, expected behavior and a minimal reproduction using invented data. Remove credentials, private paths and project content. Keep raw session logs, recovery archives and audio private.
