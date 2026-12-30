# Reader code in the standalone Blood client

The native Windows client includes the functions in this directory. [Interactive review](../../core/native/README.md#spec-and-interview) uses [source previews](reader_source.blood) and [range comments](reader_review.blood) to review a verified snapshot. The two offline commands below use UTF-8 JSON on stdin and stdout. Neither needs a model or writes a session. Build the [project client](../../core/native/README.md) with the `--agent` option. The Rust reader still handles full Markdown rendering, navigation and the full-screen UI.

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

[Word and note tests](../../core/test/native_reader.py) and [block tests](../../core/test/native_blocks.py) compile the current Rust comparison functions with small adapters using local `rustc`. Rust is used only as a reference for these tests. Blood compares actual words in each bag and complete visual keys. The old implementation hashes them. A collision in the Rust hashes can yield a different match.

## Terminal layout and sections

[Text layout](reader_rows.blood) wraps code and prose, measures table columns and records UTF-8 source bounds for each row. A range encloses the source characters that generated cells. Tabs, skipped controls and spaces removed at soft breaks mean that a slice alone cannot recreate the screen. [Heading metadata](reader_sections.blood) tracks section paths and unique heading slugs. Footnote lookup still needs the document's wrap metadata. Unicode versions may differ between the Blood and Rust standard libraries.

The layout, heading helpers, note editor and localized placeholder formatter have native unit tests. They still need the interactive reader's keyboard and rendering adapters.
