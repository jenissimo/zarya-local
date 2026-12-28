# Zarya for Windows x64

This is an experimental source preview for NVIDIA GPUs. Build instructions are below. The project does not yet distribute a signed application. Keep the program separate from the projects you edit.

## First launch

1. Extract a locally built archive into its own folder. Keep `app`, `runtime` and the top-level `Zarya.exe` together. Run that executable. `Zarya.exe --check` only displays the hardware plan, with no model or network access.
2. Review the selected GPU, available memory, context size and download estimate. The starting profile on an available 16 GiB GPU is Glimmer IQ3_XXS with DFlash2 L3 and an 8192-token context. Lower free memory can change the choice. The portable engine needs an NVIDIA driver supporting CUDA 12.4.
3. Press Enter for a new chat, paste an **absolute path to a trusted project** for coding, or type `q` to quit. The agent can run commands under your account. Use a disposable project first. Project mode enables limited recovery with `--protect`. Use a separate isolated environment for untrusted work.
4. If files are missing, review `app/engine/THIRD_PARTY.md` and `app/engine/docs/PORTABLE.md` before agreeing to download. A fresh 16 GiB profile needs about 13.35 GiB of downloads plus space for extraction. Git Bash for project commands is a separate prompt if missing. If PowerShell policy blocks PortableGit, install Git for Windows manually.
5. Subsequent starts check files under `~/.cache/zarya/laptop` and use verified copies. Keep the archives there as well. The engine runs on loopback for the lifetime of the client.

## Первый запуск

Распакуйте собранный архив в отдельную папку и откройте верхний `Zarya.exe`. Для работы собранного приложения не нужно отдельно устанавливать Python или Rust. Проверить видеокарту без скачивания можно командой `Zarya.exe --check`.

Нажмите Enter для нового чата или укажите полный путь к доверенному проекту. Для выхода введите `q`. У агента есть доступ к локальным командам с вашими правами. Откат изменений в режиме проекта ограничен. Начните с одноразового тестового проекта.

Проверьте объём загрузки и условия в `app/engine/THIRD_PARTY.md`. Загрузка начнётся после согласия. Проверенные файлы остаются в `~/.cache/zarya/laptop`. Если Git Bash отсутствует, в режиме проекта появится отдельное предложение установить PortableGit.

## Developer build

The source checkout requires Git, Python 3.11+, Rust 1.88+ with Cargo and the MSVC toolchain including Windows SDK. To try only the wizard in the checkout, run `python zarya.py setup`, then `python zarya.py app --check` or `python zarya.py app`. The CLI and the wizard share the model catalog, cache and hardware planner.

For a portable developer build, save the [official CPython 3.14.11 embeddable Windows x64 ZIP](https://www.python.org/downloads/release/python-31411/) under `out`. The build checks the pinned SHA-256, checks the Git index against `SOURCE_FILES.txt`, builds the Rust entry point and client, then packages the interpreter and local engine adapter. Run from a clean Git clone.

~~~powershell
python -B tools/windows_bundle.py --runtime out/python-3.14.11-embed-amd64.zip
~~~

The default output is `out/Zarya-windows-x64.zip`. Pick a new path with `--output` for another build. Use `--offline` if the Cargo crates are cached. This is an unsigned test build. Before redistributing binaries, review third-party notices and dependencies, installation and update paths, and verify the actual hardware profiles.
