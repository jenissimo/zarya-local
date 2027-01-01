# Zarya for Windows x64

This is an experimental source preview for NVIDIA GPUs. Build instructions are below. The project does not yet distribute a signed application. Keep the program separate from the projects you edit.

## First launch

1. Extract a locally built archive into its own folder. Keep `app`, `runtime` and the top-level `Zarya.exe` together. Run that executable. `Zarya.exe --check` only displays the hardware plan, with no model or network access.
2. Review the selected GPU, available memory, context size and download estimate. The starting profile on an available 16 GiB GPU is Glimmer IQ3_XXS with DFlash2 L3 and an 8192-token context. Lower free memory can change the choice. The portable engine needs an NVIDIA driver supporting CUDA 12.4.
3. Press Enter for a new chat, paste an **absolute path to a trusted project** for coding, or type `q` to quit. The agent can edit files. Sandbox commands, output directories and project instructions require separate choices. Use a disposable project first. Project mode enables limited recovery with `--protect`. Use a separate isolated environment for untrusted work.
4. If files are missing, review `app/engine/THIRD_PARTY.md` and `app/engine/docs/PORTABLE.md` before agreeing to download. A fresh 16 GiB profile needs about 13.35 GiB of downloads plus space for extraction. Git Bash for project commands is a separate prompt if missing. If PowerShell policy blocks PortableGit, install Git for Windows manually.
5. Subsequent starts check files under `~/.cache/zarya/laptop` and use verified copies. Keep the archives there as well. When storage is insufficient, choose a trusted local parent for a zarya-laptop cache for this launch. The wizard recalculates the download before asking for consent. The engine runs on loopback for the lifetime of the client.

## Первый запуск

Распакуйте собранный архив в отдельную папку и откройте верхний `Zarya.exe`. Для работы собранного приложения не нужно отдельно устанавливать Python или Rust. Проверить видеокарту без скачивания можно командой `Zarya.exe --check`.

Нажмите Enter для нового чата или укажите полный путь к доверенному проекту. Для выхода введите `q`. Клиент может менять файлы проекта. Запуск команд в песочнице, разрешение на вывод и доверие инструкциям проекта выбираются отдельно. Откат изменений в режиме проекта ограничен. Начните с одноразового тестового проекта.

Проверьте объём загрузки и условия в `app/engine/THIRD_PARTY.md`. Загрузка начнётся после согласия. Проверенные файлы остаются в `~/.cache/zarya/laptop`. Если места мало, для этого запуска можно указать другую локальную папку. Кеш разместится в её подкаталоге zarya-laptop. Если Git Bash отсутствует, в режиме проекта появится отдельное предложение установить PortableGit.

## Developer build

On this branch Windows x64 uses the standalone [Blood project client](../core/native/README.md) and a Blood launcher. Both use a prebuilt Windows x64 [Blood compiler and matching standard library](../core/blood/README.md#link-blood-into-the-executable), LLVM including clang-cl, llvm-lib and llvm-readobj, and an x64 Native Tools shell with MSVC and the Windows SDK. Use Git and Python 3.11 or newer. Keep the toolchain and build inputs outside untrusted projects. Save the [pinned LuaJIT source archive](https://static.crates.io/crates/luajit-src/luajit-src-210.5.12%2Ba4f56a4.crate) as out/luajit-src.crate. The builder verifies the archive before extracting the C sources. No Cargo or rustc is needed for the client or the portable application.

For a local installation start from a clean checkout. Put the compiler on PATH or pass its absolute path with `--compiler`. Use `--luajit-source` to select a different archive location. The installation directory must be new. Use `--prefix PATH` for a second build.

~~~powershell
python -B zarya.py setup --offline --test
python -B zarya.py doctor
python -B zarya.py demo
python -B zarya.py check --offline
python -B zarya.py app --check
~~~

The setup demo uses a temporary folder and a scripted server on loopback. The command `check --wall` includes process isolation tests and needs a compatible Git for Windows installation. Set ZARYA_BASH to its absolute bin/bash.exe location. To check existing Rust builds and their recovery format, run the separate comparison suites in the client guide. Both the app and the native client enable the full-screen UI on a real console. Set `$env:ZARYA_TUI = '0'` in PowerShell to use the line editor. Run `Remove-Item Env:ZARYA_TUI` to return to the default.

## Portable developer archive

Save the [official CPython 3.14.11 embeddable Windows x64 ZIP](https://www.python.org/downloads/release/python-31411/) under out. The builder verifies its digest, compares the reviewed inventory with the Git index and builds both programs in a fresh tree. It packages the interpreter, its VC runtime libraries, the local adapter and the project client. The ZIP excludes models, caches and installed user extensions. Only run bundle tests against archives you built yourself.

~~~powershell
python -B tools/windows_bundle.py --compiler (Get-Command blood.exe).Source --luajit-source out/luajit-src.crate --runtime out/python-3.14.11-embed-amd64.zip
python -B tools/test_windows_bundle.py --bundle out/Zarya-windows-x64.zip --check-hardware
~~~

Pick a new output filename with `--output` for another build. Omit `--check-hardware` to test without an NVIDIA GPU. The protocol checks run local simulated answers and never download weights. Before distributing an unsigned build, review the component notices, check the installation and update paths, and verify the intended hardware profiles.

## Testing an upgrade and returning to the previous client

Keep the previous installation intact. Extract the new archive to a separate directory. Run the following from a trusted source checkout with the full path to the previous client executable. The previous client needs its original Lua files alongside it.

~~~powershell
python -B -X utf8 tools/test_windows_bundle.py --bundle out/Zarya-windows-x64.zip --legacy C:\path\to\previous\bin\zarya.exe
~~~

The test uses disposable projects, profiles and local scripted answers. It opens a conversation with each client, resumes it with the other and switches back. It also checks compacted history, tool results and recovery snapshots. The test leaves the installed command and user sessions untouched.

To try the application, launch the new folder's `Zarya.exe` directly. Close the application before reopening the previous version. Switching clients preserves edits already made to project files. Keep your own project backup.
