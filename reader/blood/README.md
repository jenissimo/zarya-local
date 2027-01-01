# Reader code in the standalone Blood client

Build the [Windows project client](../../core/native/README.md) with `--agent`. Its reader runs inside the Blood executable. Use `zarya --reader README.md` for an offline session or `/reader README.md` at the project prompt. Neither sends the document to a model or saves a conversation. Redirecting standard I/O gives plain text wrapped to 88 cells. Links and markup never open a program or fetch content.

## Reading and commenting

| Keys | Action |
| --- | --- |
| Up, Down, `k`, `j`, wheel | Move by one displayed row. |
| PgUp, PgDn, Home, End | Move by page or jump to an edge. |
| Left, Right, `[`, `]` | Jump between headings in Markdown. |
| `/`, Enter, `n`, `N` | Search text and cycle through matching rows. |
| `l`, arrows, Enter | Follow a heading, footnote or project-relative document link. External URLs and parent paths are unavailable. |
| `b` | Return to the position before a search, heading jump or followed link. |
| `o`, path, Enter | Open another project-relative file; `b` returns to the previous document after its local navigation history. Up to eight prior documents are kept in memory. |
| `r` | Reload a project file, retaining its source-line position. Review snapshots cannot be reloaded. |
| `v` | Toggle numbered source at the current block. |
| `c`, Enter | Keep a comment on this block or source line. |
| `w`, Enter | Keep a whole-document comment. |
| `a` | Outside Spec review, browse this document's notes; Tab cycles, `j`/`k` scroll, Enter returns to an unchanged source range, and `d` deletes. |
| Esc | Cancel the active input field or leave the reader. |
| `q` | Leave the reader when outside an input field. |

You can put the destination of a Markdown link on a separate line. For example, all three links below lead to the same heading in a neighboring document.

~~~markdown
[Read the guide][setup] · [setup][] · [setup]

[setup]: guide.md#installation "Install the tools"
~~~

Use `l` on the row with the links. The reader resolves the path relative to the current document and applies the same project access checks as for inline links. Use `v` to see the original definitions. A missing definition leaves the reference visible. Reference images display the description or filename, without fetching the image.

Start the definitions in a new block. Keep each definition on one line and encode spaces in paths as `%20`. The reader accepts optional titles in single quotes, double quotes or parentheses and opens the destination without the title. Title parsing has a separate scan limit, so an overlong title can leave the definition visible. The first definition wins. Labels match after Unicode lowercasing and collapsing ASCII whitespace. Labels and targets are limited to 256 UTF-8 bytes each, with up to 8,192 distinct labels. A limit on the total size of copied destinations can leave repeated references as plain text.

In [Spec review](../../core/native/README.md#spec-and-interview), open `/reader` without a filename. It shows the verified snapshot even if another program subsequently changes the file. Use `/send` or write general feedback after closing the reader. Pending notes prevent approval. `/clear` discards them. `/view` and `/note` also work at the line prompt.

### Local notes and reading positions

In a terminal, `--reader FILE` and ordinary project `/reader FILE` restore local notes and reading positions. Close with `q` or Esc to save. Ctrl+C discards this reader's changes. The reader stores up to 64 positions and 16 notes per project, with a combined limit of 64 KiB for comments and quoted source. A note remains readable after the document changes. Enter returns to its original line range only while the quoted text still matches.

Notes include source excerpts in plain text. Windows uses `reader-blood/<project hash>/state.json` under the state directory. POSIX uses `sessions/<project id>/reader.state` with private permissions. These files are separate from conversation logs and older Rust reader files. The reader never sends local notes to the model. An unsafe or malformed store leaves notes in memory. If another reader saved changes first, the stale reader reports a conflict on close and leaves the newer file intact.

On Windows, files inherit permissions from the state directory. Use a private `ZARYA_HOME` accessible only to your account. Set `ZARYA_NO_SESSION=1` to keep the reader in memory and ignore saved notes. The project prompt also respects `--no-session`. Redirected output, private chat and Spec review never load or update this store.

On Windows, when there is no Blood shelf yet, the ordinary interactive reader tries to import the Rust file at `notes/<project label>.json`. It only accepts paths under the current project and never opens a file named by the old record. A clean close saves a separate Blood copy, even if the last imported note was deleted. The original remains unchanged. Private and redirected sessions skip the import.

Import preserves the source line and flattens discussion and unsent drafts into local text. Detached quotes become document notes. Rendered selection offsets, workflow status, choices and unread flags do not transfer. A changed or partial quote may no longer support jumping to the source. Import skips malformed or oversized collections as a unit (512 KiB file, 64 documents, 16 notes, 4 KiB per comment including labels, 8 KiB per quote, 64 KiB total text). Once a Blood shelf exists, later edits to the Rust file are ignored.

The viewer accepts project-relative UTF-8 text up to 1 MiB under the project read policy. It limits Markdown to 8,192 blocks, source mode to 65,536 lines and layout to 131,072 rows. Bytes per row are bounded to prevent pathological runs of combining marks. It supports a subset of Markdown, with styled inline text, lists, code blocks, front matter and tables. It displays diagrams and wireframes as code. Multiline link definitions, complex nested containers, HTML and delimiter rules may differ from the Rust reader. Use source mode to inspect the original syntax. [Windows integration tests](../../core/test/native_markdown.py) exercise redirected output, path restrictions, terminal navigation, comment submission and changed files.

The following offline comparison commands accept UTF-8 JSON on stdin and return JSON on stdout.

## Relocating a note and comparing words

Send an array of 1–1,024 entries to `zarya --reader-diff`. Each entry contains the old and new plain text of a block, the original start and exclusive end as UTF-8 byte offsets and the quote associated with the note.

~~~json
[{"old":"a cat","new":"a black cat","from":2,"to":5,"quote":"cat"}]
~~~

For each entry, `gone` and `added` list half-open byte ranges. `readable` says whether the shared text warrants word-level highlighting. The three items in `mark` are start, end and whether the quote was found. For the example, the mark becomes `[8,11,true]`. The zero-length mark is the document-level sentinel. Invalid byte boundaries or malformed entries reject the entire request.

## Pairing document blocks

Send one object to `zarya --reader-blocks` with arrays `old`, `new` and `locate`. Each document can have up to 8,192 blocks. Each block has `text`, a `visual` string representing rendered attributes such as styles and link destinations, a `kind` number and a source `line`. The caller supplies these already parsed values. In order, kinds 0–7 represent heading, text, code, diagram, wire, table, rule and front matter. Up to 128 lookup queries provide `text` and a source `line` to search in the old document.

~~~json
{"old":[{"text":"old","visual":"","kind":1,"line":1}],"new":[{"text":"new","visual":"","kind":1,"line":1}],"locate":[{"text":"old","line":1}]}
~~~

For each new block, `fit` gives an action and a zero-based old index. Action 0 means new and ignores the index, 1 means identical and 2 means a replacement. Every location is either null or an index and an exact-text flag. Input is limited to 4 MiB per command.

## Comparison checks

[Word and note tests](../../core/test/native_reader.py) and [block tests](../../core/test/native_blocks.py) normally compare against checked-in, frozen Rust reference corpora and need no Rust installation or source tree. To additionally cross-check the legacy functions with local `rustc`, set `ZARYA_RUST_ORACLE=1` and `ZARYA_RUST_REFERENCE_TREE` to a trusted checkout of the preserved reference. Blood compares actual words in each bag and complete visual keys. The old implementation hashes them. A collision in the Rust hashes can yield a different match.

## Terminal layout and sections

[Text layout](reader_rows.blood) wraps code and prose, measures table columns and records UTF-8 source bounds for each row. A range encloses the source characters that generated cells. Tabs, skipped controls and spaces removed at soft breaks mean that a slice alone cannot recreate the screen. [Heading metadata](reader_sections.blood) tracks section paths and unique heading slugs. Footnote lookup still needs the document's wrap metadata. Unicode versions may differ between the Blood and Rust standard libraries.

The [page renderer](reader_page.blood) and [layout](reader_layout.blood) are independent of console I/O. The [Windows adapter](../../core/native/reader_terminal.blood) saves and restores the terminal modes and cursor around the alternate screen.
