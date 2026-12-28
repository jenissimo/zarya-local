# Zarya на ноутбуках с 16 ГиБ

Для общего запуска через Zarya Engine см. [единый установщик](UNIFIED.md). Ниже приведён отдельный контрольный сценарий клиента с прямым запуском llama.cpp на порту 18095. Остановите другие локальные модели перед тестом, чтобы освободить память.

[Windows](#windows) · [Mac](#mac) · [Приёмка](#приёмка) · [Работа с проектом](#работа-с-проектом) · [English quick start](#english-quick-start)

Проверяем две экспериментальные конфигурации. Обе запускают локальную текстовую Muse Glimmer 1.5 30B через [llama.cpp b13502](https://github.com/ggml-org/llama.cpp/releases/tag/b13502), один слот и xhigh. Результат на конкретном ноутбуке заранее неизвестен. Штатный QEngine можно подключить [отдельно](MODELS.md).

| Параметр | Windows, RTX 4090 Laptop | Apple Silicon M1 |
|---|---|---|
| Оперативная память | У GPU свои 16 ГиБ, системная RAM отдельно | Система, приложения и Metal делят 16 ГиБ |
| Движок | CUDA 12.4 x64 | Metal arm64 |
| Основные веса | GSQ-RCO IQ3_XXS | GSQ-RCO IQ2_XS |
| Помощник | DFlash2 LowVRAM-L3 | Отключён |
| Контекст | 8 192 | 4 096 |
| Загрузка с пустым кешем | 13,35 ГиБ | 10,25 ГиБ |
| Свободное место для первой установки | Рекомендуется от 20 ГиБ | Рекомендуется от 16 ГиБ |

Откройте терминал в корне исходников, в папке с `tools` и `core`. Копировать веса и окружение другой машины не требуется.

Перед загрузкой ознакомьтесь с условиями [Glimmer GGUF](https://huggingface.co/ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF/tree/910b6e20c9764098ef08b708df2e2be98a3c8394), [помощника L3](https://huggingface.co/ARRANCORE/DFlash2-Muse-Glimmer-1.5-30B-LowVRAM/tree/203c933c7ae1b715a1f860ae493473481ebaf31e) и [пакетов движка](https://github.com/ggml-org/llama.cpp/releases/tag/b13502). `--download` разрешает Cargo скачать зависимости, установщику — публичные файлы GitHub и Hugging Face. Перед использованием сверяются размеры и SHA-256. Профиль не требует токенов доступа. Если провайдер ограничивает доступ, используйте уже имеющиеся файлы, которыми вы вправе пользоваться. Адреса и хеши закреплены в [laptop.py](../tools/laptop.py) и [llama_runtime.py](../tools/llama_runtime.py).

## Windows

Нужны Windows x64, совместимый драйвер NVIDIA, Git Bash, Python 3.11+, Rust 1.88+ с Cargo и MSVC, Visual Studio Build Tools с компонентами C++ и Windows SDK. CUDA-библиотеки для теста входят в отдельно загружаемый пакет. Закройте приложения с большой нагрузкой на GPU. В PowerShell выполните

~~~powershell
python tools/laptop.py plan
python tools/laptop.py test --download --out windows.json
~~~

Если `python` не найден, попробуйте `py -3.11`. Первая команда показывает конфигурацию без загрузки файлов. Вторая собирает клиент, тестирует восстановление, проверяет устройство CUDA и кеш, запускает модель на loopback, проводит тест и выгружает сервер. На машине с NVIDIA 24 ГиБ тот же сценарий можно использовать как контроль.

При нехватке VRAM установщик остановится перед загрузкой модели. Нижний порог для запуска по умолчанию составляет 13 440 МиБ свободной VRAM. Без помощника — 12 544 МиБ. Это приблизительные пороги. Реальный пик зависит от драйвера и нагрузки. Чтобы проверить вариант без L3, используйте отдельный профиль

~~~powershell
python tools/laptop.py test --no-draft --context 4096 --prefix out/plain --download --out windows-plain.json
~~~

## Mac

Для готовой сборки Metal нужен Apple Silicon и macOS 13.3 или новее. Также нужны Xcode Command Line Tools, Git, Bash, нативные Python 3.11+ и Rust 1.88+ с Cargo. В терминале `uname -m` должен показать `arm64`, а `rustc -vV` — `host: aarch64-apple-darwin`. Запускайте без Rosetta. Закройте тяжёлые программы, подключите питание и откройте вкладку «Память» в «Мониторинге системы».

~~~sh
python3 tools/laptop.py plan
python3 tools/laptop.py test --download --out mac.json
~~~

Основной файл занимает 10,23 ГиБ. Это размер GGUF на диске. Полная нагрузка включает кеш, временные буферы и память приложений. При росте давления на память или активном использовании свопа прервите запуск через Ctrl+C. Для первого теста на M1 оставьте окно 4 096. Для следующего опыта можно попробовать `--context 8192 --prefix out/long`. На Mac поддержка командной строки через `-p` экспериментальная. Системной изоляции команд нет.

## Приёмка

Тест использует настоящий Rust-клиент и LuaJIT. Временный проект содержит заказы. Доступны две операции с фиксированными путями — прочитать заказы и сохранить суммы. У модели нет инструмента для выполнения команд. [Внешний проверяющий](../tools/trial.py) сверяет точные целые суммы, неизменность входа, успешные вызовы в ожидаемом порядке и самостоятельную остановку агента. Лимит 240 секунд относится к клиенту, загрузка модели измеряется отдельно. Для медленного устройства можно указать `--seconds 600`.

В отчёте JSON ищите `passed`, `correct`, `normal_stop`, `timeout` и `tool_sequence`. Время до первого фрагмента, число выходных токенов и скорость могут отсутствовать, если сервер их не сообщил. Поле `memory` на Windows отражает общую занятую память видеокарты. На Mac это своп всей системы. Опрос примерно раз в секунду может пропустить пики. Отчёт не включает текст ответа, задания, имя пользователя и локальные пути. Для сравнения сохраните JSON и отдельно запишите модель ноутбука и режим питания. Не пересылайте полные журналы терминала без просмотра.

Для повторного теста уберите `--download` и задайте новое имя JSON. Если нужен только монтаж файлов, команда `prepare --download` проверит устройство и кеш без запуска модели. Путь по умолчанию — `~/.cache/zarya/laptop`. При указании `--cache` выберите каталог вне репозитория и передавайте его при каждом запуске. В корне кеша хранятся оригинальные архивы движка и папка установленной версии, в `gguf` лежат сами веса. Существующие файлы с неверной суммой не заменяются. Оборванные загрузки допускают повтор по HTTP Range в пределах одной команды. При перезапуске недокачанный файл загружается заново.

Для проверки без модели соберите клиент через `python tools/project.py setup` и выполните `python tools/trial.py --self-test`. Эти команды проверяют локальный протокол с имитацией ответов.

## Работа с проектом

После успешного теста в первом терминале из исходной папки запустите `python tools/laptop.py serve`. На Mac замените `python` на `python3`. Используйте те же `--prefix`, `--context`, `--port`, `--cache` и `--no-draft`, если задавали их при тесте. Сервер привязан к `127.0.0.1:18095`. Если порт занят, при первом запуске укажите другой порт. Конфигурация записывается в `out/zarya/local-model.json`. Другая модель или размер контекста требуют нового `--prefix`. Вариант `--server PATH` позволяет указать свой доверенный совместимый бинарник `llama-server`, за его проверку отвечает пользователь.

Из **другого терминала** в одноразовой копии проекта выполните команду с абсолютным путём к установленному `start.py`. В Windows доступен и интерактивный режим. Для завершения сервера нажмите Ctrl+C в первом терминале.

~~~sh
python3 /path/to/zarya/out/zarya/start.py --protect --effort xhigh -p "Read this project and describe the test command."
~~~

В обычной работе у модели есть инструменты запуска программ. Перед работой с важными файлами ознакомьтесь с [ограничениями защиты](../SECURITY.md) и [восстановлением](RECOVERY.md). Контрольные точки сохраняют выбранные файлы. Они не обеспечивают изоляцию ОС. Полный набор инструментов и история требуют больше контекста, чем короткая проверка.

## English quick start

These are experimental, text-only laptop profiles. Use Python 3.11+, Rust 1.88+, Git and a native C toolchain. Windows x64 needs MSVC, the Windows SDK, Git Bash and an NVIDIA driver. Apple Silicon needs native arm64 Python and Rust, macOS 13.3+ and Xcode Command Line Tools. Start with `python tools/laptop.py plan`, using `python3` on macOS. Review the provider terms linked above before allowing downloads.

Run `python tools/laptop.py test --download --out result.json` to build the client, provision the runtime and GGUFs, and grade a two-tool task with automatic shutdown. The sanitized report records the outcome, timing and sampled GPU memory on Windows or system swap on macOS. Retry offline by omitting `--download` and choosing a new report path. To keep the server running use `python tools/laptop.py serve`. In a disposable project run `python /path/to/out/zarya/start.py --protect -p "Task"`. The normal agent can run commands with your permissions. See [Security](../SECURITY.md).
