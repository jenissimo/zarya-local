# Third-party software and origins

This source distribution contains the Zarya client, reader, engine and launcher. The [root license](LICENSE) covers the project's Apache-2.0 code. Third-party notices and file headers remain in effect for their respective components. This checkout excludes model checkpoints, third-party inference binaries, Git distributions and compiled clients.

## Source inventory

The optional [Blood backend](core/blood/README.md) uses [Blood 0.0.26](https://github.com/anomalyco/blood/tree/v0.0.26) as an external build tool. Its generated library includes the Blood runtime. The [Anomaly MIT notice](LICENSES/Blood-MIT.txt) comes from that release and accompanies local client builds. This repository contains the Zarya sources for the library and excludes compiled Blood artifacts.

The Windows and POSIX project clients include the [Blood regular expression package](https://github.com/anomalyco/blood/tree/267e250617fca579b0df3dc651bc688c721a62e3/pkg/regex) from Anomaly, pinned to commit `267e250617fca579b0df3dc651bc688c721a62e3`. [The source copy](core/vendor/regex) contains its 47 implementation files without the upstream test suite. The build checks their content and uses a local workspace dependency with no capabilities. The [MIT notice](LICENSES/Blood-MIT.txt) applies. Its character data and property tables are copyright © 1991–2026 Unicode, Inc. and covered by the [Unicode License V3](LICENSES/Blood-Unicode-3.0.txt). Both notices accompany the client.

The optional [Windows developer build](docs/WINDOWS.md) uses the [CPython 3.14.11 embeddable package for Windows x64](https://www.python.org/downloads/release/python-31411/). The build script checks the archive against its published SHA-256 and preserves the runtime files, including `runtime/LICENSE.txt`. Review its notices before distributing a binary package. CPython and PortableGit are separate downloads and are absent from this source tree.

The [file list](SOURCE_FILES.txt) combines the client snapshot `b1a127730908cace35785be8b000aea1527ba2e6` (0.1.0-rc.2) and Zarya Engine snapshot `88eac3262cbde8ab55217fe2cef32fbe55479832` (0.1.0-rc.1) with the launcher, integration tests and documentation. The engine now lives in `engine/`. The original snapshot hashes identify the inputs to integration. Each combined release needs its own checksums.

| Component | Origin and notices |
| --- | --- |
| Client, reader and tools | The following sections document Pi, Gloss, Pele, QuickJS, Rust dependencies and other inputs. |
| Zarya Engine | Keep the [engine inventory](engine/THIRD_PARTY.md), [native origins](engine/native/ORIGINS.md) and [QEngine](engine/licenses/QEngine.txt), [Strata and ggml](engine/licenses/Strata-ggml.txt) and [ggml](engine/licenses/ggml.txt) notices. The portable adapter obtains llama.cpp separately. |

## Material included in the tree

The optional [laptop helper](docs/LAPTOPS.md) downloads [llama.cpp](https://github.com/ggml-org/llama.cpp/releases/tag/b13502), the corresponding CUDA libraries on Windows and separate model files only when explicitly requested. These external files remain subject to the terms of their respective providers and are excluded from the source package.

| Component | Origin and scope | License text |
| --- | --- | --- |
| Pi 1.10.0 | The client follows [Pi](https://github.com/earendil-works/pi/tree/v1.10.0) tool descriptions, schemas and response wording. The compatibility fixture is [tools.json](core/test/tools.json). The file tools are implemented in [Rust](core/src/tools.rs) and [Lua](core/lua/tools.lua). | [MIT, Earendil Inc.](LICENSES/Pi-MIT.txt) · [Upstream notice](https://raw.githubusercontent.com/earendil-works/pi/v1.10.0/LICENSE) |
| Wireframe | [wireframe.js](reader/page/wireframe.js) and [wireframe.css](reader/page/wireframe.css) come from [the Gloss wireframe plugin](https://github.com/HappyDogInteractive/gloss/tree/6e8103f41c37b56aa35f3c30d940615580e872e6/plugins/wireframe/lib). The reader adapts the JavaScript for localized messages. The rights holder authorized distributing these two files in Zarya under Apache-2.0. This permission is specific to these files. | [Apache-2.0](LICENSE) |
| Pele 1.13.0-ascii.1 | The [what1f ASCII fork release](https://github.com/what1f/pele/releases/tag/1.13.0-ascii.1) of [Pele](https://github.com/obsidianmd/pele) supplies the diagram renderer. Its license also credits the Lucide rotate-ccw icon. | [MIT, kepano, and ISC, Lucide Icons and Contributors](reader/vendor/pele/LICENSE) |
| QuickJS-ng 0.18.0 | The [amalgamation release](https://github.com/quickjs-ng/quickjs/releases/tag/v0.18.0) provides the C implementation and headers in [reader/vendor/quickjs](reader/vendor/quickjs). The compressed Unicode tables carry their own notice. The upstream sources mark a group of printf annotations as borrowed from [Folly](https://github.com/facebook/folly). | [QuickJS-ng MIT notices](reader/vendor/quickjs/LICENSE) · [Unicode License v3 in the amalgamation](reader/vendor/quickjs/quickjs-amalgam.c#L2550-L2588) · [Folly Apache-2.0](https://github.com/facebook/folly/blob/main/LICENSE) · [Local Apache-2.0 text](LICENSE) |
| pulldown-cmark 0.13.6 | The [crate](https://crates.io/crates/pulldown-cmark/0.13.6) supplies the Markdown parser. The local version omits the HTML writer and executable, uses a smaller entity table and has a [custom manifest](reader/vendor/pulldown-cmark/Cargo.toml). Upstream headers are retained. | [MIT, Google and contributors](reader/vendor/pulldown-cmark/LICENSE) |

The [local unicase compatibility implementation](reader/vendor/unicase/src/lib.rs) uses the Rust standard library. Its [package name and version](reader/vendor/unicase/Cargo.toml) serve the local parser's dependency. It is project code, distinct from the same-named registry package.

## Reader build and provenance

The [build script](reader/build.rs) checks the SHA-256 of [ascii.js](reader/vendor/pele/ascii.js) and verifies that the compressed copy expands to the same bytes. The reader applies [local adjustments](reader/page/pele-fixes.js) on loading the renderer. The QuickJS build removes selected entries from a temporary copy according to [cuts.txt](reader/vendor/quickjs/cuts.txt). Set `READER_UNCUT` to compile the complete amalgamation.

The following hashes identify the upstream inputs reviewed for this release. The archive checks used release or registry metadata. The Pele JavaScript and license, the QuickJS amalgamation and headers, and the unmodified parser files were compared byte for byte with the corresponding archives. The released JavaScript was checked as bundled, without rebuilding it from TypeScript.

| Input | SHA-256 |
| --- | --- |
| [Pele release archive](https://github.com/what1f/pele/releases/download/1.13.0-ascii.1/pele.tgz) | `f9a3c2e77620c8ff89f66b6a02bdb238a1b4bb83aa5a96ab52f0ab00948d1bfe` |
| `package/dist/ascii.js` inside that archive | `e7bc54b0ffb2ae9307cd0f85104df185387d8f9f25ec79a13d46c3dcb26d595b` |
| [QuickJS-ng amalgamation archive](https://github.com/quickjs-ng/quickjs/releases/download/v0.18.0/quickjs-amalgam.zip) | `6c05066a6b62b483e2ba0f83d7a16688c6958182b214bfd693529434cef84a9e` |
| [pulldown-cmark crate archive](https://static.crates.io/crates/pulldown-cmark/pulldown-cmark-0.13.6.crate) | `3db2be46835f013dd3f4fa7f5f7402c537787b54ebb6fe2b94bbdd7e2669bb7b` |

## Dependencies resolved by Cargo

[The client lockfile](core/Cargo.lock) and [the standalone reader lockfile](reader/Cargo.lock) together pin 50 registry package versions. The client and standalone reader currently resolve different versions of `unicode-width`. The table includes optional, build-only and platform-specific entries, so a single build can use a subset. Cargo obtains these packages separately. The package archives were checked against their lockfile checksums.

[Collected MIT notices](LICENSES/Cargo-MIT.txt) reproduce the MIT license option available for each listed package. The notice for `mlua-sys` comes from the [mlua repository at the common source revision](https://github.com/mlua-rs/mlua/blob/31efd0cf727c3aee0b733a8dedac024589e1700c/LICENSE). The `unicode-ident` package also carries the [Unicode License v3](LICENSES/Unicode-3.0.txt). The Unicode tables in `regex-syntax` carry a [separate data license](LICENSES/regex-syntax-UNICODE.txt).

The Blood clients use the source archive `luajit-src-210.5.12+a4f56a4.crate` with SHA-256 `b3a8e7962a5368d5f264d045a5a255e90f9aa3fc1941ae15a8d2940d42cac671`. [Windows](tools/build_luajit.py), [Linux](tools/posix_luajit.py) and [macOS](tools/macos_chat.py) build static LuaJIT from these sources. The [LuaJIT notice](LICENSES/LuaJIT-COPYRIGHT.txt) includes the underlying Lua and allocator notices.

The legacy [client manifest](core/Cargo.toml) requests `mlua` with the `luajit` and `vendored` features. The `luajit-src` package supplies the native runtime during compilation. Review the actual linked components and notices again when preparing a binary distribution.

| Registry package and version | Declared license expression | Lockfiles |
| --- | --- | --- |
| [adler2 2.0.1](https://crates.io/crates/adler2/2.0.1) | 0BSD OR MIT OR Apache-2.0 | core, reader |
| [aho-corasick 1.1.5](https://crates.io/crates/aho-corasick/1.1.5) | Unlicense OR MIT | core |
| [autocfg 1.5.2](https://crates.io/crates/autocfg/1.5.2) | Apache-2.0 OR MIT | core |
| [bitflags 2.13.2](https://crates.io/crates/bitflags/2.13.2) | MIT OR Apache-2.0 | core, reader |
| [bstr 1.13.1](https://crates.io/crates/bstr/1.13.1) | MIT OR Apache-2.0 | core |
| [cc 1.6.0](https://crates.io/crates/cc/1.6.0) | MIT OR Apache-2.0 | core, reader |
| [cfg-if 1.0.5](https://crates.io/crates/cfg-if/1.0.5) | MIT OR Apache-2.0 | core |
| [either 1.19.0](https://crates.io/crates/either/1.19.0) | MIT OR Apache-2.0 | core |
| [env_home 0.1.0](https://crates.io/crates/env_home/0.1.0) | MIT OR Apache-2.0 | core |
| [errno 0.3.14](https://crates.io/crates/errno/0.3.14) | MIT OR Apache-2.0 | core |
| [find-msvc-tools 0.1.14](https://crates.io/crates/find-msvc-tools/0.1.14) | MIT OR Apache-2.0 | core, reader |
| [itoa 1.0.18](https://crates.io/crates/itoa/1.0.18) | MIT OR Apache-2.0 | core, reader |
| [libc 0.2.192](https://crates.io/crates/libc/0.2.192) | MIT OR Apache-2.0 | core |
| [linux-raw-sys 0.12.1](https://crates.io/crates/linux-raw-sys/0.12.1) | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | core |
| [lock_api 0.4.14](https://crates.io/crates/lock_api/0.4.14) | MIT OR Apache-2.0 | core |
| [lua-src 547.0.0](https://crates.io/crates/lua-src/547.0.0) | MIT | core |
| [luajit-src 210.5.12+a4f56a4](https://crates.io/crates/luajit-src/210.5.12+a4f56a4) | MIT | core |
| [memchr 2.8.3](https://crates.io/crates/memchr/2.8.3) | Unlicense OR MIT | core, reader |
| [miniz_oxide 0.8.9](https://crates.io/crates/miniz_oxide/0.8.9) | MIT OR Zlib OR Apache-2.0 | core, reader |
| [mlua 0.10.5](https://crates.io/crates/mlua/0.10.5) | MIT | core |
| [mlua-sys 0.6.8](https://crates.io/crates/mlua-sys/0.6.8) | MIT | core |
| [num-traits 0.2.19](https://crates.io/crates/num-traits/0.2.19) | MIT OR Apache-2.0 | core |
| [parking_lot 0.12.5](https://crates.io/crates/parking_lot/0.12.5) | MIT OR Apache-2.0 | core |
| [parking_lot_core 0.9.12](https://crates.io/crates/parking_lot_core/0.9.12) | MIT OR Apache-2.0 | core |
| [pkg-config 0.3.34](https://crates.io/crates/pkg-config/0.3.34) | MIT OR Apache-2.0 | core |
| [proc-macro2 1.0.107](https://crates.io/crates/proc-macro2/1.0.107) | MIT OR Apache-2.0 | core, reader |
| [quote 1.0.47](https://crates.io/crates/quote/1.0.47) | MIT OR Apache-2.0 | core, reader |
| [redox_syscall 0.5.18](https://crates.io/crates/redox_syscall/0.5.18) | MIT | core |
| [regex 1.13.1](https://crates.io/crates/regex/1.13.1) | MIT OR Apache-2.0 | core |
| [regex-automata 0.4.18](https://crates.io/crates/regex-automata/0.4.18) | MIT OR Apache-2.0 | core |
| [regex-syntax 0.8.11](https://crates.io/crates/regex-syntax/0.8.11) | MIT OR Apache-2.0 | core |
| [rustc-hash 2.1.5](https://crates.io/crates/rustc-hash/2.1.5) | Apache-2.0 OR MIT | core |
| [rustix 1.1.5](https://crates.io/crates/rustix/1.1.5) | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | core |
| [rustversion 1.0.23](https://crates.io/crates/rustversion/1.0.23) | MIT OR Apache-2.0 | core |
| [scopeguard 1.2.0](https://crates.io/crates/scopeguard/1.2.0) | MIT OR Apache-2.0 | core |
| [serde 1.0.230](https://crates.io/crates/serde/1.0.230) | MIT OR Apache-2.0 | core, reader |
| [serde_core 1.0.230](https://crates.io/crates/serde_core/1.0.230) | MIT OR Apache-2.0 | core, reader |
| [serde_derive 1.0.230](https://crates.io/crates/serde_derive/1.0.230) | MIT OR Apache-2.0 | core, reader |
| [serde_json 1.0.154](https://crates.io/crates/serde_json/1.0.154) | MIT OR Apache-2.0 | core, reader |
| [shlex 2.0.1](https://crates.io/crates/shlex/2.0.1) | MIT OR Apache-2.0 | core, reader |
| [smallvec 1.16.7](https://crates.io/crates/smallvec/1.16.7) | MIT OR Apache-2.0 | core |
| [syn 3.0.10](https://crates.io/crates/syn/3.0.10) | MIT OR Apache-2.0 | core, reader |
| [unicode-ident 1.0.27](https://crates.io/crates/unicode-ident/1.0.27) | (MIT OR Apache-2.0) AND Unicode-3.0 | core, reader |
| [unicode-width 0.2.2](https://crates.io/crates/unicode-width/0.2.2) | MIT OR Apache-2.0 | core |
| [unicode-width 0.2.3](https://crates.io/crates/unicode-width/0.2.3) | MIT OR Apache-2.0 | reader |
| [which 7.0.3](https://crates.io/crates/which/7.0.3) | MIT | core |
| [windows-link 0.2.1](https://crates.io/crates/windows-link/0.2.1) | MIT OR Apache-2.0 | core, reader |
| [windows-sys 0.61.2](https://crates.io/crates/windows-sys/0.61.2) | MIT OR Apache-2.0 | core, reader |
| [winsafe 0.0.19](https://crates.io/crates/winsafe/0.0.19) | MIT | core |
| [zmij 1.0.23](https://crates.io/crates/zmij/1.0.23) | MIT | core, reader |
