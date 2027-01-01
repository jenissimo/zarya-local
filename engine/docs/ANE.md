# Apple Neural Engine на M1 Pro

Для Muse Glimmer проверены два проекта с доступом к ANE через приватные
интерфейсы macOS. В основной процесс Zarya они не подключены. Публичный
[Core ML](https://developer.apple.com/documentation/coreml/mlcomputeunits)
позволяет задать допустимые устройства. Распределение операций выбирает
сама система. [Пользовательские операции](https://apple.github.io/coremltools/docs-guides/source/custom-operators.html)
имеют дополнительные ограничения.

## Прямой доступ

[`ANEForge` 018a701c](https://github.com/sbryngelson/ANEForge/tree/018a701c2fe2c3a740e96f23168f80822257d5cf)
открывает приватный `Espresso.framework`, находит `e5rt_*` через `dlsym`,
компилирует MIL с маской устройства `0x4` и исполняет скомпилированную операцию через
`aned`. В [исходном коде обёртки](https://github.com/sbryngelson/ANEForge/blob/018a701c2fe2c3a740e96f23168f80822257d5cf/aneforge/_lib/ane_e5rt_dispatch.mm)
можно проследить последовательность вызовов.

- `e5rt_e5_compiler_compile` и `e5rt_program_library_retain_program_function`
- `e5rt_execution_stream_operation_create_precompiled_compute_operation_with_options`
- `e5rt_buffer_object_alloc` и `e5rt_io_port_bind_buffer_object`
- `e5rt_execution_stream_encode_operation` и
  `e5rt_execution_stream_execute_sync`

На M1 Pro с macOS 26.5.2 через эту обёртку локально выполнены тесты
свёрточной сети и блока трансформера на ANE с FP16 и INT8. Права root,
специальные разрешения и отключение SIP для этих операций не потребовались.

[`ANE Fieldfare`](https://github.com/zw5/ane-fieldfare/tree/c17d0c27c26ab9984a62f3b9e9d12cc77a7c0f82)
использует другой частный интерфейс с объектами `_ANEInMemoryModel`,
`_ANERequest` и `_ANEIOSurfaceObject`. Код обмена с Metal через общие
буферы и события доступен в
[ANEExpertCarrier.m](https://github.com/zw5/ane-fieldfare/blob/c17d0c27c26ab9984a62f3b9e9d12cc77a7c0f82/Sources/ANEFieldfareANECarrier/ANEExpertCarrier.m).
В [замерах Fieldfare](https://github.com/zw5/ane-fieldfare/blob/c17d0c27c26ab9984a62f3b9e9d12cc77a7c0f82/PERFORMANCE.md)
используется разреженная Gemma 4 26B-A4B на M5. ANE обрабатывает выбранных
экспертов на этапе чтения входа. Генерацию и проверку ответов выполняет GPU.
Задействованные приватные API могут измениться с обновлением macOS.

## Проверка на размере проекции Muse

На M1 Pro замерены синхронные вызовы умножения матрицы 6656 × 4096 на один вектор.

| Устройство | Веса | Измерение |
| --- | --- | ---: |
| Metal, mlx-kquant | Реальная матрица Q2_0 из первого слоя Muse | 311,7 мкс на вызов, медиана по 1400 вызовам |
| ANE, ANEForge | Синтетическая матрица int4-LUT тех же размеров | 991,4 мкс на вызов, среднее по 200 вызовам |

Форматы, данные и статистики различаются. По этому опыту нельзя вывести
точное соотношение производительности устройств или скорость модели.
Ускорения для генерации по одному токену здесь не видно. Упакованные
матрицы IQ2_XS и Q2_0 из этого GGUF требуют преобразования для ANE.
Отдельного измерения всей цепочки с пакетной обработкой входа на ANE нет.
