# Third-party software and origins

This source distribution contains the Zarya client, reader, engine and launcher. The [root license](LICENSE) covers the project's Apache-2.0 code. Third-party notices and file headers remain in effect for their respective components. This checkout excludes model checkpoints, third-party inference binaries, Git distributions and compiled clients.

## Source inventory

The [Blood client](core/blood/README.md) uses [Blood 0.0.26](https://github.com/anomalyco/blood/tree/v0.0.26) as an external build tool. Its generated library includes the Blood runtime. The [Anomaly MIT notice](LICENSES/Blood-MIT.txt) comes from that release and accompanies local client builds. This repository contains the Zarya sources for the library and excludes compiled Blood artifacts.

The Windows and POSIX project clients include the [Blood regular expression package](https://github.com/anomalyco/blood/tree/267e250617fca579b0df3dc651bc688c721a62e3/pkg/regex) from Anomaly, pinned to commit `267e250617fca579b0df3dc651bc688c721a62e3`. [The source copy](core/vendor/regex) contains its 47 implementation files without the upstream test suite. The build checks their content and uses a local workspace dependency with no capabilities. The [MIT notice](LICENSES/Blood-MIT.txt) applies. Its character data and property tables are copyright © 1991–2026 Unicode, Inc. and covered by the [Unicode License V3](LICENSES/Blood-Unicode-3.0.txt). Both notices accompany the client.

The optional [Windows developer build](docs/WINDOWS.md) uses the [CPython 3.14.11 embeddable package for Windows x64](https://www.python.org/downloads/release/python-31411/). The build script checks the archive against its published SHA-256 and preserves the runtime files, including `runtime/LICENSE.txt`. Review its notices before distributing a binary package. CPython and PortableGit are separate downloads and are absent from this source tree.

The [file list](SOURCE_FILES.txt) combines the client snapshot `b1a127730908cace35785be8b000aea1527ba2e6` (0.1.0-rc.2) and Zarya Engine snapshot `88eac3262cbde8ab55217fe2cef32fbe55479832` (0.1.0-rc.1) with the launcher, integration tests and documentation. The engine now lives in `engine/`. The original snapshot hashes identify the inputs to integration. Each combined release needs its own checksums.

| Component | Origin and notices |
| --- | --- |
| Client, reader and tools | The following sections document Pi, Gloss, Pele, QuickJS, LuaJIT and other inputs. |
| Zarya Engine | Keep the [engine inventory](engine/THIRD_PARTY.md), [native origins](engine/native/ORIGINS.md) and [QEngine](engine/licenses/QEngine.txt), [Strata and ggml](engine/licenses/Strata-ggml.txt) and [ggml](engine/licenses/ggml.txt) notices. The portable adapter obtains llama.cpp separately. |

## Material included in the tree

The optional [laptop helper](docs/LAPTOPS.md) downloads [llama.cpp](https://github.com/ggml-org/llama.cpp/releases/tag/b13502), the corresponding CUDA libraries on Windows and separate model files only when explicitly requested. These external files remain subject to the terms of their respective providers and are excluded from the source package.

| Component | Origin and scope | License text |
| --- | --- | --- |
| Pi 1.10.0 | The client follows [Pi](https://github.com/earendil-works/pi/tree/v1.10.0) tool descriptions, schemas and response wording. The compatibility fixture is [tools.json](core/test/tools.json). The standalone host and its trusted Lua profiles implement file tools. | [MIT, Earendil Inc.](LICENSES/Pi-MIT.txt) · [Upstream notice](https://raw.githubusercontent.com/earendil-works/pi/v1.10.0/LICENSE) |
| Wireframe | [wireframe.js](reader/page/wireframe.js) and [wireframe.css](reader/page/wireframe.css) come from [the Gloss wireframe plugin](https://github.com/HappyDogInteractive/gloss/tree/6e8103f41c37b56aa35f3c30d940615580e872e6/plugins/wireframe/lib). The reader adapts the JavaScript for localized messages. The rights holder authorized distributing these two files in Zarya under Apache-2.0. This permission is specific to these files. | [Apache-2.0](LICENSE) |
| Pele 1.13.0-ascii.1 | The [what1f ASCII fork release](https://github.com/what1f/pele/releases/tag/1.13.0-ascii.1) of [Pele](https://github.com/obsidianmd/pele) supplies the diagram renderer. Its license also credits the Lucide rotate-ccw icon. | [MIT, kepano, and ISC, Lucide Icons and Contributors](reader/vendor/pele/LICENSE) |
| QuickJS-ng 0.18.0 | The [amalgamation release](https://github.com/quickjs-ng/quickjs/releases/tag/v0.18.0) provides the C implementation and headers in [reader/vendor/quickjs](reader/vendor/quickjs). The compressed Unicode tables carry their own notice. The upstream sources mark a group of printf annotations as borrowed from [Folly](https://github.com/facebook/folly). | [QuickJS-ng MIT notices](reader/vendor/quickjs/LICENSE) · [Unicode License v3 in the amalgamation](reader/vendor/quickjs/quickjs-amalgam.c#L2550-L2588) · [Folly Apache-2.0](https://github.com/facebook/folly/blob/main/LICENSE) · [Local Apache-2.0 text](LICENSE) |
## Reader assets and provenance

The retained JavaScript and C files below also support the earlier reader. The current Blood reader uses its own Markdown parser.

The following hashes identify the upstream inputs reviewed for this release. The archive checks used release or registry metadata. The Pele JavaScript and license, the QuickJS amalgamation and headers, and the unmodified parser files were compared byte for byte with the corresponding archives. The released JavaScript was checked as bundled, without rebuilding it from TypeScript.

| Input | SHA-256 |
| --- | --- |
| [Pele release archive](https://github.com/what1f/pele/releases/download/1.13.0-ascii.1/pele.tgz) | `f9a3c2e77620c8ff89f66b6a02bdb238a1b4bb83aa5a96ab52f0ab00948d1bfe` |
| `package/dist/ascii.js` inside that archive | `e7bc54b0ffb2ae9307cd0f85104df185387d8f9f25ec79a13d46c3dcb26d595b` |
| [QuickJS-ng amalgamation archive](https://github.com/quickjs-ng/quickjs/releases/download/v0.18.0/quickjs-amalgam.zip) | `6c05066a6b62b483e2ba0f83d7a16688c6958182b214bfd693529434cef84a9e` |

## LuaJIT

The Blood clients use the source archive `luajit-src-210.5.12+a4f56a4.crate` with SHA-256 `b3a8e7962a5368d5f264d045a5a255e90f9aa3fc1941ae15a8d2940d42cac671`. [Windows](tools/build_luajit.py), [Linux](tools/posix_luajit.py) and [macOS](tools/macos_chat.py) build static LuaJIT from these sources. The [LuaJIT notice](LICENSES/LuaJIT-COPYRIGHT.txt) includes the underlying Lua and allocator notices.
