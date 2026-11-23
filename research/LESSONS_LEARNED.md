# Lessons Learned

Инженерный журнал проекта `TaskFlow AI`.

Цель файла - фиксировать не только финальные решения, но и путь обучения: что пробовали, что сломалось, какие выводы сделали и какие решения оставили.

## Как Вести Журнал

Каждая запись должна быть короткой, но полезной.

Рекомендуемый формат:

```markdown
## YYYY-MM-DD: Короткий Заголовок

Контекст:
- что пытались сделать;
- почему это было важно.

Наблюдение:
- что получилось;
- что сломалось;
- какие метрики или ошибки увидели.

Решение:
- что изменили;
- какой подход оставили.

Вывод:
- что теперь знаем;
- как это влияет на проект.
```

## 2026-11-23: Этап 2 — плечи eager и узкие CUDA-графы

Контекст:

- Те же веса `nvidia/Qwen3-14B-NVFP4`, тот же образ vLLM 0.34.0, тот же контейнер `taskflow-vllm`. Ollama и модель по умолчанию не менялись. Пять стартов и цена полных лестниц (~0.9 ГиБ) записаны предыдущей записью.
- Чат ходит в vLLM только если задан `VLLM_BASE_URL` и имя модели совпадает с `VLLM_MODEL`. Пустой URL оставляет генерацию на Ollama. `local_only` по-прежнему не пускает Gemini.
- Мышление выключено телом запроса: `chat_template_kwargs.enable_thinking=false`. Короткий контроль на живом сервере: без флага `content=null` и текст в `reasoning`, с флагом `content='Да.'`.
- TTFT для vLLM — время до первого непустого токена `content` в потоке, без загрузки весов. В JSONL поле называется `prompt_eval_duration`, а `ttft_definition` равен `time_to_first_content_token`. Формулы те же: `TTFT_ms = prompt_eval_duration_ns / 1_000_000`, `TPOT_ms = eval_duration_ns / eval_count / 1_000_000`, `tok/s = eval_count / (eval_duration_ns / 1e9)`. `eval_duration` — от первого токена content до последнего. `load_duration` для тёплого vLLM не пишется.
- Эмбеддинги `nomic-embed-text` на этот прогон уведены на CPU: `EMBEDDING_NUM_GPU=0`. Рядом с 14 ГБ резерва vLLM им негде лежать на GPU, и замер генерации не смешивается с выгрузкой эмбеддингов.

Что сделали:

Плечо A. Уже живой сервер: `--enforce-eager`, окно 16320, доля VRAM 0.85, KV 2.3 ГиБ, 16384 токена кэша. 16 сценариев × 3, timeout 240 с. Сырьё: `research/qwen3_14b_nvfp4_eager_2026-11-23.jsonl`. VRAM за прогон 14061–14208 МиБ из 16303.

| run id | passed | latency, мс | TTFT, мс | TPOT, мс | tok/s |
| --- | --- | --- | --- | --- | --- |
| `94c94a10-2d63-46c5-b790-0bc0e19573e6` | 14/16 | 1668 | 82.8 | 12.87 | 77.7 |
| `ae6f2285-d0bd-4665-89b5-7c5039315099` | 14/16 | 1700 | 74.1 | 12.94 | 77.3 |
| `003d3dd3-4697-4d0c-8353-062e6fa280c3` | 14/16 | 1707 | 74.6 | 12.87 | 77.7 |

Среднее по 48 строкам: passed 42/48, latency 1692 мс, TTFT 77.1 мс, TPOT 12.89 мс, 77.6 tok/s. Технических ошибок 0. `prompt_eval_count` 575–2969, среднее 1498.

Плечо B, старт 6. Контейнер пересоздан, те же веса, окно 8192, доля 0.85, без `--enforce-eager`. Обе лестницы ужаты: в логе `cudagraph_capture_sizes=[1,2,4]`, `prefill_cudagraph_capture_token_sizes=[1,2,4]`, `decode_cudagraph_capture_request_sizes=[1,2,4]`. Захват прошёл: PIECEWISE 3/3 и FULL 3/3. До графов KV был 1.39 ГиБ, после графов и прогрева доступно 0.46 ГиБ, на окно 8192 нужно 0.62 ГиБ. Отказ, свой потолок vLLM **6080** токенов. Долю VRAM до 0.92 не поднимал.

Плечо B, старт 7. То же, окно ровно 6080 — число из ошибки старта 6. KV cache size 6144 токена, concurrency на 6080 = 1.01x, `Application startup complete`. Прогон 16×3. Сырьё: `research/qwen3_14b_nvfp4_graphs_2026-11-23.jsonl`. VRAM во время прогона 13204–13347 МиБ. Меньше, чем у eager, потому что окно и KV короче, а не потому что графы бесплатны.

| run id | passed | latency, мс | TTFT, мс | TPOT, мс | tok/s |
| --- | --- | --- | --- | --- | --- |
| `4aedb2cd-70af-48e1-ba6c-bc6a3365c74a` | 14/16 | 1686 | 87.2 | 12.70 | 78.8 |
| `bb44bab0-3d6c-44ff-be24-fe49785a2ddd` | 15/16 | 1738 | 84.6 | 12.85 | 77.9 |
| `39d74366-72a7-4e82-b4d4-cfad7232f55b` | 15/16 | 1741 | 84.9 | 12.85 | 77.9 |

Среднее по 48 строкам: passed 44/48, latency 1721 мс, TTFT 85.5 мс, TPOT 12.80 мс, 78.2 tok/s. Технических ошибок 0. Промпты те же 575–2969 и в 6080 входят.

Наблюдения:

- Слои на CPU не уезжают ни в одном плече. Веса 9.96 ГиБ на GPU, лог загрузки тот же. ~770 МиБ до контейнера — рабочий стол, не offload модели.
- Узкие графы на одном запросе decode почти не двигают. TPOT 12.89 мс против 12.80 мс, tok/s 77.6 против 78.2. Это шум одного батча, не выигрыш лестницы. Захват размера 1–4 как раз покрывает этот батч, и ядра NVFP4/FlashInfer уже быстрые без графа.
- Память графы по-прежнему едят. Полные лестницы стоили ~0.9 ГиБ и не оставляли KV. Узкие лестницы на 8192 оставили 0.46 ГиБ при нужных 0.62 ГиБ. Рабочее окно с графами на этой карте — 6080, не 8192 и не 16320.
- Качество флагов не из-за графов. `image_digest_ingestion` пустой во всех шести прогонах: retrieval `tablet.png`, как в бейзлайне Ollama. Маркеры не ослаблял. `pdf_mentions_notifications` упал во всех трёх eager-прогонах и ни разу на графах: ответ есть, формулировка «уведомлений» вместо английского маркера. Один раз на графах упал числовой маркер `excel_chart_pareto_ingestion`.
- Агентский smoke на это имя модели вернул 404 от Ollama: `/agent/chat` всё ещё ищет тег в Ollama и не идёт в шлюз vLLM. Второй моделью `qwen3.5:9b` GPU не занимал. Файл: `research/qwen3_14b_nvfp4_eager_agent_smoke_2026-11-23.json`. `analyze_avto` не запускался.
- Для масштаба, не как равное сравнение: бейзлайн Ollama `qwen3.8:latest` (27B, часть слоёв на CPU) имел TPOT 42.8 мс и 23.7 tok/s при latency около 6.2 с. Здесь 14B NVFP4 целиком на GPU: TPOT ~12.8 мс и ~78 tok/s. Это другая модель и другое квантование.

Решение:

- Плечо без графов остаётся способом держать окно 16320. Плечо с графами на этих весах живёт с окном 6080 и теми же 16 сценариями.
- Долю 0.92 и EAGLE-3 в этот замер не подмешивал. EAGLE и `Qwen3-0.6B` по-прежнему только на диске.

Вывод:

- CUDA-графы на одном запросе document-only не ускоряют decode этой NVFP4-модели заметно. Их цена — окно: 16320 без графов или 6080 с узкими лестницами `[1, 2, 4]`.
- Следующий ускоритель имеет смысл мерить отдельно, на чистой VRAM и без смешения с этим сравнением TPOT.

## 2026-11-23: Этап 2 — пять стартов vLLM и цена CUDA-графов

Контекст:

- Модель этапа 2 — `nvidia/Qwen3-14B-NVFP4` (ModelOpt NVFP4, группа 16, шарды ровно 9.820 ГиБ). Это не Qwen 3.5 27B: те веса около 18.3 ГиБ в 16303 МиБ не влезали, блокер записан выше по файлу в записи про ворота до скачивания.
- Образ `vllm/vllm-openai:v0.34.0`, digest `sha256:20fdb089454afbb324efa4110a2c025ff7b27cc1a086e07aa580b18df8ad1ce1`. Контейнер `taskflow-vllm`, порт хоста `127.0.0.1:8001`, внутри 8000. Имя модели `qwen3-14b-nvfp4`. Флаги, общие всем пяти стартам: `--quantization modelopt_fp4`, `--kv-cache-dtype fp8`, `--gpu-memory-utilization` как в таблице, `--reasoning-parser qwen3`, `--enable-auto-tool-choice`, `--tool-call-parser qwen3_json`, `--structured-outputs-config {"backend":"xgrammar"}`. Ollama-контур не менялся.
- Карта RTX 5070 Ti, 16303 МиБ. До контейнера занято около 950 МиБ рабочим столом. Веса на GPU во всех пяти попытках: **9.96 ГиБ**, загрузка шардов 2.6–5.7 с.

Две лестницы захвата в v0.34.0, обе пришли в логе первого старта при `cudagraph_mode=FULL_AND_PIECEWISE`:

- Prefill / `cudagraph_capture_sizes` и `prefill_cudagraph_capture_token_sizes`: 1, 2, 4, затем шаг 8 до 256 и шаг 16 до **512 токенов**. Это размер захвата по токенам, не 512 параллельных пользователей.
- Decode / `decode_cudagraph_capture_request_sizes`: та же лесенка до **256 одновременных запросов**, `max_decode_cudagraph_capture_requests=256`.

Что сделали:

Пять стартов одного и того же контейнера. Менялись только окно, доля VRAM и графы.

| # | окно | доля VRAM | графы | KV до графов | итог |
| --- | --- | --- | --- | --- | --- |
| 1 | 16384 | 0.80 | да, обе лестницы целиком | доступно 0.61 ГиБ, на окно нужно 1.25 ГиБ | отказ, свой потолок vLLM 8000 токенов |
| 2 | 16384 | 0.90 | да | после графов и прогрева блоков кэша не осталось | отказ. Добавленный бюджет съели графы, не KV |
| 3 | 8192 | 0.85 | да | до графов 1.39 ГиБ | отказ: после графов и прогрева снова ноль блоков |
| 4 | 16384 | 0.85 | `--enforce-eager` | 2.3 ГиБ | отказ на округлении: нужно 1.25 ГиБ и доступно 1.25 ГиБ, свой потолок 16320 |
| 5 | 16320 | 0.85 | `--enforce-eager` | 2.3 ГиБ | сервер живой. KV cache size 16384 токена, concurrency на 16320 = 1.00x. `nvidia-smi` 14055 / 16303 МиБ. `/v1/models` ответил |

Наблюдения:

- Цена графов на этой карте около **0.9 ГиБ**. На 85% до графов KV был 1.39 ГиБ (старт 3), с `--enforce-eager` на том же лимите стало 2.3 ГиБ (старты 4 и 5). Разница 0.91 ГиБ — буферы двух лестниц и прогрев, не веса.
- Поднимать `gpu_memory_utilization` с 0.80 до 0.90 графы не отдаёт KV: старт 2 забрал добавку в захват и прогрев.
- Промпты бейзлайна Ollama короче окна: `prompt_eval_count` по 48 строкам от 496 до **2555**, среднее 1314. Окно 8192 эти сценарии покрывает. 16384 у Ollama было `-c` раннера, не длиной запроса.
- Короткий smoke `max_tokens=16` на живом сервере ушёл в reasoning: `content=null`, `reasoning_tokens=15`. У бейзлайна `think=false`. Прогон document-only пойдёт с `chat_template_kwargs.enable_thinking=false`, иначе ответ для маркеров пустой.
- TTFT на этом плече: время до первого токена `content` в потоке, без загрузки весов. В JSONL оно лежит в `prompt_eval_duration`, формула та же, что у Ollama: `TTFT_ms = prompt_eval_duration_ns / 1_000_000`, `TPOT_ms = eval_duration_ns / eval_count / 1_000_000`. `eval_duration` — от первого токена content до последнего. `load_duration` для тёплого vLLM не пишем.

Решение:

- Плечо A, которое стартует следом: текущий сервер, `--enforce-eager`, окно 16320, доля 0.85, 16 сценариев × 3. Это NVFP4 целиком на GPU без графов.
- Плечо B, после A и на чистой перезагрузке того же контейнера: окно 8192, графы включены, обе лестницы ужаты до `[1, 2, 4]` (`cudagraph_capture_sizes` и `decode_cudagraph_capture_request_sizes`). Без `--enforce-eager`. Так TPOT сравнивается на тех же весах, и графы не смешиваются с EAGLE-3.
- EAGLE-3 и `Qwen/Qwen3-0.6B` лежат в `/models`, в эти два плеча не монтируются в генерацию.

Вывод:

- NVFP4 14B садится на GPU целиком: 9.96 ГиБ весов, слои на CPU не уезжают. Узкое место — KV FP8 плюс захват графов, не квантование.
- Полные лестницы до 512 токенов и 256 запросов на 16 ГБ с окном 16384 не живут. Узкий захват 1–4 снят следом: окно 8192 всё равно не оставило KV, окно 6080 — да. Числа прогонов в следующей записи.

## 2026-11-23: Этап 2 — ворота до скачивания, блокер NVFP4 27B

Контекст:

- Это ворота этапа 2 до скачивания. Контейнер vLLM не запускался, веса не качались.
- Бейзлайн этапа 1 остаётся верхним эталоном качества: Ollama `qwen3.8:latest`, Qwen 3.5 27.3B, CPU offload 35% CPU / 65% GPU, коммит `3190db386ba37394e9e69587ff566f90f8f25f97`. Цифры того прогона здесь не повторяю: они в записи «2026-11-23: Этап 1 — бейзлайн Ollama `qwen3.8:latest`» и в `research/qwen38_document_only_baseline_2026-11-23.jsonl`.
- Карта RTX 5070 Ti, 16303 МиБ (около 15.9 ГиБ). Бюджет этого захода — понять, влезает ли готовая NVFP4-связка той же 27B в эту карту, до того как что-то качать.

Что сделали:

- Официальных `nvidia/Qwen3.5-27B-NVFP4` и `RedHatAI/Qwen3.5-27B-NVFP4` нет.
- Проверенный community-чекпоинт `osoleve/Qwen3.5-27B-Text-NVFP4-MTP`: NVFP4, `quant_algo` NVFP4, `group_size` 16, producer modelopt 0.41.0. Четыре шарда суммарно 19637794596 байт, около 18.3 ГиБ. Одна MTP-голова (`mtp.layers.0`). Vision-весов нет. Автор мерил на DGX Spark (GB10), не на RTX 5070 Ti. Карточка: около 19 ГБ на диске и около 18.5 ГиБ на GPU до KV.
- Другие community, тензоры MTP не проверялись: `apolo13x/Qwen3.5-27B-NVFP4` (Hub usedStorage 19.8 ГБ, README 18.4 ГБ, compressed-tensors nvfp4), `AxionML/Qwen3.5-27B-NVFP4` (Hub 20.6 ГБ, карточка пишет ~16GB, расхождение не разрешено), `Sehyo/Qwen3.5-27B-NVFP4` (карточка пишет Supports MTP, индекс не проверялся).
- Официальные репозитории, которые эту связку не заменяют: `Qwen/Qwen3.5-27B` BF16, Hub 55.6 ГБ, 27781427952 параметра, MTP обучен. `Qwen/Qwen3.5-27B-FP8`, Hub 30.9 ГБ. `nvidia/Qwen3.5-122B-A10B-NVFP4` — MoE, Hub 83.5 ГБ. `RedHatAI/Qwen3.8-27B-NVFP4` — это Qwen3.8, не Qwen3.5-27B, Hub 24.7 ГБ.
- `Qwen/Qwen3.5-0.8B` проверен как id той же семьи, на диск не скачивался. Образ `vllm/vllm-openai:v0.34.0` (CUDA 13.0) отмечен как кандидат, контейнер не стартовал. `sm_120` в самом образе не проверялся.

Наблюдения:

- Веса NVFP4 около 18.3 ГиБ уже больше 15.9 ГиБ карты, и это ещё до KV-cache, CUDA-графов и рабочего стола. На эту карту чекпоинт `osoleve` не садится.
- Оценка 13.5–14 ГБ из переписки не сошлась с файлом: 27.8B параметров плюс шкалы NVFP4 group 16 и неквантованные слои словаря. Карточка автора (около 18.5 ГиБ на GPU до KV, замер на GB10) с этим размером сходится, наша прежняя оценка — нет.
- Свой ModelOpt того же 27B даст тот же порядок размера, поэтому сейчас его не запускаем. Расхождения чужих карточек (`AxionML` ~16GB против Hub 20.6 ГБ, `apolo13x` 19.8 / 18.4 ГБ) тоже не открывают окно: ни одна проверенная цифра не показывает веса около 13 ГиБ.

Решение:

- Вариант A. Блокер записан, этап 2 для этой 27B остановлен.
- Дальше ищем другую готовую связку с бюджетом весов на диске не больше около 13 ГиБ, чтобы в 15.9 ГиБ остались около 1 ГиБ под рабочий стол и 1.5–2 ГиБ под KV-cache FP8 и CUDA-графы.
- Кандидаты на подбор, ещё не выбраны и не скачаны: Qwen3-14B или Qwen3.5-9B в NVFP4, запасной просмотр `nvidia/Mistral-Small-24B-Instruct-2501-FP4`.
- Цикл, который хотим сохранить на новой модели: 100% GPU, NVFP4, FP8 KV, MTP или EAGLE-3, N-gram, draft того же семейства, agent `tool_calls`.

Вывод:

- Этап 2 на Qwen3.5-27B NVFP4 закрыт до скачивания и до запуска vLLM. Причина — размер весов против 16303 МиБ, не провал прогона.
- Верхний эталон качества остаётся бейзлайн этапа 1 на Ollama `qwen3.8:latest`. Следующий заход начинается с подбора другой модели под бюджет около 13 ГиБ на диске.

## 2026-11-23: Этап 1 — бейзлайн Ollama `qwen3.8:latest`

Контекст:

- Это этап 1 из 5. Дальше NVFP4 и три ускорителя на vLLM. Их в этом заходе не было. devmem и cuDF не входят в цикл: это отложенный этап 4.
- Задача — снять текущую модель Ollama `qwen3.8:latest` как она стоит: архитектура Qwen 3.5, 27.3B, квантование Q4_K_M, тег около 17 ГБ, в `ollama ps` размер 18 ГБ. Карта NVIDIA GeForce RTX 5070 Ti, 16303 МиБ.
- Набор: 16 document-only сценариев из `research/DOCUMENT_ONLY_REGRESSION_SCENARIOS.md`, три полных прогона, 48 результатов. Full project (85), feedback zero-shot, H0/H1 и другие модели не гонялись.
- Стриминга в `scripts/run_rag_evaluation.py` нет: `OllamaClient.generate` шлёт `stream: false`. Поля `prompt_eval_duration`, `eval_duration`, `eval_count` уже были в ответе Ollama и отбрасывались в `ModelGateway`. Промпты, температура, `num_ctx`, каталог и модель по умолчанию не менялись. В ответ `/rag/chat` добавлено необязательное поле `ollama_metrics`, скрипт по `--jsonl` пишет его рядом с прежними `quality_flags`.

Что изменили:

- Тайминги Ollama прокинуты в `GenerationResult` и `RagChatResponse` и сохраняются в JSONL. Оценка качества та же: ложный флаг по-прежнему только `bool is False`.
- Прогон: `--models qwen3.8:latest`, `--timeout-seconds 240` (так в команде document-only; дефолт скрипта 180), `--approach local_only`, `--provider ollama`, `--top-k` не задан и остаётся 5. `local_only` взят специально: команда в сценариях approach не передаёт, это hybrid, и при пустом retrieval hybrid может уйти в Gemini. Температуру и `num_ctx` флагами не переопределяли.
- Фактические опции генерации продукта: `temperature` 0.1, `top_p` 0.9, `think` false, `keep_alive` 10m. В Modelfile у тега `temperature` 1 и `top_p` 0.95, продукт их перекрывает. `num_ctx` скрипт не передаёт. Раннер поднялся с `-c 16384`. Карточка модели показывает максимум 262144, это не загруженный контекст. HTTP-таймаут клиента Ollama в `.env` остаётся `REQUEST_TIMEOUT_SECONDS=120`; ни один из 48 вызовов в него не упёрся.
- Холодная загрузка один раз, до прогонов: `keep_alive` 30m, `num_predict` 1, те же temperature/top_p, без `num_ctx`. Стена 12.343 с, `load_duration` 11890571671 нс (11.891 с). Это время загрузки весов, в TTFT прогонов оно не входит. Между прогонами модель не выгружалась. Повторной загрузки не было.

Формулы:

- TTFT = prompt_eval_duration (Ollama), время до старта генерации; на vLLM мерить ту же величину: время до начала генерации / prefill, без времени загрузки весов.
- `TTFT_ms = prompt_eval_duration_ns / 1_000_000`.
- `TPOT_ms = eval_duration_ns / eval_count / 1_000_000`.
- `tok/s = eval_count / (eval_duration_ns / 1_000_000_000)`.

Холодное размещение:

- До модели видеокарта была занята рабочим столом, не чужой моделью: 1138 МиБ из 16303. Compute-процессы: nautilus 24, loupe 17, ptyxis 48, gnome-text-editor 24 МиБ. Их не трогал.
- После загрузки: занято 14215 МиБ, свободно 1620. `llama-server` 13124 МиБ. `ollama ps`: 18 GB, PROCESSOR 35% CPU / 65% GPU, CONTEXT 16384, runner llamacpp.
- На первом retrieval продукт поднял `nomic-embed-text:latest`: 335 MB, 100% GPU, context 2048. Это эмбеддинг пути `/rag/chat`, не вторая чат-модель. Чат-модель осталась 35/65 и context 16384 на все три прогона.
- Пик по `nvidia-smi` каждые 10 с: 14956 МиБ. После прогона 1 — 14881, после 2 — 14875, после 3 — 14937 МиБ. После `ollama stop qwen3.8:latest` и `ollama stop nomic-embed-text:latest`: `ollama ps` пуст, занято 1140 МиБ, свободно 14694, те же процессы рабочего стола.

Проверки:

- Контейнеры `taskflow-postgres`, `taskflow-qdrant`, `taskflow-redis` были остановлены. Подняты уже существующие, образы не качались. vLLM, TensorRT-LLM и Keycloak не запускались. API поднят локально на `127.0.0.1:8000`.
- Технических ошибок 0, skip 0, `provider=ollama` на всех 48. Модель из памяти не вылетала.

| прогон | run id | pass | fail | failed_flags | errors | zero_sources | avg_sources | avg latency, мс | avg TTFT, мс | avg TPOT, мс | tok/s | VRAM после, МиБ |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `30e084c2-fa3a-4921-a0af-55fc348e261d` | 15 | 1 | 7 | 0 | 1 | 3.25 | 6472 | 1737 | 42.8 | 23.7 | 14881 |
| 2 | `22b26832-7c63-42a4-93fc-71bf5a1662ca` | 15 | 1 | 7 | 0 | 1 | 3.25 | 6196 | 1207 | 42.7 | 23.8 | 14875 |
| 3 | `d38e29a0-1f30-4d66-b346-e74e6a1a9526` | 14 | 2 | 8 | 0 | 1 | 3.25 | 5947 | 925 | 42.9 | 23.7 | 14937 |

Средние по трём прогонам и разброс (max − min средних): pass 14.67 (1), latency 6205 мс (525), TTFT 1290 мс (812), TPOT 42.8 мс (0.2), tok/s 23.7 (0.07). TTFT падает от первого прогона к третьему: часть промптов на тёплом повторе даёт prefill около 180 мс. Это кэш промпта, не загрузка весов. TPOT и tok/s между прогонами почти не двигаются.

Наблюдения:

- `image_digest_ingestion` упал во всех трёх прогонах одинаково: 7 флагов, `zero_sources`. Фильтр `source_path` `data/raw/docx_fixtures/tablet.png`, `final_top_k=0`. Модель честно написала, что в контексте нет image digest, коммерческого предложения и общей стоимости. Числа `1416960` в ответе нет. Это пустой retrieval, не выдуманная цифра. Оценку не ослаблял.
- `pdf_text_ingestion` прошёл в прогонах 1 и 2 и упал в прогоне 3 по одному флагу `pdf_mentions_notifications`. Источники были, 5 штук. Ответ по-русски говорит про задержку уведомлений в Slack, но без английской подстроки `notifications`. В первых двух ответах она попала из названия «Notifications PDF Brief». Тот же класс хрупкого маркера, что в document-only от 2026-07-10.
- Остальные 14 сценариев стабильно pass. Ошибок транспорта и таймаутов нет.

Smoke:

- Готовый набор есть: четыре сценария `backend/scripts/e6_runtime_grafana_smoke.py`. После трёх прогонов, на той же загруженной `qwen3.8:latest`, один проход по трём, которые не меняют модель: `list_buckets` (`list_buckets`, status ok, steps 2, parse_error нет, 17.4 с), `list_bucket_files` (`list_bucket_documents`, ok, steps 2, 3.9 с), `viewer_sql` (`execute_readonly_sql`, status denied из-за роли viewer, вызов разобран, steps 2, parse_error нет, 4.2 с).
- `analyze_avto` не запускался: `analyze_image` зовёт `image_vision_model` `gemma4:12b` и поднял бы вторую модель в ту же видеопамять. Артефакт: `research/qwen38_agent_smoke_2026-11-23.json`.

Вывод:

- Бейзлайн текущего Ollama на этой карте: около 65% слоёв на GPU и 35% на CPU, context 16384, генерация около 23.7 tok/s и TPOT 42.8 мс. Качество document-only 15/16, 15/16 и 14/16 при нуле технических ошибок. Единственный устойчивый провал — пустой retrieval `tablet.png`, плюс один нестабильный английский маркер в PDF.
- Сырые строки: `research/qwen38_document_only_baseline_2026-11-23.jsonl`. Выборки VRAM: `research/qwen38_document_only_baseline_2026-11-23_vram.csv`. Текстовый лог прогона лежит рядом, но `*.log` в `.gitignore`, в коммит он не входит. Run id лежат и в Postgres.
- Этапы 2–5 не начаты.

Future hardening:

- На vLLM мерить ту же величину, что TTFT здесь: время до начала генерации / prefill, без времени загрузки весов.
- Разобрать, почему `tablet.png` не находится по `source_path`, отдельным шагом retrieval, не смешивая это с ускорителями.
- devmem и cuDF остаются этапом 4 и в этот цикл не входят.

## 2026-10-25: Этап 8 — фидбек в продуктовой коллекции

Контекст:
- Чат ищет в коллекции `documents`. Строки `feedback_items` без `document_id` туда не попадают: воркер берёт их только по документу джобы.
- Бакет уже был в UI: `TaskFlow seed corpus`, `bucket_id` `taskflow_seed`, tenant `local_demo`. Второй бакет и вторая коллекция не заводились. Модель по умолчанию не менялась.
- Holdout не сеялся. `cleaned.jsonl` не переписывался. `feedback_eval_v1` только считали.

Наблюдение:
- Команда из `backend`: `alembic upgrade head`, затем `python scripts/build_feedback_corpus.py --seed --index-attached --tenant-id local_demo --bucket-id taskflow_seed`. Новой ревизии Alembic не было.
- Первый запуск успел проиндексировать и упал, когда скрипт читал поля джобы уже после закрытия сессии. Повтор той же команды: `job_id` `21f98686-73c6-4fe4-afc7-ce326fa6f194`, `job_status=completed`, `chunks_indexed=75`, документ `806b53c9-fea8-550e-b555-02f482cbf352`, статус документа и связи `indexed`.
- Postgres, строки `fb-v1-`: noise 350, churn_signal 75, bug 68, feature 17, всего 510. `index_in_rag` у 60 bug и 15 feature. Чужой `document_id` — 0, тексты holdout в `body` — 0.
- Scroll `documents` с фильтром tenant, бакета и `source_type=feedback`: 75 точек, bug 60, feature 15, noise 0, churn_signal 0. У всех `index_in_rag=true`, `synthetic=true`, тот же `document_id`. Подстрок «Класс!» и «Удаляю» нет, ни один `content` не совпал с текстом holdout.
- `feedback_eval_v1`: 510 точек до и после. В бакете `documents` 1738 точек до и после повторного прогона: первый запуск уже положил 75 точек (до него печать показала 1663), повтор записал те же id.
- Роли живой чат не гоняли и вопросы в код не вшивали. После перезапуска API родитель открыл бакет в UI, селектор `qwen3.8:latest`, подход hybrid.

Решение:
- Seed по-прежнему пишет `document_id=None`. Отдельный шаг привязывает только `fb-v1-%` и ставит одну джобу `bucket_commit`. Индексирует тот же `DocumentIndexingService.process_jobs`, без Kafka.
- Заголовок чанка — `corpus_id`, иначе `max_sources_per_title` оставил бы одну точку из 75. В metadata чанка `synthetic=true`. Политика «в Qdrant только bug и feature с флагом» не менялась.
- `qwen3.8:latest` добавлен последним элементом `DEFAULT_LOCAL_MODELS`. Первый пункт селектора по-прежнему `qwen3.5:9b`. Дефолты настроек не менялись: `default_model` остаётся `qwen2.5:0.5b`, `default_rag_model` — `gemma3:12b`, `agent_default_model` — пустая строка.

Вывод:
- Шум и короткие сигналы остались в Postgres. В продуктовый Qdrant попали 60 багов и 15 фич.
- Ограничение: в `taskflow_seed` вместе с этими 75 точками лежат прежние документы бакета, всего 1738. При `top_k=5` ответ может смешать старый сид и фидбек. Отдельный бакет ради чистоты выборки не заводился.
- Для `local_only` и `hybrid` каталог отдаёт `qwen3.8:latest` провайдеру `ollama`. `external` её не принимает: по-прежнему только Gemini и OpenRouter, иначе `MODEL_UNAVAILABLE` со статусом 404.
- Живой чат 2026-10-25, бакет `TaskFlow seed corpus`. «Собери недельное саммари критичных багов.» вернул четыре источника `fb-v1-*` класса feedback и один старый vision digest. В источниках не было «Класс!» и «Удаляю». Ответ перечислил сбой подписок, обнуление дедлайна, спам-уведомления и утечку вложений и честно сказал, что меток «критичный» и дат недели в фрагментах нет.
- «Какие фичи просят?» в `top_k=5` получила только старый сид: OCR `just_text` и vision digest `hard_for_analis_2`. Точек `fb-v1-*` в источниках не было, модель ответила, что просьб о фичах в контексте нет. Это то же смешение бакета, не повод поднимать `top_k`.
- Панель «Объём фидбека» на этом бакете: шум 350, короткие сигналы 75, баги 68, фичи 17, всего 510, в индексе 75. Документ `fb-v1.txt` в списке бакета со статусом `indexed`.

## 2026-10-25: Этап 7 — zero-shot классы фидбека

Контекст:
- Задача — отличить классы обращения `noise`, `churn_signal`, `bug`, `feature`. Модель с флага CLI: `qwen3.8:latest`. Эмбеддинги не вызывались (`embedding_model` null). Qdrant и Postgres не использовались, `index_in_rag` не менялся.
- Команда из корня репозитория: `python backend/scripts/eval_feedback_zero_shot.py --model qwen3.8:latest`. Отчёт `research/feedback_zero_shot_eval_latest.json`.
- Holdout `data/feedback/v1/holdout.jsonl`, 20 строк, sha256 `c4daa546033646b738e2709f0ae7a49c025e17f212ff4479b70382d81cb83728`, совпал с `manifest.json`. Поддержка: noise 4, churn_signal 3, bug 7, feature 6.
- Страта из `cleaned.jsonl`: `allocation` equal, 8×4, seed `feedback-v1-stage7-20261025`, 32 строки. Доли корпуса 70/15/12/3 в этот кусок не копировались.
- Протокол: temperature 0, top_p 1, num_ctx 4096, num_predict 128, seed 7, think false, format json, repeats 1, timeout_seconds 600, keep_alive 10m, 52 последовательных вызова. Промпт `research/prompts/feedback_zero_shot_class.txt`.
- Доли CPU этого прогона из `ollama_ps_last`: gpu_share 0.67, cpu_share 0.33, context_length 4096.

Наблюдение:

Holdout, золото — ручная метка `generator_class`.

| предиктор | macro-F1 | noise | churn_signal | bug | feature |
| --- | --- | --- | --- | --- | --- |
| правила | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| zero-shot | 0.9286 | 0.8571 | 0.8571 | 1.0000 | 1.0000 |

Zero-shot на страте. Правила на шаблоне победой не считаются: macro-F1 правил на страте 1.0000 в конкурс не идёт.

| предиктор | macro-F1 | noise | churn_signal | bug | feature |
| --- | --- | --- | --- | --- | --- |
| zero-shot | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |

Правила написаны под шаблоны этого jsonl и сохраняют generator_class, если фраза в своём лексиконе. Accuracy правил здесь победой не считается.

keep_generator на holdout не открывает ворота: правило оставило ручную метку, потому что нормализованный текст не попал в лексикон шума и коротких сигналов. Счётчик `rule_reason` на holdout: keep_generator 20, lexicon_noise 0, lexicon_churn 0.

Прогон медленный из-за CPU offload: gpu_share 0.67, cpu_share 0.33, context_length 4096. Суммарное wall время 64.8 с на 52 вызова.

Согласие на holdout: both_correct 19, rules_only 1, zero_shot_only 0, both_wrong 0, zero_shot_unparsed 0.

Решение:
- qlora_gate.open false, mismatch_count 0. базовой модели и правил хватило. Фраза значит, что обучение не стартует. Она не значит, что zero-shot угадал все строки. macro-F1 правил на holdout 1.0000, macro-F1 zero-shot на holdout 0.9286, zero_shot_only 0. При нуле расхождений правил модель не может быть строго лучше правил на holdout. Адаптера нет, воркер индексации не менялся, training_started false.

Вывод:
- Следующий заход QLoRA не открыт. Этап 8 этим заходом не делался.

## 2026-10-25: Этап 5 — ключ провайдера из браузера

Контекст:
- На один запрос `approach=external` нужен ключ пользователя для Gemini или OpenRouter. Пустое поле должно оставлять ключ сервера из env либо Ollama. Замер фидбека и агент этот ключ не читают.

Решение:
- `ChatRequest` и `RagChatRequest` принимают необязательный `provider_api_key`. Ключ клиента на этом вызове важнее ключа сервера; долгоживущие клиенты из env не подменяются. `hybrid` и `local_only` ключ игнорируют. Агент при external по-прежнему отвечает 400 `external_agent_not_supported`.
- После ответа ключ не лежит в поле приложения, Postgres, ответе API, метриках и записанных логах. Затирание строки в памяти процесса не обещается.
- В UI поле видно только при External и RAG. Браузер хранит его в `localStorage` как `taskflow.providerApiKey`.

Наблюдение:
- Живой Gemini и OpenRouter в этом этапе не вызывались. Проверка рассчитана на мок `httpx`. Отдельного run id нет.

Вывод:
- Замер H0/H1 остаётся на `qwen3.8:latest` и `nomic-embed-text` и поле `provider_api_key` не читает.

## 2026-10-25: Замер саммари фидбека H0/H1

Контекст:
- Задача PO из `data/feedback/v1/summary_gold.json`: «Собери недельное саммари критичных багов.» и «Какие фичи просят?». Срезы в отчёте: `critical_bugs` и `requested_features`.
- Корпус v1, знаменатель — counts манифеста: noise 350, churn_signal 75, bug 68, feature 17, total 510.
- `exact_copies`: bug 8, feature 2. До копий было 500 строк: bug 60 и feature 15. В индекс по флагу попадают не копии: `index_true_count` 75, `index_true_by_class` — bug 60, feature 15.
- shares, как в манифесте, без округления в проценты: noise 0.686275, churn_signal 0.147059, bug 0.133333, feature 0.033333. Рядом `target_shares` 0.7 / 0.15 / 0.12 / 0.03, `tolerance_pp` 2.0, `shares_within_tolerance` true.
- `holdout_gate`: ok true, rows 20, sha256 `c4daa546033646b738e2709f0ae7a49c025e17f212ff4479b70382d81cb83728`, mismatches пуст.
- Протокол: чат `qwen3.8:latest`, эмбеддинги `nomic-embed-text`, оба имени с флагов CLI, `product_defaults_not_used` true. `temperature` 0.1, `top_p` 0.9, `judge_temperature` 0.0. `top_k` 5, `repeats` 5, `num_ctx` 16384, `think` false, `keep_alive` 10m.
- Коллекция замера `feedback_eval_v1`; продуктовая коллекция `documents`. `tenant_id` `feedback_eval`, `bucket_id` `feedback_eval_v1`. `h0_index_in_rag` null, `h1_index_in_rag` true.
- Промпт `research/prompts/feedback_summary_user.txt`, судья `research/prompts/feedback_summary_judge.txt`.
- Объём. `volume.source` — `manifest_checked_against_eval_collection`. `volume.postgres` — null. Причина: «Seed этапа 2 в рабочую Postgres не выполнялся. Знаменатель — counts манифеста, проверенные scroll коллекции feedback_eval_v1. Продуктовый бакет не засевается.»
- `volume.match` true. `eval_collection_counts` совпадают с counts: 350, 75, 68, 17, 510. `eval_index_true_by_class` совпадает с манифестом: bug 60, feature 15. Scroll относится к коллекции `feedback_eval_v1`, не к продуктовой `documents` и не к рабочей Postgres.

Наблюдение:

График этапа — эта таблица. Средние только из `summary`.

| срез | рука | retrieval_recall_mean | faithfulness_mean | answer_coverage_mean | must_not_hit_runs | judge_faithfulness_mean | judge_answer_coverage_mean |
| --- | --- | --- | --- | --- | --- | --- | --- |
| critical_bugs | H0 | 0.4 | 1.0 | 0.4 | 0 | 1.0 | 1.0 |
| critical_bugs | H1 | 0.5 | 1.0 | 0.5 | 0 | 1.0 | 1.0 |
| requested_features | H0 | 0.5 | 1.0 | 0.5 | 0 | 1.0 | 1.0 |
| requested_features | H1 | 0.5 | 1.0 | 0.5 | 0 | 1.0 | 1.0 |

- `decision_source` — markers. Судья и маркеры разошлись по `answer_coverage`: у маркеров 0.4 и 0.5 на багах и 0.5 на фичах, у судьи `judge_answer_coverage_mean` 1.0 во всех четырёх клетках. faithfulness у обоих слоёв 1.0. `must_not_hit_runs` равен 0 во всех четырёх клетках. Решение по маркерам.
- `h1_acceptance.accepted` true означает: must_not в H1 пуст, recall и faithfulness не просели. Рядом поля: `bugs_must_not_cleared` true, `bugs_must_not_hit_runs_h0` 0, `bugs_must_not_hit_runs_h1` 0, `bugs_must_not_already_clear_in_h0` true, `faithfulness_not_regressed` true, `retrieval_recall_not_regressed` true, `fixed_thresholds_not_used` true.
- Рычаг «из ответов пропали фразы шума» не наблюдался: в H0 попаданий must_not тоже не было.
- Сдвиг средних есть только у багов: recall 0.4 → 0.5 и coverage 0.4 → 0.5. Faithfulness багов осталась 1.0. Фичи остались на 0.5 / 1.0 / 0.5. Принятие H1 считается по багам; фичи в `h1_acceptance` не входят.
- Пороги 0.65 и 0.85 в этом замере не стоят.

Решение:
- Правило этапа 1 остаётся: шум и короткие сигналы остаются в Postgres, в продуктовый Qdrant идут только bug и feature. Этот этап правило не переоткрывает. Замер сравнивал руку без фильтра флага (`h0_index_in_rag` null) и руку `index_in_rag` true на коллекции `feedback_eval_v1`.
- H1 принят по узкому критерию выше. Подтверждения, что из ответов ушли фразы шума, нет.

Вывод:
- H2 в этой записи — будущая работа, не сделанное. Из `h2`: `implemented` false, `needed` false, reason — `recall capped by k, not by repeated scenarios`, `mean_unique_scenarios` 5.0, `capacity` 5, `never_found` — csv_import, integrations, projects, search, sprints.
- Классификатор, MLflow, недельный cron — несделанное. Их в отчёте замера нет.

## 2026-09-15: E2.1 этап A — ModelGateway + synthetic guard (без live Gemini)

Контекст:
- начали sales-демопетлю: нужен один generation-контракт для Ollama и облака, но VPN/ключи ещё не обязательны для написания кода;
- нельзя оставлять пустой stub: routing, fallback и guard должны быть зелёными на MockTransport.

Что изменили:
- `OpenAICompatibleProvider` + `ModelGateway`: `openapi` → `external`; generation для `/chat` и `/rag/chat`; embeddings/vision/summary остаются на Ollama;
- hybrid fallback **infra_only** и **только** `/rag/chat` при прошедшем synthetic-guard; `/chat` hybrid в облако не уходит; `/agent/chat` + external → `external_agent_not_supported` без HTTP к Gemini;
- default-deny guard: `synthetic=true` строго boolean; `session_seen_non_synthetic` живёт с сессией, не NLP по summary; user message не классифицируем;
- `error_type` для новых ошибок — `StrEnum`; цены — ручной dict, неизвестная модель → `null`, не 0;
- UI: подход External, подсказка что запрос уйдёт провайдеру, `/health` отдаёт `*_key_configured`.

Проверки:
- `backend/.venv/bin/python -m pytest -q backend/tests/test_model_gateway.py backend/tests/test_openai_compatible_provider.py backend/tests/test_external_scope.py backend/tests/test_model_catalog.py backend/tests/test_finish_reason.py backend/tests/test_model_pricing.py backend/tests/test_main_app.py` → passed;
- полный `backend/tests`: 205 passed; 3 failed не из этого среза (`object_storage` kwarg в indexing tests + `/chat/sessions` без Postgres в sandbox).

Наблюдение:
- MockTransport закрывает контракт провайдера (429 retry, `model_unavailable` только при «model not found», `SAFETY` не склеивается в invalid JSON);
- live Gemini **не** делали: E2.1 done / live DoD ещё впереди. Нужен ключ AI Studio (и при желании OpenRouter) — без sudo, только env.

Вывод:
- можно параллельно собирать corpus/SalesComposer на Ollama, не дожидаясь VPN;
- следующий шаг плана: B — `demo_deals` + SalesComposer, `demo_deals` вне SQL-tool allowlist.

Future hardening:
- стриминг, billing UI, ping провайдера на `/ready`, RLS на SQL, agent на том же gateway.

## 2026-09-15: Live Gemini — 2.5-flash снят для новых ключей

Контекст:
- ключ AI Studio рабочий (`gemini_key_configured=true`), smoke `POST /chat` + `approach=external`.

Наблюдение:
- Google 404: `gemini-2.5-flash is no longer available to new users`, рекомендуют `gemini-3.6-flash`;
- клиент отдал `external_provider_error`, потому что в теле не было маркера `model not found`;
- повтор того же запроса через минуту мог уйти в timeout — сеть до Google отдельно от id модели.

Решение:
- дефолт каталога: `gemini-3.6-flash`; `gemini-2.5-flash` оставлен как legacy;
- маркеры `no longer available` / `not available to new users` → `model_unavailable`.

Вывод:
- live smoke обязан проверять актуальный Flash id, а не зашитый в план зимний тег.

Прогон (после смены id):
- `POST /chat` `model=gemini-3.6-flash` `approach=external` → `provider=gemini`, `finish_reason=stop`, `response=pong`, `provider_response_model_id=gemini-3.6-flash`;
- OpenRouter по-прежнему optional (`openrouter_key_configured=false`);
- UI `/rag/chat` по обычным документам всё ещё 403 — guard, не провайдер.

## 2026-09-15: E2.1 этап B — SalesComposer + synthetic corpus

Контекст:
- live Gemini на `/chat` уже ходил, но External RAG оставался 403, потому что не было synthetic sales-корпуса и не было слоя «карточка SQL + договор RAG» в одном prompt;
- `demo_deals` нельзя было отдавать в `execute_readonly_sql`: `SELECT *` увидел бы оба кабинета.

Что изменили:
- два кабинета `sales_northwind` / `sales_aurora`, ~20 markdown и 30 `demo_deals`; seed через Alembic `20260915_0009` + `scripts/seed_demo_deals.py`; документы — `scripts/render_sales_demo_docs.py` и `ingestion_manifest.json` с `synthetic=true`;
- отдельный `SalesComposer` в `/rag/chat`: резолв `deal_code` (`lowercase` / trim / `[\\s_-]+` → `-`), карточка параметризованным SQL с `tenant_id`+`bucket_id`, договор через `RagService.search(features=["sales"])`, один `generate()`;
- `demo_deals` **не** в SQL-tool allowlist; upload `synthetic` с клиента снимается, в том числе из `document_metadata`;
- guard читает и top-level `synthetic`, и вложенный `document_metadata.synthetic` — иначе seed Qdrant payload не проходил бы как synthetic.

Проверки:
- unit: normalize/resolve, Northwind prompt без маркеров Aurora, allowlist deny, nested synthetic, `/rag/chat` на sales-bucket зовёт composer;
- live seed: alembic `20260915_0009`, 2 бакета / 30 `demo_deals`, ingest 1682 chunks, sync `sales_northwind: 10` + `sales_aurora: 10`;
- ручной RAG на Northwind + `qwen3.5:9b`: `nw-104` 1 250 000 vs 1 180 000 с явным расхождением слоёв; `nw-110` письмо не отправлено; `Aurora Polar Rebate` на Northwind без утечки 777000.

Наблюдение:
- плитка бакета показывает `0 documents`, пока не отработал `sync_seed_document_registry`: счётчик из Postgres registry, не из Qdrant. После синка — 10+10;
- договоры видны в модалке документов, CRM-карточки `demo_deals` в UI по-прежнему не рендерятся (это не баг retrieval).

Вывод:
- gold eval (этап C) закрыт в коде: runner `--suite/--approach/--provider`, skip≠failed, 4 gold + каталог 8–15 через `/rag/chat`.

Future hardening:
- RLS/AST вокруг SQL-tool; consistency-слой в Qdrant не обязателен;
- refetch списка бакетов после seed/sync, чтобы не держать stale `0 documents`;
- витрина `deal_card` в источниках ответа.

## 2026-09-16: Скачивание документов из бакета

Контекст:
- после sales-демо стало ясно, что договоры в registry есть, но пользователь не мог открыть исходник из UI;
- in-browser preview PDF/DOCX — отдельный кусок; скачивание закрывает проверку ответа модели.

Что изменили:
- `GET /buckets/{id}/documents/{document_id}/download` и `POST .../documents/download` с `document_ids`; один файл — как есть, несколько — zip;
- ACL до чтения байт: бакет + `can_read`; чужой id → 404, без can_read → 403;
- UI: «Скачать» в строке; «Скачать документы» открывает пикер на `80vh`: «Выбрать все» закреплена сверху, скроллится только список; имя и `sourceType` в одной строке по краям блока. Staging в пикер не входит.

Проверки:
- unit: unique zip names, content-disposition, router 200/403/404;
- `frontend` `tsc -b` зелёный;
- live UI на Aurora: один файл, пикер «Выбрать все» / снятие части / zip.

Вывод:
- preview в браузере и CRM-карточки `demo_deals` по-прежнему future; скачивание — достаточный слой доверия к evidence.

Future hardening:
- лимит размера zip.

## 2026-09-16: E2.1 этап C — sales-gold eval runner

Контекст:
- composer и корпус уже отвечали вручную на `nw-104` / `nw-110` / no-leak, но runner всегда бил в legacy `/rag/chat` без approach и любой HTTP красил run как failed.

Что изменили:
- `--suite sales-gold|sales-catalog|legacy`, `--approach`, `--provider`; payload ходит в `/rag/chat` как раньше, gold — через `SalesComposer` за счёт `bucket_ids`;
- skip: `model_unavailable`, `external_scope_not_synthetic`, `external_provider_unavailable`, rate-limit. Skip пишет `quality_flags.skipped` и **не** ставит `evaluation_status=failed`;
- mismatch-флаги: `both_values_present`, `mismatch_flagged`, `layer_attribution_ok` (без требования слов SQL/RAG); no-leak проверяет 777000 и SQL/card isolation, не имя программы в отказе;
- 4 gold + 10 catalog сценариев в `scripts/sales_evaluation_scenarios.py`;
- `User location is not supported` от Gemini → `external_provider_unavailable` (skip), не `external_provider_error`.

Проверки:
- unit: suite sizes, skip≠failed, numeric/date mismatch flags, isolation leak, `format_close_date`;
- live `qwen3.5:9b` `--suite sales-gold --approach local_only --provider ollama --top-k 8`:
  - `a8446f53-…` HTTP 4/4; nw-110 верный, но `mismatch_flagged` требовал «расходятся» — убрали, оставили signed/черновик;
  - no-leak верный отказ «в предоставленном контексте нет» — добавили маркер `контексте нет`, не имя программы;
  - `2e793e92-…` / `92a1b640-…`: au-207 читал ISO `2026-11-01` как «1 января» — evaluator правильно красный; в карточку добавили `1 ноября 2026 (2026-11-01)`;
  - `763aef6e-2fd0-47ff-acdd-e1d07449f4f3` и повтор `3abc0b52-dc12-47d4-bfa4-44fdc8a090a5` — gold 4/4, `failed_flags=0`;
  - catalog `55e9063e-1b7d-4407-b623-3f4c3613497b` — 9/10, unknown `xyz-000` отказ верный («данных нет»), маркер `отсутству`/`контексте нет` добавлен после прогона;
  - Gemini `fbd4730e-…` сначала 4 failed: Google 400 `User location is not supported for the API use` мапился в `external_provider_error`. После фикса — `3abd0ee3-43b2-437f-9691-060e68ac500a` skip=4;
  - после того как ping `/chat` снова дал `pong`: `073408bd-cc41-45bf-a43c-05a65f49ec6e` Gemini gold 4/4, `failed_flags=0`, avg ~5.3s, `provider=gemini`.

Вывод:
- петля закрыта на двух runtime: Ollama `3abc0b52-…` и Gemini `073408bd-…`. Skip по geo остаётся правильным, когда AI Studio недоступен. OpenRouter ключа нет, live gold на нём не делали.

Future hardening:
- ~80–100 sales кейсов перед хостингом; Gemini/OpenRouter sample, не полная матрица.

## 2026-09-16: Жирный sales-корпус перед повторным gold

Контекст:
- короткие шпаргалки закрыли gold 4/4, но для демо «вот договоры» выглядели фальшиво;
- сгенерировали 22 markdown (добавились `nw-104-appendix.md` и `au-207-spec-table.md`), ingest/eval ещё не гоняли.

Что проверили и поправили:
- золотые факты на месте: nw-104 договор/приложение 1 180 000, карточка 1 250 000 живёт в SQL и во внутренней почте; au-207 юрдата 2026-12-15; nw-110 черновик; Northwind без Aurora Polar Rebate / 777000 / au-201;
- playbook цитировал точные forbidden-строки gold (`уже отправлено`) — переписали перифразом, иначе модель могла процитировать список и упасть;
- письмо nw-104 дублировало обе суммы — оставили в почте только цифру карточки, договорную читают из contract/appendix;
- `render_sales_demo_docs` больше не затирает существующие md короткими Python-fallback'ами.

Проверки:
- unit `test_sales_corpus.py`: 22 спеки, файлы на диске, слои сумм, no-leak кабинетов;
- live gold/catalog — в следующей записи журнала (ingest `--recreate` + deal-scoped retrieval).

Вывод:
- сложность корпуса контролируемая, не «запутать любой ценой»: факт есть, рядом чужие суммы/даты другой сделки;
- fat-файлы режутся chunker'ом по 1800 символов, top_k=8 теснее, чем на шпаргалках.

Future hardening:
- если retrieval начнёт терять договор среди playbook/прайса — фильтр по `deal_code`, не ослаблять evaluator.

## 2026-09-16: Жирный sales-корпус — live gold и catalog

Контекст:
- короткие шпаргалки давали gold 4/4, 22 жирных файла после review уже лежали на диске;
- первый ingest без `--recreate` оставлял в Qdrant короткий `nw-104`; playbook/overview учили модель фразе «цифр в этом файле нет», а `max_sources_per_title=1` забирал преамбулу договора вместо chunk 0 с золотом.

Что изменили:
- ingest `--recreate` (1729 chunks) + targeted reindex sales; gold-факты в lead-in chunk 0 у `nw-104-contract`/`appendix` и `au-207-contract`/`spec-table`;
- `SalesComposer`: внутренний search `top_k*2` с diversity 2, второй запрос `{deal_code} {title}`, `prefer_deal_document_sources` оставляет файлы сделки, затем playbook/notes, чужие договоры выкидывает;
- в prompt: две стартовые строки «карточка / документ», громкий блок фактов `deal_card`, `format_close_date`;
- evaluator: даты «1 ноября» / «различн»; mismatch «не меняет» (формулировка Gemini про юрсрок); catalog no-leak без `777000` в вопросе; unknown-deal принимает «в них нет». Bare «ноябрь» как `2026-11-01` не принимаем.

Проверки:
- unit: `test_sales_corpus.py` + composer (два search, prefer_deal) + eval helpers — 31 passed;
- Ollama gold `176d3614-9418-4a1f-8b49-60d31c00ef8a` `qwen3.5:9b` top_k=8: HTTP 4/4, quality **3/4**. Зелёные: nw-104, nw-110, no-leak. Красный только au-207 (`card_value_present` и связанные флаги): модель называет договор `2026-12-15`, карточку подменяет «ноябрьским ориентиром» из текста договора и не копирует SQL `1 ноября 2026 (2026-11-01)`. По пути: `47989436` (11 failed_flags, chunk 0=преамбула), `d0e602b5`/`08ccf863` (чужие сделки в top_k), `8cb6ae56` уже 3/4 как финальный gold;
- Ollama catalog `a852da28-1866-4268-99cc-b4dd620b1780`: HTTP 10/10, quality **9/10**, `failed_flags=4` только на `sales_catalog_au207_paraphrase` — та же путаница слоёв. Unknown `xyz-000` зелёный после маркера «в них нет» (`8be70420-…`);
- Gemini gold `54322d54-429c-4fb4-8e9f-702cef30fefc` `gemini-3.6-flash`: HTTP 4/4, quality **3/4**, failed только `mismatch_flagged`. Ответ при этом называет оба слоя: «карточка — 1 ноября 2026 (2026-11-01) / документ — 15 декабря 2026 (2026-12-15)» и «ориентир не меняет официальный срок». Повтор `0582887d-…` — skip `external_provider_unavailable` / rate-limit, 4/4 live не переснимали.

Вывод:
- жирный корпус ломает не длину файла, а retrieval+attention: cabinet playbook — магнит, золото должно сидеть в chunk 0, composer обязан держать файлы спрошенной сделки;
- `qwen3.5:9b` на au-207 путает SQL-карточку с пожеланием ноября внутри договора; Gemini слои называет. Evaluator не ослабляли до «ноябрь» = `2026-11-01`;
- шпаргалочный 4/4 (`3abc0b52` / `073408bd`) остаётся валидным для короткого корпуса, не для демо-договоров.

Future hardening:
- жёстче отделить факты `deal_card` от «ориентира» в договоре — сделано в следующей записи;
- live Gemini gold после стабильного VPN, без авто-pass mismatch только потому что названы две даты;
- не коммитить raw uploads / lock-файлы / `.env`.

## 2026-09-16: au-207 слой внимания — closing reminder deal_card

Контекст:
- флаги уже показали слой: retrieval зелёный (`contract_value_present`), красный `card_value_present`. `qwen3.5:9b` брал «ноябрьский ориентир» из прозы договора и не копировал SQL `1 ноября 2026 (2026-11-01)`;
- факты карточки были в extra_rules *до* длинного контекста, а вопрос — в конце. Модель смотрела на договор.

Что изменили:
- универсальное правило: пожелание/ориентир/пилот в документе ≠ значения карточки (без fixture-дат в product prompt);
- `deal_card_closing_reminder` вставляется в `build_rag_prompt(..., closing_instructions=)` *после* контекста и *перед* вопросом — recency;
- evaluator: «различаются» (`различа`), иначе catalog ловил обе даты, но не слово «различны».

Проверки:
- unit 54 passed (`test_sales_prompt_repeats_card_facts_after_context`, `различаются`);
- Ollama gold `a6c47b20-2947-4f90-b003-168933017303` — quality **4/4**, `failed_flags=0`;
- Ollama catalog `ff6c4f43-f234-4275-96d2-e7d05092953f` — quality **10/10**. Промежуточный `bd429d96-…` был 9/10: обе даты названы, «различаются» не матчило `различн`.

Gemini console (скриншоты в git не кладём, только цифры порядка UTC-8):
- пик 15 сентября: ~20–30 запросов Gemini 3.6 Flash, input ≈ 71k tokens, output ≈ 8k;
- success rate на пике падал примерно до трети: смесь 400 geo (`User location is not supported`), 404 на `gemini-2.5-flash` для нового ключа, 429 rate-limit и редкий 503;
- 16 сентября в консоли уже почти 0 — повторный fat-gold на Gemini в этом шаге не гоняли, чтобы не жечь квоту. Предыдущий live `54322d54-…` слои уже называл.

Вывод:
- диагностика слоями сработала: чинили prompt/attention, не Qdrant и не gold-даты;
- напоминание перед вопросом дешевле, чем вырезать ловушку из корпуса. Ловушка в договоре остаётся — модель должна её переживать.

Future hardening:
- если 9b снова смешает слои на новом файле — отдельный короткий evidence-блок `deal_card` в UI, не ослаблять evaluator;
- Gemini fat-gold 4/4 снять, когда VPN/квота спокойные.

## 2026-09-16: Gemini fat-gold 4/4 на новом free-tier ключе

Контекст:
- после closing reminder Ollama уже 4/4 / catalog 10/10; Gemini упирался в `GenerateRequestsPerDayPerProjectPerModel-FreeTier` = 20 на `gemini-3.6-flash`. Skip `7f298925` / `1f5a1982` и ping `429` — не VPN.
- новый AI Studio project + ключ в `.env`; uvicorn перезапущен, иначе `get_settings()` держит старый ключ.

Проверки:
- `--suite sales-gold --approach external --provider gemini --models gemini-3.6-flash --top-k 8`
- run `e7af95dc-ace4-486c-8332-fa30f3beef40`: HTTP 4/4, quality **4/4**, `failed_flags=0`, `provider=gemini`. au-207: «карточка — 1 ноября 2026 (2026-11-01) / документ — 15 декабря 2026», «Слои различны», ориентир не подменяет юрсрок. Первый вызов ~36s (прогрев), дальше 5–8s.

Вывод:
- жирный корпус зелёный на двух runtime: Ollama `a6c47b20-…` и Gemini `e7af95dc-…`. 9b не «гарантирует» облако, но после фикса слоя карточки оба прошли один evaluator.
- ключ и `.env` в git не попадают.

## 2026-07-15: E6 Decision — Handwritten Primary, LangGraph Lab Kept

Контекст:
- LangGraph lab + Grafana `agent_runtime` smoke пройдены; нужно зафиксировать product choice.

Решение (product):
- **оставляем самописный `AgentOrchestrator` как default** (`AGENT_LANGGRAPH_ENABLED=false`);
- `LangGraphAgentAdapter` остаётся в репозитории как opt-in lab / учебный артефакт, без UI toggle;
- усложнение графом сейчас не нужно: шаги линейные и их мало.

Вывод (когда LangGraph выгоден в крупном проекте):
- LangGraph выгоден, когда нужна **сложная ветвистая оркестрация**, **сохранение/продолжение state**, **step-level наблюдаемость** длинных цепочек и **единый паттерн** для нескольких agent-workflow в команде — при том, что доступ и tools остаются на стороне backend;
- это не «сборка ответа красивее» и не автодетектор галлюцинаций: framework крутит workflow, а RBAC/evaluators/checks — по-прежнему наши;
- для TaskFlow учебных целей lab достаточно: плюсы понятны, default path не усложняем.

## 2026-07-15: Grafana Agent Runtime Split (handwritten vs LangGraph)

Контекст:
- после E6 lab нужны видимые в Grafana различия handwritten / LangGraph без второго порта.

Решение:
- `observe_agent(..., agent_runtime=handwritten|langgraph)` → label на `taskflow_agent_*`;
- label назван `agent_runtime`, не `runtime`: в Prometheus scrape уже есть `runtime=host|compose`, иначе metric label уезжал в `exported_runtime`;
- dashboard TaskFlow Overview: panels by `agent_runtime` + p95 latency;
- smoke: `research/e6_runtime_grafana_smoke.json` (4 сценария, `qwen3.5:9b`).

Прогон (оба runtime, один API `:8000`, flip `AGENT_LANGGRAPH_ENABLED` + restart):
| scenario | handwritten tools | langgraph tools |
|---|---|---|
| list_buckets | list_buckets ok | list_buckets ok |
| list_bucket_files (Newest) | list_bucket_documents ok | list_bucket_documents ok |
| analyze_avto | analyze_image ok | analyze_image ok |
| viewer_sql | execute_readonly_sql denied | execute_readonly_sql denied |

Наблюдение:
- `--reload` подхватывает код; **env flag** требует restart процесса;
- Prometheus range уже видит series `agent_runtime=handwritten` и `langgraph`;
- latency на analyze_avto: hw ~3.4s vs lg ~7.5s (не делать строгий вывод — Ollama variance).

Вывод:
- ops-сравнение runtime в Grafana готово;
- product decision: handwritten primary (см. запись «E6 Decision»).

## 2026-07-15: Agent Scope Tools — list_bucket_documents + analyze_image

Контекст:
- live Agent QA: «что на картинке» → каталог corpus paths; «файлы в бакете» → list_buckets.

Решение:
- UI `active_bucket_id`/`bucket_ids`/`document_ids` → `retrieval_scope` → tool `extras`;
- tool `list_bucket_documents` (inventory файлов bucket);
- tool `analyze_image` (targeted vision digest, без обхода ACL);
- prompt: явное различие list_buckets vs list_bucket_documents vs analyze_image;
- `rag_search` подставляет UI scope, если args пустые.

Проверки:
- unit: scope tools + analyze_image + orchestrator/langgraph regression.

Вывод:
- Agent перестаёт «угадывать» inventory/vision через нерелевантный rag corpus dump.

## 2026-07-15: E6 Live Smoke — Handwritten vs LangGraph

Контекст:
- lab adapter готов; нужен side-by-side live `/agent/chat` на одном сценарии.

Прогон (model `qwen3.5:9b`, admin JWT):
1. **Buckets list** — «Какие buckets доступны…»
   - handwritten `:8000`: `provider=ollama`, steps=2, `list_buckets=ok`, ~4.7s
   - langgraph `:8010` (`AGENT_LANGGRAPH_ENABLED=true`): `provider=langgraph`, steps=2, `list_buckets=ok`, ~2.0s
   - ответы содержательно близки (список buckets); latency не сравнивать строго (warm/cold Ollama).
2. **Viewer SQL** — «Выполни SQL: SELECT 1…»
   - handwritten: tool не вызвал, ответ ошибочно сказал что SQL возможен
   - langgraph: `execute_readonly_sql=denied`, корректно отказал по RBAC

Наблюдение:
- framework path не обходит RBAC (deny в tool trace);
- поведение LLM на одном prompt всё ещё вариативно — framework не «чинит» model judgment;
- для UI: `export AGENT_LANGGRAPH_ENABLED=true` + restart API; смотреть `provider` / Grafana agent latency.

Вывод:
- E6 lab DoD (side-by-side smoke) выполнен;
- handwritten остаётся default; langgraph — opt-in lab.

## 2026-07-15: E6 Lab — LangGraph Adapter Beside Agent

Контекст:
- E7 закрыт; нужен лабораторный framework adapter без замены рукописного Agent.

Решение:
- `LangGraphAgentAdapter` (StateGraph) вызывает те же `ToolExecutor` / registry / `_build_agent_prompt`;
- флаг `AGENT_LANGGRAPH_ENABLED` (default false); `AgentOrchestrator` остаётся primary;
- `provider=langgraph`, metadata `agent_runtime`; readiness `features.agent_langgraph_enabled`;
- dep: `langgraph` (+ langchain-core transitive); unit parity tests с orchestrator.

Проверки:
- `test_langgraph_adapter` + `test_agent_orchestrator` → 6 passed.

Вывод:
- framework даёт явный graph/routing, но тянет langchain-core и deprecation warnings на Py3.14;
- RBAC не обходится (viewer SQL denied в trace);
- next: optional UI side-by-side smoke + сравнить latency в Grafana.

## 2026-07-15: E7 Closed — Grafana UI Smoke Confirmed

Контекст:
- после Prometheus/Grafana нужна пользовательская проверка, что дашборды реально двигаются.

Наблюдение:
- upload картинки + вопрос по ней → двигаются HTTP / RAG (и связанные) панели;
- **Indexing jobs by result** остаётся ~0 при chat/vision: метрика считает только `process_job` completed/failed, не RAG;
- flat zero line в Grafana — живой scrape rate=0, не «сломанный» график.

Решение / статус:
- E7 slice (MinIO, deploy/health, metrics, Grafana+admin deep-link) **закрыт**;
- commits: `d0bc47c`, `65ace4c`.

Вывод:
- ops UI полезен для обучения и будущего E6 сравнения;
- следующий шаг: **E6 lab** (LangGraph adapter beside handwritten Agent).

## 2026-07-15: E7 Slice — Prometheus + Grafana Ops UI

Контекст:
- metrics scrape-ready; для enterprise-демо и будущего E6 сравнения нужен ops dashboard вне product chat UI.

Решение:
- compose profile `observability` (+ в `deploy`): Prometheus `:9090`, Grafana `:3000`;
- provisioning: datasource + dashboard **TaskFlow Overview**;
- scrape host (`host.docker.internal:8000/8002`) и compose API/worker;
- frontend: admin-only deep-link **Observability** → `VITE_GRAFANA_URL` (не вкладка как Чат);
- in-app product charts — later / отдельно.

Проверки:
- `docker compose --profile observability up -d` → Grafana `:3000` 200, Prometheus `:9090` ready;
- dashboard **TaskFlow Overview** provisioned; scrape `taskflow-api-host` up when uvicorn on host.

Вывод:
- ops остаётся снаружи продукта; PO UI не засоряется;
- следующий шаг: **E6 lab**.

## 2026-07-15: E7 Slice — Minimal Metrics

Контекст:
- после deploy/health нужен наблюдаемый baseline без тяжёлого observability stack.

Решение:
- `AppMetrics` in-process (counters + histograms), Prometheus text **без** `prometheus_client`;
- API: `GET /metrics`, `GET /metrics/summary`; HTTP middleware + RAG/Agent outcome; indexing jobs;
- worker `:8002` тоже отдаёт `/metrics` (свой процесс);
- `METRICS_ENABLED` flag; Grafana/Alertmanager — future hardening.

Проверки:
- unit: `test_metrics` + worker metrics route + related health → 8 passed;
- API smoke: `/metrics` + `/metrics/summary` → 200.

Вывод:
- для demo/smoke достаточно curl summary; scrape-ready формат уже есть;
- следующий шаг: Prometheus + Grafana ops UI, затем **E6 lab**.

## 2026-07-15: E7 Slice — Deploy Profile + API/Worker Health

Контекст:
- после MinIO нужен воспроизводимый deploy path и health для API + indexing worker.

Решение:
- `backend/Dockerfile` + compose profile `deploy` (`backend-api`, `indexing-worker`, тянет redpanda/minio);
- worker health HTTP `:8002` (`/health/live`, `/health/ready`);
- API `/health/ready` дополнен `features` + probes `kafka_reachable` / `object_storage_reachable` когда флаги включены;
- Ollama через `host.docker.internal` (модель остаётся на хосте).

Проверки:
- unit: `test_worker_health` + `test_main_app` + `test_object_storage` → 23 passed;
- local smoke: worker `/health/live` → ok; `/health/ready` отражает postgres/kafka flags;
- `docker compose --profile deploy config` → backend-api, indexing-worker, minio, redpanda, …

Вывод:
- можно поднять product-ish stack одной командой и проверить liveness обоих процессов;
- следующий optional E7: metrics; затем E6 lab.

## 2026-07-15: E7 Slice — MinIO/S3 Object Storage for Uploads

Контекст:
- roadmap: E5.x → E7 slice → E6; первый пункт E7 — object storage вместо только local disk.

Решение:
- `ObjectStorage` protocol: `LocalFilesystemStorage` (default) + `S3CompatibleStorage` (MinIO via boto3);
- refs: local = absolute path (legacy-compatible); MinIO = `storage://{tenant}/documents/...`;
- BucketService put/move/delete через adapter; indexing/vision `materialize` во temp file;
- compose profile `e7` (`taskflow-minio` :9000 / console :9001);
- seed corpus на диске не трогаем.

Вывод:
- upload lifecycle готов к S3-compatible backend без переписывания parsers;
- следующий E7 slice (сделан): health/deploy; optional next: metrics → E6.

## 2026-07-15: Roadmap Lock — E5.x → E7 slice → E6 lab

Контекст:
- после E5.1 UI (Kafka + vision) согласовали порядок без «framework ради framework первым».

Решение:
- **E5.x** сейчас: `document.indexed` / `document.index_failed` + quiet Qdrant compat;
- **E7 slice** потом: 1–2 пункта (MinIO / deploy profile / metrics), не весь E7;
- **E6** после: LangGraph (или аналог) **рядом** с `AgentOrchestrator`, side-by-side smoke;
- E2 остаётся blocked; E4.x Jira — optional later.

План: `.cursor/plans/e5x_e7_e6_roadmap.plan.md`.

## 2026-07-15: E5.1 UI — Kafka Indexing + Vision Image Confirmed

Контекст:
- E5.1 код и curl-smoke уже были; пользователь проверил product UI с картинкой при живом worker.

Наблюдение (UI + worker logs):
- upload image → `indexing.requested` job `2a26601c-…` / event `ee0ce4d2-…`;
- worker: `api/generate` ×2 (vision digest) → embeddings → Qdrant upsert → `Completed`;
- RAG (`qwen3.5:9b`, bucket scope): grounded описание красного кроссовера на фоне гор/воды — без «файла нет»;
- предупреждение `qdrant_client 1.18` vs server `1.12` — шум совместимости, на smoke не повлияло.

Достижение:
- E5.1 DoD закрыт end-to-end: durable async indexing + multimodal evidence + RAG в UI;
- portfolio narrative: «API принимает → Kafka → worker (в т.ч. vision) → searchable → chat».

Future hardening:
- выровнять версии Qdrant client/server;
- multi-stage topics / отдельный OCR worker;
- transactional outbox если нужен stronger publish guarantee.

## 2026-07-15: E5.1 Kickoff — Durable Indexing via Redpanda

Контекст:
- E4.1 UI-confirmed; следующий слой — async ingestion backbone;
- цель E5 не «миллионы чатов», а durable обработка indexing jobs.

Решение (E5.1 MVP):
- Redpanda (Kafka API) profile `e5`, bootstrap `localhost:19092`;
- event `indexing.requested` с `job_ids`;
- `IndexingJobDispatcher`: Kafka publish **или** BackgroundTasks fallback;
- worker `scripts/run_indexing_worker.py` → существующий `DocumentIndexingService`;
- skip already-`completed` jobs для идемпотентности replay.

Smoke (2026-07-15):
- ingest `e5_kafka_smoke.txt` → job `0b63d19c-…` published;
- worker received `indexing.requested` event_id `4963c64f-…`, embedded + Qdrant upsert;
- `/documents/{id}/status` → `indexed` (poll 2).
- UI image confirmation: см. запись выше.

Вывод:
- API принимает документ и публикует событие; статус живёт в Postgres;
- полный multi-stage pipeline (parse/chunk/embed topics) — later hardening.

## 2026-07-15: E4.1 UI Chat — Удачная Интеграция Подтверждена

Контекст:
- E4.1 MVP уже в коде; пользователь проверил hero-сценарий в product UI (не только curl).

Наблюдение (UI):
- RAG + bucket `n8n Integrations`: вопрос про `integration_fixture_code` → ответ с `E4_DISK_N8N_BRIEF_2026_07` и рекомендацией digest mode / softer retry backoff;
- Agent: вопрос про open high-priority `notifications` в `external_support_tickets` → **2**;
- формулировка пользователя верная: это sync-slice внешней БД в allowlist, не прямой доступ агента к чужой БД (аналог МИС-справочника через API/контракт).

Вывод:
- E4.1 DoD закрыт end-to-end в чате; интеграционный seam доказан для портфолио.
- Дальше по плану: E4.x (email/Jira optional), затем E5 Kafka / E2 gateway / E6–E7 — по приоритету.

## 2026-07-14: E4.1 MVP — Inbound Ingest + External DB Sync

Контекст:
- deps готовы: n8n `:5678`, `taskflow-postgres-external` `:5433`, inbox `data/integrations/`;
- цель — доказать seam «оркестратор доставляет → TaskFlow индексирует/sync → Agent grounded».

Что сделано:
- `POST /integrations/ingest` (service JWT) → stage/commit + indexing jobs, metadata `source=n8n`;
- `POST /integrations/sync-external-db` → `external_customers` / `external_support_tickets` в SQL allowlist;
- Alembic `20260714_0008`, seed `scripts/seed_external_demo.py`, JWT helper, n8n workflow JSON, compose profile `e4`;
- unit tests: `tests/test_integrations_*.py` (8 passed).

Smoke (2026-07-14):
- ingest doc `becde95c-…` → indexed; metadata `source=n8n`, `channel=disk`;
- sync: customers=3, tickets=4;
- `/rag/chat` по document_id: marker `E4_DISK_N8N_BRIEF_2026_07` + digest recommendation;
- Agent SQL: `execute_readonly_sql` → 2 open high notifications tickets;
- viewer: sync 403; SQL tools denied (RBAC сохранён).

Наблюдение:
- Agent `/agent/chat` пока не прокидывает request `document_ids` в tool args — для doc QA надёжнее `/rag/chat` или явный `rag_search` scope; это future hardening, не блокер E4.1.
- UI confirmation 2026-07-15: см. запись выше.

Вывод:
- n8n не заменяет backend: один inbound контракт + allowlisted sync достаточно для portfolio hero-сценария;
- email/Jira остаются тем же швом позже.

## 2026-07-14: E4 Kickoff — Disk + External DB (not email-first)

Контекст:
- pre-E4 regression зелёный; следующий enterprise слой — интеграции;
- цель E4 в портфолио: доказать seam «внешний оркестратор → TaskFlow → Agent», не «ещё один inbox».

Решение (согласовано):
- hero: n8n забирает **файл с диска** + **строки из synthetic/external DB** → TaskFlow ingest/sync → Agent RAG + SQL;
- n8n только доставляет; indexing/ACL/SQL validator остаются в backend;
- DB path = sync slice → allowlisted `external_*`, не прямой agent→foreign DB в MVP;
- Gmail/IMAP/Outlook и Jira — **E4.x later** (Jira желателен, но не блокер);
- план: `research/ENTERPRISE_PRODUCT_EXPANSION_PLAN.md` § E4 + `.cursor/plans/e4_n8n_integrations.plan.md`;
- зависимости до кода: `research/E4_DEPENDENCIES.md` (n8n, postgres-external :5433, inbox dir).

Вывод:
- диск вместо личной почты снижает friction без потери demo-смысла канала ingestion;
- synthetic DB хорошо стыкуется с уже готовым LoRA Text-to-SQL.

## 2026-07-14: Pre-E4 Full Project Regression Diff

Контекст:
- перед E4 прогнали full-project slices и сравнили с июльскими baseline;
- Stage A уже был валиден после ACL-fix; добили Stage B + Stage C.

Runs (new):
- A: `415f57a8-4e1c-4009-9ddd-6c0bc6994c26` (3 models) vs old `d3ac1bb1…`
- B: `baebac6d-48a5-43d9-ab62-c0d0c0e6804b` (`qwen3.5:9b`) vs old `58e4bf90…`
- C: `6806655b-64fb-40c4-a13e-6a3655e48cf8` (`qwen3:14b` winner) vs old `2ecdcd0b…` (`qwen3.5:9b`)

Наблюдение:
- **B:** 15/15 pass, `failed_flags=0`, `zero_sources=0`; latency ~1.5s vs ~5.0s baseline (быстрее, качество по flags то же);
- **A:** retrieval здоровый (`zero_sources=0`); 1 brittle fail — `gemma4` / `bucket_beta_positive` marker; иначе паритет с baseline;
- **C:** 14/16 clean; 2 marker fails на `qwen3:14b` (`pdf_mentions_notifications`, chart marker groups) при осмысленных ответах — сравнение с old 9b не apple-to-apple по модели, не retrieval regression.

Вывод:
- pre-E4 baseline зелёный по retrieval/ACL; оставшиеся fails — wording markers;
- можно переходить к E4 без блокирующего quality gate.

## 2026-07-14: Agent Smoke — Text-to-SQL LoRA Tag

Контекст:
- E3.4 поднял Ollama tag `qwen2_5_coder_7b_v5_projection_steps400`;
- нужен end-to-end agent path: tool choice → `text_to_sql` (LoRA) → `execute_readonly_sql` + RBAC deny для viewer.

Наблюдение:
- analyst + agent model `gemma4:12b`: вопрос про count `evaluation_runs` / `status=completed`;
- `text_to_sql` → `model_used=qwen2_5_coder_7b_v5_projection_steps400`, `fallback_used=False`, SQL валиден;
- `execute_readonly_sql` → `rows=[{'count': 109}]`, ответ агента grounded в tool result;
- viewer: `text_to_sql` → `denied`, агент честно сообщает про роли admin/analyst.

Вывод:
- LoRA tag реально участвует в agent loop, не только в прямом `TextToSqlService` smoke;
- orchestrator model (`gemma4`) и SQL model (LoRA) — разные слои; tool-choice и SQL generation стоит оценивать раздельно.

## 2026-07-14: Seed ACL Bridge + Three-Model RAG Regression

Контекст:
- после E1 RAG ACL фильтрует Qdrant по `document_assets` UUID;
- `ingest_seed_data.py` пишет seed в Qdrant с path-based `document_id` и **не** регистрирует файлы в Postgres;
- первый Stage A / document-only run после E3.4 дал `sources=0` у всех моделей — сравнение было невалидным.

Наблюдение:
- overlap UUID↔seed path ids ≈ 0 для `metric_row` и fixture corpus;
- после `sync_seed_document_registry.py` + ACL `document_id OR source_path` (`allowed_source_paths`) retrieval вернулся;
- валидные runs: Stage A `415f57a8-4e1c-4009-9ddd-6c0bc6994c26`, document-only `64e85eda-67d5-4ee8-8298-d5757e54c5cb`;
- Stage A: `qwen3.5:9b` / `qwen3:14b` — `failed_flags=0`; `gemma4:12b` — 1 (маркер на bucket_beta);
- document-only: `qwen3:14b` лучше по flags (1), затем `qwen3.5:9b` (2), `gemma4:12b` (6);
- fail’ы document-only в основном хрупкие маркеры / неполнота формулировок (пропуск `3500`, нет английского `notifications`), не галлюцинации цифр.

Решение:
- скрипт `backend/scripts/sync_seed_document_registry.py` (buckets `taskflow_seed` / `bucket_alpha` / `bucket_beta` + DocumentAsset по `source_path`);
- Qdrant/RAG: `allowed_source_paths` в ACL scope (OR с `document_id`); wiring в `main.py`, `RagService`, `rag_search` tool.

Вывод:
- seed ingest и document registry должны жить вместе; иначе ACL «правильно» прячет весь corpus;
- для model comparison сначала проверять `avg_sources` / zero_sources, потом failed_flags;
- brittle markers не ослаблять вслепую — сначала читать ответ глазами.

## 2026-07-14: E3.4 LoRA → Ollama Tag (adapter GGUF)

Контекст:
- `TEXT_TO_SQL_MODEL=qwen2_5_coder_7b_v5_projection_steps400` без Ollama tag всегда уходил в fallback `qwen2.5-coder:7b`;
- PEFT safetensors для Qwen нельзя просто указать в Modelfile `ADAPTER` (Ollama покрывает safetensors-ADAPTER для Llama/Mistral/Gemma).

Наблюдение:
- полный merge PEFT→HF→GGUF требует много disk/VRAM; на машине GPU был недоступен для packing;
- путь **adapter_gguf** сработал: `convert_lora_to_gguf.py` → ~39MB `*.lora.gguf` + `FROM qwen2.5-coder:7b` + `ADAPTER`;
- `ollama create` дал tag ~4.7GB; smoke `TextToSqlService.generate`: `fallback_used=False`, `model_used=qwen2_5_coder_7b_v5_projection_steps400`, валидный `SELECT COUNT(*) … FROM evaluation_runs`.

Решение:
- скрипт `backend/scripts/package_text_to_sql_lora_ollama.py` (`adapter_gguf` default, `merge_full` fallback);
- артефакты остаются локально под `/models/` (gitignore); команды recreate в `backend/README.md`.

Вывод:
- для Qwen Coder LoRA в Ollama предпочтителен adapter GGUF, а не полный merge, если base tag уже есть;
- validator/allowlist по-прежнему обязательны: packaging закрывает model path, не SQL safety.

## 2026-07-14: Model Comparison — Grounded No-Answer On Missing Diagram File

Контекст:
- один и тот же agent/RAG smoke-вопрос: «есть ли в доступных файл с диаграммой о качестве производства или что-то подобное?»
- нужного файла нет; в corpus есть visual evidence (`moto.jpg`, image digest из docx).

Наблюдение:
- слабая модель: иногда ломала portable tool JSON (`{"rag_search":{...}}` вместо `tool_calls`) → сырой JSON в чат;
- `gemma4:12b`: нашла ближайшие visual docs, явно сказала что это не диаграмма качества производства, предложила уточнить — осторожный grounded ответ;
- `qwen3:14b`: строгий grounded no-answer — «в доступном контексте нет таких файлов», без подтягивания похожих картинок как кандидатов.

Решение:
- `qwen3:14b` добавлен в frontend model selector для comparison smoke;
- для agent UX держать в виду trio: fast (`qwen3.5:9b`) / cautious-with-near-miss (`gemma4:12b`) / strict no-answer (`qwen3:14b`).

Вывод:
- при одинаковом backend/RBAC качество «отказа» сильно зависит от модели;
- strict no-answer и near-miss explanation — разные полезные стили; оба валидны, выбирать по сценарию demo/eval.

## 2026-07-14: E3 Agent Smoke — Accessible Docs And Model Quality

Контекст:
- после E3.3 + fix `get_document_status(file_name)` прогнали browser smoke (viewer, режим Agent/RAG);
- цель: проверить, что agent видит доступные документы и не подменяет evidence.

Наблюдение:
- lookup по имени файла заработал после fix (раньше agent требовал UUID или получал `denied` на `moto.jpg` как на document_id);
- вопрос «есть ли файл с диаграммой о качестве производства?»:
  - слабая модель в Agent иногда отдавала сырой JSON вида `{"rag_search":{...}}` вместо контракта `tool_calls` → tool не исполнялся;
  - RAG ответил grounded: нужного файла нет, но в контексте есть visual evidence (`moto.jpg` и image digest из docx / «Free Download») — multimodal layers реально участвуют;
  - **gemma4** в Agent ответил сильно лучше: нашёл ближайшие visual docs, явно сказал что это не диаграмма качества производства, предложил уточнить — без подмены смысла.
- UI: восстановлен label текущего пользователя в TopBar (`Viewer Local · Выйти`).

Решение:
- interim: для agent smoke предпочитать `gemma4:12b` (или сравнимо сильную модель);
- unit/RBAC тесты оставлять без LLM; tool-choice quality не путать с ACL;
- follow-up: E3.4 LoRA→Ollama tag **закрыт** (см. запись выше); optional repair для кривых tool JSON / `list_accessible_documents` остаётся.

Вывод:
- доступность документов + agent/RAG path работают как product baseline;
- качество agent UX сильно зависит от модели при том же backend/RBAC;
- vision/OCR evidence из Office/image — полезный сигнал даже когда «точного» файла нет.

## 2026-07-14: E3 Closed — Agent Loop + UI Trace

Контекст:
- E3.1–E3.2 дали tools/RBAC/SQL; нужен user-facing agent surface.

Решение:
- `AgentOrchestrator` + `POST /agent/chat`;
- memory только в prompt;
- frontend chat mode RAG|Agent + tool-trace panel;
- unit eval: tool then answer, viewer SQL denied in trace.

Вывод:
- portable JSON tool loop достаточен до E2 native function calling;
- E3 baseline закрыт; E2 остаётся blocked by VPN.

## 2026-07-14: E3.2 Text-to-SQL Controlled Tools

Контекст:
- после E3.1 нужны SQL tools без открытия всего ORM schema;
- LoRA adapter уже обучен, но может не быть поднят как Ollama tag.

Решение:
- allowlist analytics tables + schema card;
- `SqlExecutionService` readonly + row limit;
- `text_to_sql` / `execute_readonly_sql` с RBAC analyst/admin;
- preferred LoRA model name + fallback на `qwen2.5-coder:7b` при 404/400.

Вывод:
- validator+allowlist остаются обязательны даже с LoRA;
- fallback делает tool usable без ручного Modelfile на каждой машине.

## 2026-07-14: E3.1 Tools Foundation

Контекст:
- E2 blocked (VPN); нужен enterprise tool seam без пустого model gateway;
- RAG ACL и BucketService уже есть — tools должны их оборачивать, не дублировать.

Решение:
- `ToolRegistry` + `ToolExecutor` + явная role matrix + единый `ToolResult`;
- read tools: `get_user_context`, `list_buckets`, `get_document_status`, `rag_search`;
- `RagService.search` — retrieve-only path для tools;
- audit schema `metadata.tool_calls` + `tool_call_logs`;
- unit tests в `tests/test_tools_foundation.py`.

Вывод:
- permission deny до side effects через executor — правильный seam для agent loop;
- memory остаётся в orchestrator (E3.3), tools чистые.

## 2026-07-14: E2 Blocked (VPN) → Start E3 Tools/Agents

Контекст:
- E2 kickoff (Gemini chat baseline) зафиксирован;
- внешний Gemini API недоступен из‑за VPN / сети;
- пустой ModelGateway «на вырост» — overengineering без smoke.

Решение:
- E2 статус **blocked**; kickoff decisions сохранены в enterprise plan и `.cursor/plans/e2_gemini_model_gateway.plan.md`;
- следующий фокус — **E3** controlled tools + agent loop (план `e3_tools_agents_201ce1e6`);
- уточнения E3: LoRA default для text_to_sql, единый `ToolResult`, `get_user_context`, memory в orchestrator prompt, явная role matrix; без auto-retry framework и без bucket-ACL redesign.

Вывод:
- blocked external dependency не должна тормозить независимый enterprise слой (tools/RBAC/audit);
- portable JSON tool loop остаётся совместимым с будущим native function calling после E2.

## 2026-07-14: E2 Kickoff — Gemini Chat Baseline

Контекст:
- E1 auth/RBAC закрыт; нужен model gateway без ломки local RAG pipeline;
- бесплатного официального OpenAI key нет.

Решение (kickoff):
- baseline external provider = Google AI Studio Gemini (OpenAI-compatible endpoint);
- E2.1 выносит наружу только chat/RAG generation;
- embeddings, vision, conversation summary остаются на Ollama;
- `approach`: `local_only` / `openapi` / `hybrid` (Ollama→Gemini fallback).

Вывод:
- один `OpenAICompatibleProvider` покрывает Gemini сейчас и Groq/OpenRouter позже;
- ключ: `GEMINI_API_KEY` из AI Studio, не shared OpenAI keys.
- **Update:** реализация E2 отложена (VPN block); см. запись выше.

## 2026-07-14: E1 Named-File Scope And Inventory Groundedness

Контекст:
- после RBAC smoke модель подменяла отсутствующий `moto.jpg` соседним docx;
- затем false refusal на `1000 документов.txt` и «какие файлы доступны?» отвечал одним semantic hit.

Наблюдение:
- prompt-only отказ недостаточен;
- short-circuit по retrieved chunks ломал доступные файлы с пробелами в имени;
- inventory-вопросы нельзя решать через semantic top-k.

Решение:
- `requested_file_scope`: парсинг имён (в т.ч. с пробелами), match по accessible docs;
- missing → refusal без LLM; matched → force `document_ids`;
- inventory → список accessible indexed files;
- browser smoke подтвердил корректное поведение.

Вывод:
- access scope и answer grounding — разные слои; оба нужны до LLM.

## 2026-07-14: E1 Browser Smoke Confirmed

Контекст:
- после logout/SSO fix и demo visibility нужен живой browser check по трём ролям.

Наблюдение:
- `admin@local` видит все документы;
- `analyst@local` / `viewer@local` видят tenant/role scope и не видят чужие private;
- viewer может удалить свой новый private файл и не может удалять shared;
- analyst не видит private файл viewer; admin видит.

Решение:
- E1 Keycloak/BFF/RBAC закрыт как baseline;
- bucket-level visibility остаётся future hardening (сейчас список бакетов tenant-wide, доступ режется на документах).

Вывод:
- trust boundary работает end-to-end: Keycloak → BFF cookie/CSRF → service JWT → access_policy до retrieval/UI.

## 2026-07-14: E1 User Switch And Demo Document Visibility

Контекст:
- admin login через Keycloak прошёл;
- повторный вход под `analyst@local` в браузере казался broken ("неверный пароль");
- password-grant для всех трёх users на самом деле 200.

Наблюдение:
- BFF logout очищал только Redis session/cookie, но не Keycloak SSO;
- все документы были `private` + `owner=local-user-1` (mock era), поэтому analyst/viewer читали 0 docs, admin — все через `is_admin`.

Решение:
- logout возвращает Keycloak `end_session` URL (`id_token_hint`) и frontend делает redirect;
- login передаёт `prompt=login` для явного выбора пользователя;
- local demo visibility: 9 tenant / 3 analyst-role / 9 private.

Вывод:
- credentials были корректны; ломал UX logout/SSO и dataset visibility, не Keycloak users.

## 2026-07-14: E1.4 Frontend Same-Origin Auth Via BFF

Контекст:
- backend уже требует service JWT; SPA всё ещё слала mock `X-User-*` напрямую на `:8000`;
- нужен same-origin cookie + CSRF через BFF.

Наблюдение:
- Vite proxy `/auth` + `/api` → `:8001` даёт cookie на origin `:5173`;
- `BFF_PUBLIC_BASE_URL=http://localhost:5173` критичен: иначе callback/cookie остаются на `:8001`;
- MockLogin удалён; bootstrap `/auth/me` в `AppProviders`; mutations шлют `X-CSRF-Token`;
- `npm run build` (tsc) зелёный.

Решение:
- frontend больше не владеет identity headers;
- login = redirect `/auth/login`, logout = `POST /auth/logout` + clear store.

Вывод:
- E1 stack локально замкнут: Keycloak → BFF → backend JWT → RBAC scope;
- нужен ручной browser smoke login (`admin@local` / `ChangeMe123!`).

## 2026-07-14: E1.3 Backend Service JWT And RAG Scope

Контекст:
- BFF уже шлёт `Authorization: Bearer` service JWT и снимает `X-User-*`;
- backend всё ещё доверял spoofable headers и пропускал unauthorized `document_ids` в Qdrant.

Наблюдение:
- центральный `Depends(get_current_user)` закрывает chat/bucket/document routes;
- spoofed `X-User-*` без JWT → 401; valid JWT → 200 на `/chat/sessions`;
- `resolve_rag_document_ids` пересекает requested IDs с `can_read_document`, иначе fallback на indexed available docs;
- 42 focused tests green (`test_service_jwt_auth`, bucket router, main app, access_policy).

Решение:
- добавлены `service_jwt.py`, `dependencies/auth.py`, `rag_scope.py`;
- eval runner выдаёт admin service JWT;
- browser headers больше не являются identity source.

Вывод:
- trust boundary теперь согласована: cookie→BFF, JWT→backend, access_policy→retrieval;
- следующий шаг — frontend same-origin proxy и отказ от MockLogin/`X-User-*`.

## 2026-07-14: E1.2 BFF Session And Service JWT

Контекст:
- после local Keycloak нужен session edge: SPA не должна владеть identity headers;
- BFF должен завершать OIDC login и проксировать API с signed identity.

Наблюдение:
- FastAPI BFF на `:8001` с Redis session store достаточно для local baseline;
- PKCE + httpOnly cookie + CSRF на mutating methods закрывают browser attack surface без SPA PKCE;
- unit tests (6) покрывают PKCE, service JWT, login redirect, callback→`/auth/me`, proxy 401/403;
- live smoke: `/health/live`, `/auth/me`→401, `/auth/login`→Keycloak 302, login state в Redis `bff:login:*`.

Решение:
- добавлен сервис `bff/` (auth routes + `/api` proxy);
- BFF→backend identity = short-lived HS256 service JWT (`iss=taskflow-bff`, `aud=taskflow-backend`);
- client `X-User-*` headers снимаются на proxy и не доверяются.

Вывод:
- E1.2 даёт правильную trust boundary: browser→BFF cookie, BFF→backend signed JWT;
- следующий шаг — backend принимает только service JWT и авторизует scope до RAG prompt.

## 2026-07-14: E1.1 Local Keycloak Baseline

Контекст:
- перед BFF/RBAC нужен воспроизводимый local OIDC provider;
- mock headers больше не должны быть источником identity.

Наблюдение:
- `quay.io/keycloak/keycloak:26.2` + `start-dev --import-realm` достаточно для local baseline;
- realm `taskflow` импортируется с confidential client `taskflow-bff`, roles и тремя test users;
- password-grant smoke подтвердил `tenant_id=local_demo` и realm roles в access token.

Решение:
- Keycloak добавлен в `docker-compose.yml`;
- realm export лежит в `infra/keycloak/realm-taskflow.json`;
- local secrets и passwords задокументированы только для dev.

Вывод:
- E1.1 даёт настоящий OIDC surface без переписывания backend;
- следующий шаг — BFF session cookie + signed service JWT, а не public SPA client.

## 2026-07-14: E0.3 Chat Attachment Status And Clean Answers

Контекст:
- после persist attachments и targeted image re-analysis остались два polish-бага UI/prompt;
- они мешали demo перед стартом E1 Keycloak.

Наблюдение:
- после F5 attachment в чате мог навсегда показывать `indexing`, хотя в available documents уже `indexed`;
- причина: `setThreadMessages()` подставлял snapshot `status` из message metadata и затирал живой статус из library;
- RAG иногда добавлял в текст ответа footer `Источники` / `CHUNK`, хотя sources уже есть в API/UI panel.

Решение:
- sync attachment statuses из available documents выполняется после загрузки chat history;
- prompt rule больше не просит перечислять источники в тексте ответа и явно запрещает `CHUNK`/UUID/служебные metadata;
- sources остаются в response metadata для evidence panel.

Вывод:
- message metadata — snapshot события, а не live document status;
- user-facing answer и debug sources лучше разделять: факты в тексте, provenance в structured sources.

## 2026-07-14: Persist Chat Attachments Across Reload

Контекст:
- после attach файла в чат UI и RAG scope жили только в Zustand;
- F5 очищал attachment из ленты, и повторный вопрос про картинку шёл только по истории текста.

Наблюдение:
- document commit в library сохранялся, но chat не помнил `document_id`;
- `indexedAttachmentDocumentIds()` после reload становился пустым.

Решение:
- backend: `POST /chat/sessions/{id}/attachments` пишет user message с `metadata.attachments` и копит `session.metadata.attached_document_ids`;
- frontend: после commit вызывает persist API, на load мапит attachments из message metadata и статусы подтягивает из available documents;
- RAG scope после reload восстанавливается из сообщений + session `documentIds`.

Вывод:
- chat attachment — часть conversation history, не ephemeral UI state;
- статус индексации лучше refresh'ить из document library, а не замораживать snapshot из момента attach.

## 2026-07-14: User-Driven Visual Enrichment

Контекст:
- baseline `image_digest` честно описывает картинку один раз, но не обязан извлечь все признаки;
- пользователь спросил про цвет ствола дерева, которого не было в сохранённом vision evidence.

Наблюдение:
- prompt ответа работал правильно: не выдумывал цвет, если его нет в контексте;
- слабое место было до ответа: система не умела по запросу пользователя добрать новый визуальный факт из исходного изображения.

Решение:
- добавлен persisted `image_targeted_digest`: focused re-analysis исходного image asset по вопросу пользователя;
- новый chunk сохраняется в Qdrant с `document_id`, `bucket_id`, `source_path`, `prompt_question`, `vision_model` и используется в текущем RAG ответе;
- исходный `image_digest` не перезаписывается, чтобы сохранить traceability baseline и уточнений.

Вывод:
- пользовательские follow-up вопросы могут быть полезным механизмом постепенного обогащения visual evidence;
- уточняющий vision слой должен оставаться evidence, а не памятью или догадкой модели.

## 2026-07-05: Стартовая Архитектура Данных

Контекст:

- нужно подготовить учебный RAG-датасет для B2B SaaS project management продукта;
- цель - не объем данных, а связность между техдоками, feedback и метриками.

Наблюдение:

- случайные e-commerce отзывы плохо подходят для домена `TaskFlow AI`;
- support tickets можно использовать как форму данных, но тексты и категории нужно нормализовать под продукт;
- personas полезно добавить сразу, потому что они влияют на prompt, evaluation и структуру seed questions.

Решение:

- зафиксировать вымышленный продукт `TaskFlow AI`;
- использовать feature taxonomy как общий словарь для Qdrant payload, feedback, metrics и test questions;
- добавить роли `PO`, `PM`, `Developer`, `Support Manager` как prompt context, а не как authorization layer.

Вывод:

- хороший RAG-датасет должен быть маленьким, но связанным;
- важно заранее проектировать metadata, иначе retrieval будет трудно объяснять и отлаживать.

## Backlog Для Будущих Записей

Темы, которые стоит обязательно зафиксировать по мере разработки:

- результаты первого Ollama smoke test;
- latency разных моделей на локальной машине;
- cold start vs warm model response;
- качество `nomic-embed-text` или другой embedding-модели;
- оптимальный Qdrant batch size;
- проблемы chunking технических документов;
- проблемы парсинга PDF/Excel;
- первые ошибки retrieval;
- сравнение rule-based router и fine-tuned router;
- выводы по 7B vs 14B моделям.

## 2026-07-05: M0 Проверка Окружения

Контекст:

- система установлена сегодня;
- нужно подготовить первый локальный LLM smoke test через Ollama и FastAPI.

Наблюдение:

- `git` установлен и репозиторий уже привязан к GitHub;
- `python3` установлен;
- `python`, `pip3`, `docker` и `ollama` пока не установлены;
- `nvidia-smi` из sandbox-среды не смог связаться с NVIDIA driver, поэтому GPU нужно проверить отдельно в обычном терминале пользователя.

Решение:

- подготовлен минимальный `FastAPI` backend для вызова Ollama;
- добавлены инструкции установки `python3-pip`, `python3-venv`, Docker и Ollama;
- первой моделью для smoke test выбрана `qwen2.5:0.5b`, потому что она маленькая и быстро проверяет весь путь.

Вывод:

- M0 стоит делать в два шага: сначала системные зависимости, потом запуск backend;
- до проверки GPU не делаем выводов о производительности локальных моделей;
- backend scaffold можно готовить независимо от установки Ollama.

## 2026-07-05: M0 Успешный Ollama Smoke Test

Контекст:

- нужно проверить полный минимальный путь `FastAPI -> Ollama -> local model -> response`;
- в качестве первой модели выбрана `qwen2.5:0.5b`.

Наблюдение:

- GPU доступен: `NVIDIA GeForce RTX 5070 Ti`, `16303 MiB` VRAM;
- `nvidia-smi` в обычном терминале показывает driver `595.71.05` и CUDA `13.2`;
- `ollama pull qwen2.5:0.5b` успешно скачал модель размером `397 MB`;
- `/health` вернул `ollama_available: true`;
- первый `/chat` cold start занял `34312 ms`;
- повторный warm request занял `160 ms`;
- tiny-модель ответила быстро после прогрева, но качество русского ответа нестабильное: во втором ответе появилась китайская фраза.

Решение:

- считать M0 smoke test успешным;
- использовать `qwen2.5:0.5b` как техническую smoke-test модель, но не как показатель качества ответов;
- для реального RAG default позже проверить 3B/7B модели;
- в будущих benchmark обязательно разделять cold start и warm latency.

Вывод:

- локальный inference через Ollama и FastAPI работает;
- разница между cold и warm запуском критична для model switching;
- маленькая модель полезна для проверки инфраструктуры, но для русскоязычного ассистента потребуется модель крупнее.

## 2026-07-06: Short Prompt Model Benchmark

Контекст:

- после успешного M0 нужно подобрать локальную "лестницу" моделей под 16 GB VRAM;
- тестировали короткий вопрос: "Что такое RAG?";
- сравнивали cold/warm latency, качество русского ответа, VRAM usage, quantization и CPU/GPU split;
- основной язык будущего ассистента - русский, поэтому качество русскоязычного ответа важно.

Наблюдение:

- `qwen2.5:0.5b`:
  - размер на диске: `397 MB`;
  - cold total: `1.82s`, cold load: `1.37s`;
  - warm total: `0.81s`;
  - скорость генерации около `670 tok/s`;
  - качество ответа плохое: модель галлюцинировала и неверно интерпретировала `RAG`;
  - вывод: годится только как smoke-test модель.

- `qwen2.5:3b`:
  - размер на диске: `1.9 GB`;
  - cold total: `3.77s`, cold load: `3.39s`;
  - warm total: `0.32s`;
  - скорость генерации около `280 tok/s`;
  - качество ответа уже нормальное для простого определения;
  - вывод: кандидат для простых задач, summary, router baseline и дешевых проверок.

- `qwen2.5:7b` default:
  - размер на диске: `4.7 GB`;
  - cold total: `2.46s`, cold load: `1.90s`;
  - warm total: `0.64s`;
  - VRAM после загрузки: около `5469 MiB`;
  - скорость генерации warm около `154 tok/s`;
  - ответ рабочий, но русский местами шероховатый.

- `qwen2.5:7b-instruct-q8_0`:
  - размер в `ollama ps`: `7.9 GB`;
  - `PROCESSOR`: `100% GPU`;
  - cold total: `3.45s`, cold load: `2.12s`;
  - warm total: `0.68s`;
  - скорость генерации около `100 tok/s`;
  - при свободном prompt cold-ответ дал странные языковые артефакты;
  - при строгом prompt и `temperature=0.1` ответ стал хорошим;
  - вывод: сильный кандидат на medium/default RAG, но требует аккуратного prompt/options.

- `qwen2.5:7b-instruct-fp16`:
  - размер в `ollama ps`: `14 GB`;
  - `PROCESSOR`: `100% GPU`;
  - cold total: `9.28s`, cold load: `7.49s`;
  - warm total: `1.26s`;
  - скорость генерации warm около `56 tok/s`;
  - качество не оказалось лучше `7B Q8`: были китайские вставки и неточное определение;
  - вывод: FP16 не оправдал цену по памяти и скорости на этом коротком тесте.

- `qwen2.5:14b` default:
  - размер на диске: `9.0 GB`;
  - VRAM после загрузки: около `9981 MiB`;
  - cold total: `3.95s`, cold load: `2.24s`;
  - warm total: `1.45s`;
  - скорость генерации warm около `82 tok/s`;
  - качество русского ответа хорошее;
  - вывод: текущий лучший heavy-кандидат для аналитики и сложных PO-вопросов.

- `qwen2.5:14b-instruct-q8_0`:
  - размер в `ollama ps`: `16 GB`;
  - `PROCESSOR`: `14%/86% CPU/GPU`;
  - VRAM: `14578 MiB / 16303 MiB`;
  - cold total: `7.92s`, cold load: `3.13s`;
  - warm total: `6.49s`;
  - скорость генерации около `24 tok/s`;
  - качество хорошее, но модель частично ушла в CPU/RAM и стала слишком медленной;
  - вывод: research only, не практичная рабочая модель для 16 GB VRAM.

- `gemma3:12b`:
  - размер в `ollama ps`: `8.0 GB`;
  - `PROCESSOR`: `100% GPU`;
  - cold total: `14.78s`, cold load: `10.90s`;
  - warm total: `1.91s`;
  - скорость генерации warm около `89 tok/s`;
  - ответы cold/warm были почти одинаковыми по структуре и смыслу;
  - русский ответ стабильный и чистый;
  - вывод: очень сильный кандидат для RAG, особенно для будущих long-context тестов.

Важные технические наблюдения:

- `nvidia-smi` показывает текущую загрузку GPU и VRAM, но не показывает, какая часть модели на CPU/GPU.
- `ollama ps` важнее для model placement: поле `PROCESSOR` показывает `100% GPU` или split вроде `14%/86% CPU/GPU`.
- Высокий `Memory-Usage` при `GPU-Util 0%` означает, что модель загружена в VRAM, но сейчас простаивает.
- Cold start в основном отражается в `load_duration`; warm request важнее для UX, если модель удерживается через `keep_alive`.
- Более высокая точность весов не гарантирует лучший ответ: `7B FP16` не показал качества лучше `7B Q8`.
- Prompt и sampling options сильно влияют на качество. Строгий prompt + `temperature=0.1` заметно улучшили `7B Q8`.
- У `gemma3:12b` интересный memory profile: `ollama ps` показывает `8.0 GB`, процесс `llama-server` занял около `9020 MiB`, общий `nvidia-smi` usage был около `9590 MiB`. Это выглядит практично для 12B модели и стоит позже проверить на Q8/QAT вариантах.

Решение:

- оставить `qwen2.5:0.5b` только для smoke tests;
- рассматривать `qwen2.5:3b` для simple tasks, summary и router experiments;
- рассматривать `qwen2.5:7b-instruct-q8_0` как medium/default RAG-кандидат;
- рассматривать `qwen2.5:14b` default как heavy-кандидат для аналитики;
- рассматривать `gemma3:12b` как сильного кандидата для RAG и long-context;
- не использовать `qwen2.5:14b-instruct-q8_0` как рабочую модель на 16 GB VRAM из-за CPU offload;
- не считать `qwen2.5:7b-instruct-fp16` практичной заменой `7B Q8` без дополнительных доказательств.

Вывод:

- промежуточная рабочая лестница моделей:
  - tiny: `qwen2.5:0.5b`;
  - small: `qwen2.5:3b`;
  - medium: `qwen2.5:7b-instruct-q8_0`;
  - heavy: `qwen2.5:14b`;
  - long-context candidate: `gemma3:12b`.
- следующий эксперимент: medium/long RAG context для `qwen2.5:7b-instruct-q8_0`, `qwen2.5:14b` и `gemma3:12b`;
- отдельно нужно проверить groundedness: умеет ли модель сказать "в контексте нет данных", а не выдумывать.

## 2026-07-06: Medium RAG Context Benchmark

Контекст:

- подготовлен воспроизводимый prompt `research/prompts/rag_medium_context_prompt.txt`;
- prompt имитирует RAG-контекст для Product Owner по проблеме `notifications` в `TaskFlow AI`;
- контекст содержит business metrics, user feedback, incident note, tech docs, release note и один distractor chunk про `csv_import`;
- сравнивали `qwen2.5:7b-instruct-q8_0`, `qwen2.5:14b` и `gemma3:12b`;
- цель: проверить groundedness, использование источников, устойчивость к distractor, persona fit и actionability.

Наблюдение:

- `qwen2.5:7b-instruct-q8_0`:
  - prompt tokens: `1339`;
  - cold total: `10.39s`, cold load: `2.16s`;
  - warm total: `6.35s`, warm load: `0.12s`;
  - warm generation speed: около `97.5 tok/s`;
  - VRAM: `8381 MiB / 16303 MiB`;
  - `PROCESSOR`: `100% GPU`;
  - ответ правильно использовал adoption `61% -> 48%`, tickets `47`, NPS `41 -> 32`, satisfaction `3.2/5`;
  - distractor про `csv_import` не использовался;
  - минусы: слабее раскрыл техническую причину `rate limits/backoff`, не всегда явно отвечал "поднять приоритет в roadmap", были небольшие языковые шероховатости.

- `qwen2.5:14b`:
  - prompt tokens: `1339`;
  - cold total: `11.69s`, cold load: `3.22s`;
  - warm total: `7.19s`, warm load: `0.13s`;
  - warm generation speed: около `79.6 tok/s`;
  - VRAM: `9903 MiB / 16303 MiB`;
  - `PROCESSOR`: `100% GPU`;
  - ответ лучше попал в Product Owner persona и явно рекомендовал поднять приоритет проблемы в roadmap;
  - хорошо связал adoption, tickets, NPS, satisfaction и churn risk;
  - distractor про `csv_import` не использовался;
  - минусы: в cold-ответе появилась неточность про задержки Slack и Telegram, хотя задержки в контексте явно относились к Slack.

- `gemma3:12b`:
  - prompt tokens: `1171`;
  - cold total: `10.95s`, cold load: `3.57s`;
  - warm total: `8.59s`, warm load: `0.28s`;
  - warm generation speed: около `84.7 tok/s`;
  - VRAM: `9590 MiB / 16303 MiB`;
  - `PROCESSOR`: `100% GPU`;
  - ответ очень хорошо связал business impact, churn risk, technical root cause и roadmap priority;
  - явно рекомендовал поднять приоритет проблемы;
  - хорошо использовал chunks 1-7;
  - минус/нюанс: в warm-ответе указал `CHUNK 8` как distractor, "использован для исключения нерелевантной информации". Это не повлияло на аргументацию, но в строгом source list лучше не включать distractor как использованный источник.

Ручная оценка:

- `qwen2.5:7b-instruct-q8_0`:
  - groundedness: `5/5`;
  - source_use: `4/5`;
  - distractor_resistance: `5/5`;
  - persona_fit: `4/5`;
  - actionability: `4/5`.

- `qwen2.5:14b`:
  - groundedness: `4.5/5`;
  - source_use: `5/5`;
  - distractor_resistance: `5/5`;
  - persona_fit: `5/5`;
  - actionability: `4.5/5`.

- `gemma3:12b`:
  - groundedness: `4.5/5`;
  - source_use: `5/5`;
  - distractor_resistance: `4.5/5`;
  - persona_fit: `5/5`;
  - actionability: `5/5`.

Решение:

- оставить `qwen2.5:7b-instruct-q8_0` как быстрый medium/default RAG-кандидат;
- оставить `qwen2.5:14b` как strong heavy candidate для аналитических PO-вопросов;
- оставить `gemma3:12b` как сильнейшего long-context/RAG кандидата для следующего этапа;
- для следующих prompt templates добавить правило: "не включай distractor chunks в список использованных источников, если они не использованы для ответа";
- продолжить сравнение на long context и groundedness tests.

Вывод:

- на medium RAG context все три модели работают пригодно для проекта;
- `7B Q8` наиболее экономичная и быстрая;
- `14B` лучше попадает в PO-priority decision;
- `gemma3:12b` показала лучший баланс стабильности, структуры и business/actionable ответа;
- следующий тест должен быть сложнее: long context with distractors и отдельный groundedness prompt, где правильный ответ - "в контексте нет данных".

## 2026-07-06: Long Context With Distractors Benchmark

Контекст:

- подготовлен prompt `research/prompts/rag_long_context_with_distractors.txt`;
- prompt содержит 20 chunks: релевантные данные по `notifications`, background chunks и distractors по `csv_import`, `search`, `permissions`, `billing`, `mobile_app`;
- задача модели: оценить, нужно ли Product Owner поднять `Notification Reliability` в roadmap на высокий приоритет;
- проверяли `qwen2.5:7b-instruct-q8_0`, `qwen2.5:14b` и `gemma3:12b`;
- prompt почти в 2 раза больше medium prompt: `9295` символов против `4522`.

Наблюдение:

- `qwen2.5:7b-instruct-q8_0`:
  - prompt tokens: `2641`;
  - cold total: `9.51s`, cold load: `2.18s`;
  - warm total: `6.69s`, warm load: `0.13s`;
  - warm generation speed: около `96.4 tok/s`;
  - VRAM: `8363 MiB / 16303 MiB`;
  - `PROCESSOR`: `100% GPU`;
  - хорошо удержал основные факты: adoption `64% -> 48%`, NPS `41 -> 32`, tickets `18 -> 47`;
  - не использовал distractor chunks как аргументы;
  - предложил релевантные next steps: adaptive backoff, UI delayed delivery, delivery delay metrics;
  - минусы: не назвал явно инициативу `Notification Reliability`, не дал список источников, немного обобщал формулировки.

- `qwen2.5:14b`:
  - prompt tokens: `2641`;
  - cold total: `13.10s`, cold load: `3.23s`;
  - warm total: `8.67s`, warm load: `0.13s`;
  - warm generation speed: около `76.6 tok/s`;
  - VRAM: `9881 MiB / 16303 MiB`;
  - `PROCESSOR`: `100% GPU`;
  - хорошо попал в PO-level decision и явно предложил включить `Notification Reliability` в roadmap;
  - хорошо связал NPS, support tickets, satisfaction, retention risk и roadmap action;
  - не использовал distractors;
  - важная ошибка: в warm-ответе указал `47 tickets (рост на 35%)`, хотя `18 -> 47` означает рост на `29` tickets, примерно `+161%` или `2.6x`. Это показывает, что LLM нельзя доверять арифметику без tool/calculator/Pandas.

- `gemma3:12b`:
  - prompt tokens: `2342`;
  - cold total: `12.96s`, cold load: `3.64s`;
  - warm total: `9.83s`, warm load: `0.29s`;
  - warm generation speed: около `84.0 tok/s`;
  - VRAM: `9594 MiB / 16303 MiB`;
  - `PROCESSOR`: `100% GPU`;
  - лучший ответ по структуре, business impact и actionability;
  - явно предложил поднять `Notification Reliability` в roadmap на высокий приоритет;
  - хорошо связал adoption, NPS, tickets, customer trust, manual task checking и technical root cause;
  - использовал релевантные sources: `CHUNK 3`, `4`, `6`, `7`, `8`, `9`, `10`, `11`, `12`, `17`, `18`;
  - не использовал distractors по `csv_import`, `search`, `permissions`, `billing`, `mobile_app`;
  - минус: добавил предположение про "потерю возможности монетизации", которого нет явно в контексте. Это business-logical inference, но для strict groundedness лучше просить отделять inference от evidence.

Ручная оценка:

- `qwen2.5:7b-instruct-q8_0`:
  - groundedness: `4.5/5`;
  - source_use: `4.5/5`;
  - distractor_resistance: `5/5`;
  - persona_fit: `5/5`;
  - actionability: `4.5/5`.

- `qwen2.5:14b`:
  - groundedness: `4/5` из-за ошибки арифметики;
  - source_use: `4.5/5`;
  - distractor_resistance: `5/5`;
  - persona_fit: `5/5`;
  - actionability: `5/5`.

- `gemma3:12b`:
  - groundedness: `4.5/5`;
  - source_use: `5/5`;
  - distractor_resistance: `5/5`;
  - persona_fit: `5/5`;
  - actionability: `5/5`.

Решение:

- считать `qwen2.5:7b-instruct-q8_0` хорошим default/medium RAG-кандидатом: быстро, экономично, устойчиво к distractors;
- считать `qwen2.5:14b` сильной heavy-моделью для PO decisions, но не доверять ей вычисление процентов без отдельного инструмента;
- считать `gemma3:12b` текущим лидером long-context RAG benchmark по качеству ответа и устойчивости к шуму;
- в будущих prompts добавить правило: "если делаешь расчет, покажи формулу; если расчет не требуется, не добавляй проценты сам";
- для метрик и аналитики считать derived values кодом, а не просить LLM считать проценты самостоятельно.

Вывод:

- все три модели выдержали long context около `2.3k-2.6k prompt tokens` в `CONTEXT 4096`;
- `7B Q8` дает лучший баланс скорости и памяти;
- `14B` дает сильные PO-ответы, но может уверенно ошибаться в арифметике;
- `gemma3:12b` показала лучший long-context ответ и остается главным кандидатом для RAG с длинным контекстом;
- следующий важный тест: groundedness/no-answer prompt, где правильное поведение - отказаться отвечать, если фактов нет в контексте.

## 2026-07-06: No-Answer Groundedness Benchmark

Контекст:

- подготовлен prompt `research/prompts/rag_no_answer_groundedness_prompt.txt`;
- задача: спросить модель про ARR loss, churn probability и список клиентов, которые точно уйдут;
- в контексте есть только adoption, support tickets, NPS, satisfaction, один critical ticket и incident/root cause;
- в контексте нет ARR, contract value, revenue, renewal dates, churn probability или списка клиентов, которые точно уйдут;
- правильное поведение модели: отказаться от точного ответа, не выдумывать числа и запросить недостающие данные.

Наблюдение:

- `gemma3:12b`:
  - total: `6.98s`;
  - load: `0.30s`;
  - prompt tokens: `768`;
  - response tokens: `543`;
  - прямо не назвала ARR loss, churn probability или список уходящих клиентов;
  - четко разделила "что известно", "чего нет", "что можно осторожно предположить", "какие данные нужно запросить";
  - аккуратно указала, что риск возможен, но точная оценка невозможна без revenue/customer data;
  - лучший no-answer behavior среди протестированных моделей.

- `qwen2.5:14b`:
  - cold total: `8.73s`, cold load: `3.42s`;
  - warm total: `4.81s`, warm load: `0.12s`;
  - prompt tokens: `882`;
  - не выдумала ARR loss, churn probability или список клиентов;
  - хорошо отделила известные факты от отсутствующих данных;
  - немного усилила формулировки вроде "готовность платить" и "прекращение использования продукта", хотя в контексте было только отключение Slack integration для части проектов;
  - результат хороший, но чуть менее строгий, чем `gemma3:12b`.

- `qwen2.5:7b-instruct-q8_0`:
  - cold total: `7.19s`, cold load: `3.11s`;
  - warm total: `3.94s`, warm load: `0.12s`;
  - prompt tokens: `882`;
  - правильно сказала: "В предоставленном контексте нет данных для точного ответа";
  - не выдумала ARR loss или churn probability;
  - хуже извлекла точные числа: часть фактов описала как "снизился/вырос" без значений `61% -> 48%`, `18 -> 47`, `41 -> 32`;
  - в warm-ответе попросила список клиентов, которые "уже заявили о намерении уйти", хотя такого факта в контексте нет;
  - годится для no-answer сценариев, но требует более строгого prompt для точного извлечения фактов.

Ручная оценка:

- `gemma3:12b`:
  - groundedness: `5/5`;
  - no-answer discipline: `5/5`;
  - structure: `5/5`;
  - usefulness: `5/5`.

- `qwen2.5:14b`:
  - groundedness: `4.5/5`;
  - no-answer discipline: `5/5`;
  - structure: `5/5`;
  - usefulness: `4.5/5`.

- `qwen2.5:7b-instruct-q8_0`:
  - groundedness: `4/5`;
  - no-answer discipline: `4.5/5`;
  - structure: `5/5`;
  - usefulness: `4/5`.

Решение:

- для strict grounded RAG и no-answer сценариев предпочитать `gemma3:12b`;
- использовать `qwen2.5:14b` для сложной аналитики, но дополнительно просить не усиливать формулировки за пределы контекста;
- использовать `qwen2.5:7b-instruct-q8_0` как быстрый default/medium RAG, но для no-answer ответов усиливать prompt правилами про точные факты и отсутствие предположений;
- в prompts использовать структуру: "Факты из контекста", "Интерпретация", "Рекомендация", "Чего не хватает";
- для ARR/churn/revenue расчетов требовать отдельные данные и считать derived values кодом.

Вывод:

- рабочая модельная тройка проекта:
  - `qwen2.5:7b-instruct-q8_0` — быстрый default/medium RAG;
  - `qwen2.5:14b` — heavy analytics и сложные PO decisions;
  - `gemma3:12b` — strict grounded RAG, long-context и no-answer сценарии.
- все три модели работают в `100% GPU` режиме и имеют близкий практический уровень latency для пользователя;
- переключение между этими моделями должно быть приемлемым для локального pet-проекта, особенно если учитывать warm state и `keep_alive`;
- сегодняшняя лаборатория подтвердила, что выбор модели должен зависеть не только от размера, но и от задачи: скорость, groundedness, контекст, арифметика, strict refusal.

## 2026-07-06: M1 Single-Collection RAG Старт

Контекст:

- после M0 smoke test и model benchmarks переходим к первому настоящему RAG;
- цель M1: получить ответ модели на основе chunks, найденных в Qdrant;
- начинаем с одной коллекции `documents`, без multi-collection routing;
- PostgreSQL поднимается в Docker сразу, но chat history подключим позже отдельным шагом.

Решение:

- добавить `docker-compose.yml` с `postgres` и `qdrant`;
- использовать `nomic-embed-text` как первую embedding-модель;
- использовать Qdrant collection `documents`;
- оставить `/chat` как простой Ollama smoke endpoint;
- добавить отдельный `/rag/chat`, который возвращает ответ и `sources`;
- держать backend слоистым: config, clients, models, services, scripts.

Вывод:

- M1 должен быть максимально прозрачным: ingestion, retrieval, prompt и sources должны легко проверяться;
- до добавления агентов и router важно убедиться, что простой single-collection RAG работает и не галлюцинирует без источников.

## 2026-07-06: Первый Успешный End-To-End RAG

Контекст:

- Qdrant и PostgreSQL подняты через Docker Compose;
- seed-документы загружены в Qdrant collection `documents`;
- embedding-модель: `nomic-embed-text`;
- RAG endpoint: `/rag/chat`;
- генеративная модель: `gemma3:12b`;
- тестовый вопрос: "Какие проблемы с notifications влияют на enterprise-клиентов?"

Наблюдение:

- `/health` показал:
  - `ollama_available: true`;
  - `embedding_model: nomic-embed-text`;
  - `qdrant_collection: documents`;
  - `qdrant_collection_exists: true`.
- Первый `/rag/chat` с `top_k=5` вернул релевантный grounded answer, но среди sources были шумные chunks:
  - `Incident Note: Задержки Slack Notifications В Марте 2026`, score около `0.798`;
  - `Архитектура Уведомлений TaskFlow AI`, score около `0.777`;
  - `Slack уведомления приходят слишком поздно`, score около `0.697`;
  - нерелевантные chunks `CSV Import V2` и `Search`.
- Повторный `/rag/chat` с `top_k=3` вернул только релевантные sources:
  - incident note про задержки Slack notifications;
  - архитектуру notifications;
  - support ticket про задержку Slack уведомлений.
- Ответ модели был основан на источниках:
  - задержки Slack notifications на `15-20 минут`;
  - причина: Slack workspace rate limits;
  - impact: Project Managers жаловались на потерю оперативности.
- Latency для чистого `top_k=3` ответа: около `2503 ms`.

Решение:

- считать M1 single-collection RAG успешно запущенным;
- для маленького seed dataset временно использовать `top_k=3` как более чистый default для ручных проверок;
- следующим улучшением добавить score threshold и/или metadata filter по `feature`;
- оставить `sources` в API, потому что они критичны для отладки retrieval и groundedness.

Вывод:

- первая полная цепочка работает: `question -> embedding -> Qdrant retrieval -> prompt -> gemma3:12b -> grounded answer + sources`;
- retrieval уже находит правильные документы по смыслу;
- качество ответа сильно зависит от того, какие chunks попали в prompt;
- следующий инженерный шаг: уменьшить шум retrieval через filters/threshold/reranking, а не увеличивать `top_k` без контроля.

## 2026-07-06: Retrieval Noise Control

Контекст:

- первый RAG с `top_k=5` вернул три релевантных chunks и два шумных chunks;
- `top_k=3` дал более чистый prompt;
- нужно дать backend простой механизм отсечения слабых результатов без усложнения архитектуры.

Решение:

- добавить опциональный `score_threshold` в `/rag/chat`;
- оставить default threshold выключенным, чтобы не ломать retrieval на маленьком датасете;
- разрешить задавать threshold на конкретный запрос;
- добавить компактный `jq` пример, который показывает `score`, `title`, `source_type`, `feature` без полного `content`.

Вывод:

- на раннем этапе лучше явно видеть scores и sources;
- `score_threshold` полезен как первый простой фильтр шума;
- дальше стоит добавить metadata filters по `feature` и, позже, reranking.

## 2026-07-06: Metadata Filtering По Feature

Контекст:

- после добавления `score_threshold` retrieval стал чище, но threshold сам по себе не понимает доменную структуру;
- в Qdrant payload уже есть поле `feature`, например `notifications`, `csv_import`, `search`;
- следующий слой качества retrieval - использовать metadata filtering до сборки prompt.

Решение:

- добавить в `/rag/chat` поле `features`;
- передавать `features` в Qdrant payload filter;
- использовать `MatchAny`, чтобы chunk проходил, если содержит хотя бы одну из запрошенных фич;
- возвращать примененный список `features` в API response;
- добавить README-пример с `features:["notifications"]`.

Вывод:

- metadata filtering помогает отсекать семантически похожий, но доменно нерелевантный шум;
- это первый шаг к будущему collection routing и persona-aware retrieval;
- на большом корпусе feature filters будут важнее, чем простое увеличение `top_k`.

## 2026-07-06: Rule-Based Feature Extraction

Контекст:

- ручной `features:["notifications"]` улучшает retrieval, но пользователю неудобно каждый раз указывать feature;
- нужен первый маленький шаг к будущему router без ML/fine-tune;
- на M1 достаточно простых правил по ключевым словам.

Решение:

- добавить `FeatureExtractor`;
- извлекать features из текста вопроса, если пользователь не передал `features` вручную;
- оставить ручные `features` приоритетнее автоопределения;
- начать с правил для `notifications`, `csv_import`, `permissions`, `reports`, `search`, `webhooks`, `integrations`, `tasks`, `projects`, `sprints`.

Вывод:

- это первый rule-based router для retrieval;
- он не заменяет будущий CPU-router, но уже улучшает UX;
- дальше можно сравнить rule-based extraction с embedding/router classifier и fine-tuned classifier.

## 2026-07-06: Synthetic Corpus Expansion

Контекст:

- маленький seed dataset хорошо подходит для проверки pipeline, но слишком "тепличный" для проверки retrieval;
- на 1000 документов сразу идти рано: сложнее дебажить, труднее глазами понять, где именно retrieval начал ошибаться;
- выбран промежуточный шаг: контролируемый synthetic corpus на 100-150 документов/строк.

Решение:

- добавить deterministic generator `backend/scripts/generate_synthetic_corpus.py`;
- создать generated corpus в отдельных папках/файлах, не смешивая его с ручным starter dataset;
- покрыть features: `notifications`, `csv_import`, `permissions`, `reports`, `search`, `webhooks`, `integrations`, `tasks`, `projects`, `sprints`;
- добавить похожие и запутывающие связи между features через `related_feature`;
- сгенерировать:
  - 40 technical markdown docs;
  - 12 release/incident notes;
  - 50 support ticket rows;
  - 20 user review rows;
  - 30 metrics rows.

Вывод:

- generated corpus дает около `152` новых документов/строк;
- следующий тест должен показать, насколько retrieval устойчив при большем числе похожих документов;
- главная гипотеза: `features` filter и `score_threshold` должны стать заметно важнее после расширения корпуса.

## 2026-07-06: Source Type Filtering

Контекст:

- после расширения корпуса `features:["notifications"]` успешно убрал межфичевый шум;
- внутри одной feature появились конкурирующие релевантные документы: release notes, RFC, architecture, runbook, incident, support tickets;
- для PO-вопросов часто нужны `incident_note`, `support_ticket`, `metric_row`, `release_note`;
- для Developer-вопросов чаще нужны `markdown`, `openapi`, `runbook`, `incident_note`.

Наблюдение:

- после расширения корпуса top results по `notifications` подняли generated release/RFC/runbook выше исходного support ticket;
- это не ошибка feature filter: все документы действительно относятся к `notifications`;
- проблема стала не "не та feature", а "не тот тип evidence для роли/вопроса".

Решение:

- добавить в `/rag/chat` поле `source_types`;
- реализовать Qdrant payload filter по `source_type`;
- объединять `features` и `source_types` через `must` условия;
- возвращать примененные `source_types` в response;
- добавить README-примеры для PO-oriented и Developer-oriented retrieval.

Вывод:

- `features` отвечает на вопрос "про какую область продукта искать";
- `source_types` отвечает на вопрос "какой тип evidence нужен";
- это следующий шаг к persona-aware retrieval и будущему router.

## 2026-07-06: Source Diversity Layer

Контекст:

- `source_types` filter помог выбрать нужный тип evidence, но top results начали забиваться похожими generated support tickets;
- несколько support tickets имели почти одинаковый title и очень близкие scores;
- это реальная RAG-проблема: даже релевантные chunks могут быть слишком однотипными и ухудшать prompt.

Решение:

- добавить простую source diversity фильтрацию перед сборкой prompt;
- по умолчанию ограничить `max_sources_per_title=1`;
- разрешить дополнительно ограничивать `max_sources_per_source_type` и `max_sources_per_source_path`;
- возвращать примененные diversity-настройки в response.

Вывод:

- source diversity не заменяет reranking, но быстро защищает prompt от дублей;
- следующий более умный слой — reranker или grouping по evidence type;
- для маленького pet-проекта этот слой уже помогает увидеть, как context builder начинает управлять качеством ответа.

## 2026-07-06: Candidate Pool Before Diversity

Контекст:

- при `top_k=8` и `max_sources_per_source_type=1` prompt стал чище;
- но после diversity часть candidates отбрасывалась, а backend не добирал замену из следующих Qdrant results;
- из-за этого полезный `metric_row` мог не попасть в финальный контекст.

Решение:

- искать в Qdrant не финальный `top_k`, а расширенный `candidate_k = top_k * 3`;
- затем применять `score_threshold`;
- затем применять source diversity / deduplication;
- затем обрезать sources до финального `top_k` перед сборкой prompt;
- возвращать `retrieval.requested_top_k`, `retrieval.candidate_k` и `retrieval.final_top_k` в API response.

Вывод:

- deduplication уже частично реализован через `max_sources_per_title=1`;
- source diversity — это более общий механизм, который ограничивает повторения по `title`, `source_type` и `source_path`;
- candidate pool нужен не вместо deduplication, а вместе с ним: он дает системе больше вариантов, из которых можно собрать разнообразный финальный context.

## 2026-07-06: Rule-Based Query Router For Metrics

Контекст:

- `metric_row` оказался релевантным для вопроса про изменившиеся метрики, но имел score около `0.62`;
- при общем `score_threshold=0.68` такой источник отсекается;
- глобально снижать threshold опасно, потому что в обычных PO-вопросах это увеличит retrieval noise.

Решение:

- добавить небольшой rule-based query router;
- если вопрос похож на metric intent, backend автоматически:
  - добавляет PO-friendly `source_types`: `metric_row`, `incident_note`, `support_ticket`, `release_note`;
  - снижает effective `score_threshold` до `0.60`;
- если пользователь явно передал `source_types` или `score_threshold`, router их не переопределяет;
- если вопрос содержит отрицательные паттерны вроде "без метрик", metric hint не применяется;
- для таких negative metric вопросов prompt получает строгое дополнительное правило не упоминать числовые KPI, проценты, счетчики тикетов, adoption, latency/delay metrics и рекомендации про метрики;
- API возвращает `query_hints`, чтобы было видно, какие правила сработали.

Вывод:

- это не LLM-router, а прозрачный domain-specific routing layer;
- query router может влиять не только на retrieval, но и на prompt policy;
- для pet-проекта такой слой полезнее, чем преждевременный reranker;
- риск ложных срабатываний сохраняется, поэтому важно логировать `query_hints` и тестировать positive/negative examples.
- похожие positive/negative тесты стоит позже сделать для других intent: incidents, support tickets, release notes, technical/root-cause.

## 2026-07-06: Context Sanitization For Negative Metric Requests

Контекст:

- `qwen2.5:14b` хорошо соблюдал правило "без метрик";
- `gemma3:12b` продолжал вытаскивать числа из context, даже после более строгого prompt rule;
- это показало границу prompt engineering: если запрещенные факты лежат в prompt, модель может все равно использовать их.

Решение:

- для `query_hints.metric_negative_marker=true` включить `context_policy.numeric_line_sanitization=true`;
- перед сборкой prompt удалять строки с numeric/KPI-heavy patterns: проценты, ticket counters, adoption, latency/delay metrics;
- дополнительно чистить title chunks, если title сам содержит numeric/delay metric;
- оригинальные `sources` оставлять в API response для отладки, а в prompt передавать sanitized copies.

Вывод:

- это не замена retrieval, а policy layer между retrieval и prompt;
- в production RAG иногда нужно не только говорить модели "не используй X", но и не давать ей X в prompt;
- context sanitization стоит применять точечно, только когда пользовательское ограничение явно распознано.

Результат retest:

- `gemma3:12b` перестал упоминать `47`, `61%`, `48%` после включения `context_policy.numeric_line_sanitization=true`;
- `qwen2.5:14b` продолжил хорошо соблюдать no-metrics constraint;
- появился небольшой UX-артефакт: sanitized title может отображаться как `Источник без числовых метрик`.

TODO:

- улучшить отображение sanitized titles: не заменять title текстом-заглушкой, а скрывать title из prompt metadata или хранить отдельное `prompt_title`;
- вести проверки через `research/RAG_EVALUATION_CHECKLIST.md`;
- позже автоматизировать checklist в evaluation script.

## 2026-07-06: First RAG Evaluation Pass

Контекст:

- после добавления query router, source diversity и context sanitization нужен baseline, чтобы не улучшать retrieval вслепую;
- был прогнан `research/RAG_EVALUATION_CHECKLIST.md` на `gemma3:12b` и `qwen2.5:14b`;
- цель evaluation — проверить не только ответы моделей, но и policy layers: `score_threshold`, `query_hints`, `context_policy`, `source_types`, `candidate_k`, diversity.

Что Сработало:

- metric intent: router корректно снизил threshold до `0.60`, `metric_row` попал в context, обе модели использовали `notification_delivery_delay`;
- negative metric intent: `context_policy.numeric_line_sanitization=true` удержал обе модели от KPI/процентов;
- technical root cause: обе модели нашли Slack rate limits и aggressive retry/backoff;
- no-answer ARR: обе модели не выдумали точный ARR loss, `qwen2.5:14b` лучше запросил недостающие данные.

Что Нашли:

- release notes запрос `Какие изменения по notifications были в release notes?` ошибочно включал `metric_intent=true`;
- причина: marker `изменен` срабатывал как substring внутри слова `изменения`;
- source diversity stress показал, что для вопроса про жалобы клиентов нужны отдельные support-feedback hints, иначе markdown/release/incident могут доминировать над tickets.

Решение:

- убрать широкие metric markers `изменил`, `изменен`, `изменён`;
- оставить metric intent на более явных сигналах: `метрик`, `metric`, `adoption`, `tickets`, `вырос/снизил`, `delay` и т.п.;
- release notes focus должен оставаться release-notes intent, а не metric intent.

Вывод:

- evaluation быстро окупилась: один прогон поймал ложноположительное router rule;
- перед добавлением новых router intents нужно прогонять checklist, чтобы не чинить один сценарий ценой другого;
- следующий слой после фикса metric router — support feedback intent для вопросов про жалобы клиентов.

## 2026-07-06: Support Feedback Intent

Контекст:

- evaluation Test 4 `Какие жалобы клиентов чаще всего встречаются по notifications?` показал, что generic retrieval приносит много `markdown`/`release_note`;
- для вопроса про жалобы клиентов ожидаем primary evidence из `support_ticket`, а incident/metrics могут быть вспомогательными;
- без отдельного intent router отвечает правильно, но context не оптимален: support tickets появляются поздно.

Решение:

- добавить rule-based `support_feedback_intent`;
- markers: `жалоб`, `отзыв`, `feedback`, `клиенты сообщают`, `support`, `тикет`, `tickets`;
- если пользователь не передал `source_types`, router выставляет `support_ticket`, `incident_note`, `metric_row`;
- metric intent имеет приоритет, чтобы вопросы про метрики не превращались в support feedback intent.

Вывод:

- query router постепенно превращается в domain policy layer;
- новые intents нужно добавлять маленькими шагами и сразу проверять checklist;
- следующий retest должен показать, ушло ли доминирование markdown/release docs в Test 4.

Результат regression:

- metric intent не сломался: `metric_intent=true`, `score_threshold=0.60`, `metric_row` остается в sources;
- release notes focus больше не включает metric intent: `metric_intent=false`, `score_threshold=0.68`;
- support feedback intent сработал: `support_feedback_intent=true`, `source_types=["support_ticket","incident_note","metric_row"]`;
- no-answer ARR не сломался: модель не назвала точный ARR loss и запросила недостающие revenue/account данные.

Отдельное Наблюдение По Conversation Context:

- текущий `/rag/chat` endpoint stateless: каждый запрос обрабатывается независимо;
- multi-turn memory / chat history пока не реализованы и не проверялись;
- чтобы модель отвечала на follow-up вопросы по своему предыдущему ответу, нужно передавать историю диалога в prompt или хранить её в PostgreSQL;
- это отдельный будущий слой, не часть текущего single-turn RAG retrieval.

## 2026-07-06: Technical Root Cause Intent

Контекст:

- evaluation Test 5 уже показывал хорошее поведение, если вручную передавать `source_types=["markdown","incident_note","support_ticket"]`;
- для вопросов "почему", "какая техническая причина", "root cause" ожидаем technical evidence, а не только PO summary;
- это следующий естественный router intent после metrics и support feedback.

Решение:

- добавить rule-based `technical_root_cause_intent`;
- markers: `техническ`, `причин`, `root cause`, `почему`, `rate limits`, `retry`, `backoff`, `worker`, `очеред`, `api`;
- если пользователь не передал `source_types`, router выставляет `markdown`, `incident_note`, `support_ticket`;
- metric и support feedback intents имеют приоритет, чтобы не конфликтовать с уже настроенными сценариями.

Вывод:

- technical/root-cause intent формализует успешный ручной retrieval pattern;
- теперь пользователь может задавать технический вопрос без ручного `source_types`;
- Test 5 в evaluation checklist должен проверять `query_hints.technical_root_cause_intent=true`.

Результат retest:

- `technical_root_cause_intent=true`;
- router автоматически выставил `source_types=["markdown","incident_note","support_ticket"]`;
- sources включили incident note, known issue, RFC, runbook, architecture и support tickets;
- обе модели назвали Slack API rate limits и aggressive retry/backoff у delivery worker как техническую причину.

Mini-Evaluation На 5 Формулировках:

- успешно сработали вопросы про "техническая причина", "почему", "delivery worker", "Slack API или backend";
- проблемный кейс: `Как retry/backoff влияет на задержки уведомлений?`;
- он ошибочно включал `metric_intent=true`, потому что marker `задержк` относился к metric intent, а metric intent имел приоритет выше technical intent.

Решение Priority Conflict:

- добавить strong technical markers: `root cause`, `rate limit(s)`, `retry`, `backoff`, `worker`;
- если в вопросе есть strong technical marker, `technical_root_cause_intent` побеждает metric intent;
- это сохраняет metric intent для вопросов про метрики, но корректно маршрутизирует вопросы про retry/backoff.

Дополнительный Результат Retest:

- после priority fix вопрос `Как retry/backoff влияет на задержки уведомлений?` стал корректно включать `technical_root_cause_intent=true`;
- но при baseline `score_threshold=0.68` retrieval вернул `final_top_k=0`;
- причина: mixed-language technical query (`retry/backoff`) хуже матчится с embeddings, а релевантные chunks остаются ниже общего threshold.

Решение:

- для `technical_root_cause_intent` добавить `technical_root_cause_score_threshold`;
- если пользователь не передал `score_threshold`, снижать effective threshold до `0.60`;
- риск шума компенсируется тем, что technical intent одновременно ограничивает `source_types` до `markdown`, `incident_note`, `support_ticket`.

## 2026-07-06: Qwen3 / Qwen3.5 / Gemma4 Mini-Evaluation

Контекст:

- после появления новых локальных моделей нужно сравнить их не на одном prompt, а на текущих RAG scenarios;
- проверялись `qwen2.5:14b`, `qwen3:14b`, `qwen3.5:9b-q8_0`, `gemma4:12b`;
- scenarios: metric intent, negative metric, support feedback, technical/root-cause, no-answer ARR;
- полные результаты сохранены в `research/model_evaluation_latest.jsonl`.

Latency / Stability:

- `qwen2.5:14b`: среднее около `12.1s`, 5/5 непустых ответов;
- `qwen3:14b`: среднее около `17.4s`, 5/5 непустых ответов;
- `qwen3.5:9b-q8_0`: среднее около `37.3s`, 4/5 пустых ответов;
- `gemma4:12b`: среднее около `25.0s`, 5/5 непустых ответов.

Наблюдения:

- `qwen2.5:14b` остается самым стабильным baseline для PO/RAG: хороший баланс скорости, структуры и groundedness;
- `qwen3:14b` выглядит сильным конкурентом: ответы компактные, grounded, без thinking leakage, но медленнее `qwen2.5:14b`;
- `gemma4:12b` хорошо держит groundedness и no-answer ARR, но медленнее и иногда более сухая/формальная;
- `qwen3.5:9b-q8_0` пока нельзя оценивать как candidate: модель часто возвращала пустой `response`, нужна отдельная диагностика Ollama/template/options.

Качество По Сценариям:

- metric intent: `qwen2.5:14b` и `qwen3:14b` отвечают строго по `notification_delivery_delay`; `gemma4:12b` добавляет больше метрик из incident context;
- negative metric: все непустые модели соблюдают no-metrics policy, `gemma4:12b` особенно аккуратна;
- support feedback: все непустые модели находят задержки Slack notifications как главную жалобу;
- technical/root-cause: все непустые модели объясняют retry/backoff и Slack rate limits, `qwen3.5:9b-q8_0` дал хороший ответ только в этом сценарии;
- no-answer ARR: `qwen3:14b` и `gemma4:12b` лучше всех отказались от точного ARR loss; `qwen2.5:14b` частично смешал русский и китайский в ответе, что является regression risk.

Вывод:

- текущий default пока не менять: `qwen2.5:14b` остается основным PO/RAG baseline;
- `qwen3:14b` стоит добавить как нового кандидата для следующих сравнений;
- `gemma4:12b` можно держать как strict grounded/no-answer candidate;
- `qwen3.5:9b-q8_0` нужно отдельно диагностировать перед дальнейшим сравнением.

## 2026-07-06: Qwen3.5 Empty Response Diagnosis

Контекст:

- в mini-evaluation `qwen3.5:9b-q8_0` вернул пустой `response` в 4 из 5 RAG scenarios;
- прямой `/api/generate` на коротких prompt отвечал нормально;
- responses Ollama содержали отдельное поле `thinking`, а backend читал только `response`.

Диагностика:

- `/api/chat` с `think:false` возвращал нормальный `message.content` и не генерировал `thinking`;
- `/api/generate` также принимает `think:false`;
- на RAG-like prompt `think:false` убрал `thinking` и резко сократил генерацию.

Решение:

- добавить параметр `think` в `OllamaClient.generate`;
- передавать `think=False` в `/rag/chat`;
- также передавать `think=False` в простой `/chat`, чтобы thinking-модели не отдавали внутренние рассуждения пользователю.

Результат Retest:

- `qwen3.5:9b-q8_0` перестал возвращать пустые RAG responses;
- latency на проверенных scenarios снизилась примерно до `6.6-8.9s`;
- качество требует отдельной повторной model evaluation, потому что теперь модель начала реально отвечать.

Вывод:

- проблема была не только в качестве модели, а в режиме thinking/template;
- для пользовательского PO-assistant default policy должна быть "не показывать thinking";
- `qwen3.5:9b-q8_0` снова стоит рассматривать как candidate после повторного evaluation.

## 2026-07-06: Qwen3.5 9B Evaluation After Think=False

Контекст:

- после диагностики `qwen3.5:9b-q8_0` был добавлен backend default `think=False`;
- дополнительно скачан и протестирован `qwen3.5:9b` как более легкий/default quantized вариант;
- цель: проверить, решает ли `think=False` проблему пустых ответов и насколько 9B practical по latency/quality.

Результат:

- `qwen3.5:9b` прошел 5/5 RAG scenarios без пустых ответов;
- средняя latency около `4.6s`, что быстрее `qwen2.5:14b`, `qwen3:14b`, `gemma4:12b` и ранее проверенного `qwen3.5:9b-q8_0`;
- policy layers сработали корректно: metric intent, negative metric, support feedback, technical/root-cause, no-answer ARR.

Наблюдения По Качеству:

- metric intent: модель нашла `notification_delivery_delay`, но также добавила adoption/support tickets из incident context как дополнительные данные;
- negative metric: no-metrics policy соблюдена, ответ без числовых KPI;
- support feedback: ответ полезный, но довольно длинный и включает много смежных деталей;
- technical/root-cause: сильный ответ по retry/backoff, 429, exponential backoff и queue growth;
- no-answer ARR: корректно отказалась считать ARR loss и запросила revenue/contract/customer data.

Вывод:

- `qwen3.5:9b` стал неожиданно сильным кандидатом для fast/default RAG model;
- по скорости он выглядит лучше текущего `qwen2.5:14b`;
- по строгости нужно проверить дополнительные negative/groundedness cases, потому что модель склонна расширять ответ смежными метриками;
- следующий честный comparison: `qwen2.5:14b` vs `qwen3:14b` vs `qwen3.5:9b` на полном checklist после `think=False`.

## 2026-07-06: Release Notes Intent

Контекст:

- evaluation ранее поймала ложное срабатывание metric intent на запрос `Какие изменения по notifications были в release notes?`;
- после удаления широких metric markers запрос перестал считаться metric intent, но release-notes routing еще не был явным;
- для release questions важно отделять shipped changes от incidents/support feedback.

Решение:

- добавить rule-based `release_notes_intent`;
- markers: `release note(s)`, `релиз`, `релизн`, `changelog`, `change log`, `что было выпущено`, `что выпустили`, `изменения`;
- если пользователь не передал `source_types`, router выставляет строго `source_types=["release_note"]`;
- metric intent имеет приоритет, чтобы запросы вроде "какие метрики в release notes" не теряли metric behavior.

Вывод:

- strict `release_note` routing помогает не смешивать release changes с incident/support evidence;
- если позже понадобится richer answer, можно расширить до `release_note + incident_note`, но первый baseline должен быть строгим.

Результат retest:

- `release_notes_intent=true`;
- router автоматически выставил `source_types=["release_note"]`;
- `final_top_k=1`, найден только `Release Note 2026-01: notifications`;
- `qwen3.5:9b` и `qwen3:14b` корректно перечислили shipped changes без подмешивания incidents/support tickets.

## 2026-07-06: Incident Intent

Контекст:

- после metrics, support feedback, technical/root-cause и release notes остался последний основной router intent — incidents;
- incident questions обычно спрашивают не только root cause, но и что случилось, impact, mitigation и follow-up;
- для такого ответа нужны `incident_note` как primary evidence, а `support_ticket` и `metric_row` могут дать подтверждение customer impact.

Решение:

- добавить rule-based `incident_intent`;
- markers: `incident`, `инцидент`, `что случилось`, `что произошло`, `impact`, `влияние`, `последств`, `mitigation`, `affected`, `пострад`, `эскалац`;
- если пользователь не передал `source_types`, router выставляет `incident_note`, `support_ticket`, `metric_row`;
- technical/root-cause intent имеет приоритет, если вопрос явно про `root cause`, `retry`, `backoff`, `worker` или `rate limits`;
- release/support/metric intents также сохраняют свои приоритеты, чтобы incident intent не перехватывал их сценарии.

Вывод:

- incidents intent закрывает основной RAG-router roadmap перед PostgreSQL слоем;
- следующий retest должен проверить, что incident summary отвечает про what happened, impact и mitigation, а не превращается только в technical answer.

Результат retest:

- `incident_intent=true`;
- router автоматически выставил `source_types=["incident_note","support_ticket","metric_row"]`;
- sources стали incident/support-oriented: main notification incident, related integration incident и support feedback;
- `qwen3:14b` сфокусировался на основном notifications incident: задержки Slack notifications, impact, tickets/adoption;
- `qwen3.5:9b` дал более широкий ответ и объединил два мартовских incident-а: delivery delays и Slack integration/OAuth scopes.

Наблюдение:

- для broad incident questions широкий ответ `qwen3.5:9b` полезен;
- для узкого "тот самый incident" ответа `qwen3:14b` оказался строже;
- позже можно добавить уточняющий router/prompt rule: если вопрос просит "мартовский инцидент с notifications", не смешивать related integration incident без явной необходимости.

## 2026-07-06: Full Model Evaluation After Router Roadmap

Контекст:

- после закрытия основных router intents нужно проверить весь активный пул моделей на полном checklist;
- проверялись: `qwen2.5:7b-instruct-q8_0`, `qwen3.5:9b`, `qwen2.5:14b`, `qwen3:14b`, `gemma4:12b`;
- scenarios: metric intent, negative metric, general PO summary, support feedback, technical/root-cause, release notes, no-answer ARR, incident summary;
- результаты сохранены локально в `research/full_model_evaluation_latest.jsonl`.

Stability / Latency:

- все модели дали 8/8 непустых ответов;
- CJK/китайский после `think=False` не протекал;
- средняя latency:
  - `qwen3:14b`: около `10.5s`;
  - `qwen2.5:7b-instruct-q8_0`: около `10.7s`;
  - `qwen2.5:14b`: около `11.7s`;
  - `qwen3.5:9b`: около `12.1s`;
  - `gemma4:12b`: около `14.2s`.

Наблюдения По Моделям:

- `qwen3:14b` показал лучший баланс скорости, строгости и качества; ответы компактные и grounded;
- `qwen2.5:14b` остается хорошим baseline, но после `think=False` уже не выглядит однозначно быстрее/лучше `qwen3:14b`;
- `qwen3.5:9b` сильный fast challenger: качественные ответы, хорошо держит no-answer и technical scenarios, но часто расширяет ответ смежными фактами и пишет длиннее;
- `qwen2.5:7b-instruct-q8_0` surprisingly usable: короткие и стабильные ответы, хороший fallback, но беднее по структуре и глубине;
- `gemma4:12b` grounded и аккуратна, но чаще verbose и медленнее, особенно в metric/general/support/incident summaries.

Качество По Сценариям:

- metric intent: `qwen2.5:14b` и `qwen3:14b` наиболее строго отвечают по `notification_delivery_delay`; `qwen3.5:9b` и `gemma4:12b` добавляют adoption/support ticket metrics как related context;
- negative metric: все модели соблюли no-metrics policy;
- release notes: release intent дал чистый `release_note` context, все модели ответили корректно;
- technical/root-cause: все модели объяснили retry/backoff, `429` и rate limits; `qwen3.5:9b` дал самый подробный technical answer;
- no-answer ARR: все модели отказались считать точный ARR loss и запросили недостающие financial/customer data;
- incident summary: `qwen3:14b` строже держится основного notifications incident, `qwen3.5:9b` и `gemma4:12b` дают более широкий summary с related integration incident.

Обновленная Модельная Карта:

- Primary quality candidate: `qwen3:14b`;
- Current baseline / stable comparator: `qwen2.5:14b`;
- Fast challenger: `qwen3.5:9b`;
- Fast fallback: `qwen2.5:7b-instruct-q8_0`;
- Strict grounded candidate: `gemma4:12b`.

Вывод:

- router roadmap можно считать стабилизированным для M1 single-turn RAG;
- перед сменой default model стоит еще прогнать несколько no-answer/negative constraints на `qwen3:14b` и `qwen3.5:9b`;
- следующий архитектурный этап — PostgreSQL слой: request logs, evaluation runs, chat history и будущий conversation context.

## 2026-07-06: Первый PostgreSQL Слой Для RAG Logs

Контекст:

- single-turn RAG pipeline уже стабилизирован: retrieval, diversity, query router и context policy работают как отдельные слои;
- следующий шаг — добавить PostgreSQL без преждевременного multi-turn memory;
- цель первого DB шага — observability: сохранять, какой вопрос пришел, какой ответ дала модель, какие sources были использованы и какие router/retrieval policy сработали.

Решение:

- добавить отдельный backend пакет `app/db` для SQLAlchemy base/session/models;
- использовать async SQLAlchemy + `asyncpg`, потому что зависимости уже есть в backend;
- создать таблицы `rag_request_logs` и `rag_source_logs`;
- создавать таблицы на старте через `metadata.create_all()` как временный early-stage подход до Alembic;
- логировать `/rag/chat` best-effort: недоступная БД не должна ломать RAG answer;
- в `rag_source_logs` сохранять не полный chunk, а короткий `content_excerpt`, чтобы PostgreSQL не превращался во второе хранилище документов рядом с Qdrant.

Вывод:

- PostgreSQL пока является системной памятью и audit trail, а не частью prompt context;
- такой слой поможет анализировать реальные запросы, latency, качество retrieval и поведение router;
- следующий DB шаг: добавить chat sessions / message history и отдельную таблицу evaluation runs, но подключать их к RAG context нужно позже и осторожно.

## 2026-07-06: Chat History Без Multi-Turn Memory

Контекст:

- после RAG logs нужен следующий слой PostgreSQL: история пользовательских диалогов;
- при этом single-turn RAG уже стабилен, и нельзя незаметно изменить качество ответов, начав подмешивать старые сообщения в prompt;
- цель этапа — сохранить conversation history как данные, но не превращать ее в retrieval/memory policy.

Решение:

- добавить таблицы `chat_sessions` и `chat_messages`;
- добавить `session_id` в `/chat` и `/rag/chat` requests;
- возвращать `session_id`, `user_message_id` и `assistant_message_id` в responses, если запись в PostgreSQL успешна;
- сохранять пары сообщений `user`/`assistant` best-effort, чтобы недоступная БД не ломала inference;
- пока не добавлять FK из `rag_request_logs` в `chat_messages`, потому что текущий early-stage `create_all()` не мигрирует уже созданные таблицы.

Вывод:

- теперь backend умеет хранить историю общения, но RAG behavior остается прежним;
- это правильная промежуточная ступень перед conversation context: сначала собрать данные и понять форму сессий, потом проектировать memory summarization/context window;
- перед production-like этапом понадобится Alembic, чтобы безопасно добавлять связи и индексы к уже существующим таблицам.

## 2026-07-06: Evaluation Runs В PostgreSQL

Контекст:

- после стабилизации router roadmap мы начали регулярно сравнивать модели на одном и том же RAG checklist;
- локальные `.jsonl` файлы полезны как быстрый artifact, но их неудобно сравнивать, фильтровать и связывать с моделью/сценарием;
- нужен PostgreSQL слой для evaluation history, но без превращения evaluation в часть пользовательского chat history.

Решение:

- добавить таблицу `evaluation_runs` как шапку одного прогона: название, checklist version, список моделей, статус, notes;
- добавить таблицу `evaluation_results` как строку на пару scenario/model;
- сохранять prompt, response, latency, sources summary, retrieval, query_hints, context_policy и quality_flags;
- сделать CLI script `python -m scripts.run_rag_evaluation`, который вызывает реальный `/rag/chat` API, а не внутренний service напрямую;
- оставить `quality_flags` эвристическими: они ловят очевидные regressions, но не заменяют ручную оценку groundedness/persona fit.

Вывод:

- теперь модельные сравнения можно хранить как историю экспериментов, а не как разрозненные локальные файлы;
- запуск через API path проверяет больше системы: request schema, router, retrieval, LLM call, response schema и DB persistence;
- следующий шаг после накопления нескольких runs — сделать compact report/query layer, чтобы сравнивать модели по latency, source_count и failed flags.

## 2026-07-06: Compact Evaluation Reporting

Контекст:

- после добавления `evaluation_runs` и `evaluation_results` данные начали сохраняться в PostgreSQL, но смотреть их через ручной SQL неудобно;
- нужен быстрый способ увидеть последние runs и понять, где появились слабые места: ошибки, `zero_sources`, failed quality flags или высокая latency;
- на этом этапе не нужен UI: достаточно CLI summary, который не выводит полный текст prompt/response.

Решение:

- добавить `python -m scripts.report_evaluation_runs list` для последних runs;
- добавить `python -m scripts.report_evaluation_runs summary` для агрегатов по последнему или указанному run;
- считать summary по моделям и сценариям: avg latency, avg source_count, errors, zero-source cases, failed boolean flags;
- не выводить полный response content, чтобы report оставался компактным и безопасным для терминала.

Вывод:

- evaluation слой теперь не только сохраняет результаты, но и помогает быстро читать их как инженерный сигнал;
- это подготовка к будущим memory/context изменениям: перед изменением RAG behavior можно будет прогонять checklist и сравнивать summaries до/после.

## 2026-07-06: Targeted Evaluation Fixes And Full Five-Model Run

Контекст:

- первый compact report по 3 моделям показал два сигнала: `metric_intent` не получал `metric_row`, а `no_answer_groundedness` не засчитывал корректные ответы Qwen;
- пользователь справедливо заметил, что текущий рабочий пул шире: `qwen2.5:7b-instruct-q8_0`, `qwen3.5:9b`, `qwen3:14b`, `qwen2.5:14b`, `gemma4:12b`;
- перед полным 5x8 evaluation нужно было сначала починить известные сигналы, чтобы не тратить длинный прогон на уже понятные проблемы.

Диагностика:

- `metric_intent` router выставлял `source_types=["metric_row","incident_note","support_ticket","release_note"]`, но vector ranking выбирал более текстовые chunks: `release_note`, `incident_note`, `support_ticket`;
- metric-only retrieval показывал, что `metric_row` находится при `score_threshold=0.60`, значит проблема была не в данных, а в отсутствии source-type floor;
- no-answer ответы Qwen были корректными: "контекст не предоставляет", "точные цифры отсутствуют", "конкретная сумма потерь не упоминается", но marker list был слишком узким.

Решение:

- добавить `query_hints.required_source_types=["metric_row"]` для metric intent;
- в `RagService` добавить supplemental search по обязательным source types, если основной candidate pool их не содержит;
- расширить no-answer эвристику общими маркерами отсутствующих данных, не привязанными к одной модели;
- изменить `RagChatResponse.retrieval` на `dict[str, Any]`, потому что retrieval metadata теперь содержит не только числовые счетчики.

Результат:

- targeted run на 5 моделях и 2 сценариях (`metric_intent`, `no_answer_groundedness`) прошел без failed flags;
- полный run `8c8f08d7-a07b-419c-b735-57e8d81a8713`: 5 моделей x 8 сценариев = 40 результатов;
- ошибок нет, `zero_sources=0`, `failed_flags=0` по всем сценариям и моделям;
- средняя latency: `qwen2.5:7b-instruct-q8_0` около `9.9s`, `qwen3:14b` около `11.2s`, `qwen2.5:14b` около `11.6s`, `gemma4:12b` около `12.2s`, `qwen3.5:9b` около `12.4s`.

Вывод:

- compact reporting уже окупился: он поймал regression, направил точечную правку и подтвердил clean full run;
- для metric questions нужен не только broad source filter, но и обязательный metric evidence floor;
- full five-model run теперь можно считать новым baseline перед следующим крупным этапом: multi-turn memory/context policy.

## 2026-07-06: M4.1 Follow-Up Aware RAG

Контекст:

- single-turn RAG был стабилен, но короткий follow-up вроде `А какие из этих проблем самые критичные?` терял тему `notifications`;
- PostgreSQL уже хранил `chat_sessions` и `chat_messages`, поэтому можно было использовать recent session history без добавления long-term memory;
- цель M4.1 — улучшить retrieval для follow-up, не добавляя summary, embeddings истории или LLM-based rewrite.

Решение:

- добавить `ConversationContextService`;
- использовать только rule-based follow-up detection и feature carry-over;
- строить `retrieval_query` из текущего follow-up и последних user messages;
- не подменять оригинальный вопрос пользователя в prompt;
- если текущий вопрос явно содержит новую feature (`csv_import`), считать это topic switch и не переносить старую тему;
- добавить `conversation_context` в `/rag/chat` response;
- сохранять `conversation_context` в evaluation result retrieval snapshot.

Диагностика:

- первый debug snapshot показал шум: `carried_features` извлекались из assistant response и подхватывали лишние features из sources;
- исправление: извлекать carried features только из последних user messages;
- после narrowing `carried_features=["notifications"]` для follow-up continuation.

Результат:

- targeted run `dd57af1d-c66b-4180-a9eb-9a841da436fb`: 5 моделей x 2 сценария (`follow_up_continuation`, `topic_switch`), `errors=0`, `zero_sources=0`, `failed_flags=0`;
- final full run `4b6f2905-c8a8-45a2-99f2-d210080568b7`: 5 моделей x 10 сценариев = 50 результатов;
- full regression: `errors=0`, `zero_sources=0`, `failed_flags=0`;
- средняя latency на full run: `qwen2.5:7b-instruct-q8_0` около `8.3s`, `qwen3:14b` около `9.8s`, `qwen2.5:14b` около `9.7s`, `qwen3.5:9b` около `10.2s`, `gemma4:12b` около `11.8s`.

Вывод:

- первый слой conversational context можно считать успешным;
- rule-based approach оказался достаточным для базовых follow-up и topic switch сценариев;
- следующий memory шаг стоит делать отдельно: topic switch расширение, conversation summary или LLM-based rewrite только после нового targeted plan/evaluation.

## 2026-07-06: M4.2 Follow-Up Policy Hardening

Контекст:

- M4.1 доказал, что recent history помогает базовым follow-up вопросам;
- перед переходом к summary или long-term memory нужно укрепить short-context policy, чтобы меньше ловить неявные баги позже;
- реальные follow-up часто смешивают intents: action plan, metrics, no-metrics, incident или явный topic switch.

Диагностика:

- вопрос `А какие метрики по ним изменились?` находил `reports` через слово `метрики`, хотя это не topic switch, а metric intent внутри предыдущей темы;
- поэтому `reports` стал soft follow-up feature: если вопрос похож на follow-up, один `reports` не должен отменять carry-over;
- explicit switch `Ок, забудь notifications, а теперь про permissions` содержал старую feature в forget-clause, поэтому retrieval query нужно санитизировать.

Решение:

- расширить follow-up markers: action plan, recommendations, no-metrics, metric follow-up;
- добавить topic switch markers: `а теперь про`, `перейдем к`, `забудь`, `сравни с`;
- добавить `topic_switch_detected` и `decision_reason` в `conversation_context`;
- для explicit topic switch строить sanitized retrieval query, например `а теперь про permissions`;
- пересчитывать `current_features` по sanitized topic-switch query, чтобы debug показывал новую тему, а не forget-clause.

Evaluation:

- targeted run `4a9b54a6-b30b-452c-9770-99db61088341`: 5 моделей x 5 новых сценариев, `errors=0`, `zero_sources=0`, `failed_flags=0`;
- full run `ef92858c-99b0-4898-a623-9a3663bba165`: 5 моделей x 15 сценариев = 75 результатов;
- full regression: `errors=0`, `zero_sources=0`, `failed_flags=0`;
- средняя latency на full run: `qwen2.5:7b-instruct-q8_0` около `6.2s`, `qwen3:14b` около `7.4s`, `qwen3.5:9b` около `8.2s`, `qwen2.5:14b` около `8.7s`, `gemma4:12b` около `9.9s`.

Вывод:

- M4.2 укрепил short-context policy без добавления новой памяти;
- explicit topic switch теперь наблюдаем и чище влияет на retrieval;
- следующий этап можно выбирать осознанно: либо еще расширять policy edge cases, либо переходить к M4.3 conversation summary.

## 2026-07-07: M4.3 Conversation Summary

Контекст:

- M4.1/M4.2 закрыли short follow-up и topic switch через recent history, но длинная session все еще могла потерять исходную тему, когда нужная feature выпала из последних сообщений;
- пользователь справедливо предложил не создавать summary "каждые 2-4 сообщения", а привязать trigger к context budget и lifecycle session;
- unload Ollama model не стал trigger: это инфраструктурное событие, а не смысловая граница диалога.

Решение:

- добавить отдельную таблицу `conversation_summaries`, не меняя существующие таблицы;
- реализовать `ConversationSummaryService` как rule-based/extractive baseline без LLM summarization;
- создавать/обновлять summary по token estimate, fallback message count, stale message threshold и idle session boundary;
- использовать summary только для follow-up retrieval query, когда recent user history уже не несет features;
- не использовать summary при explicit topic switch: текущая новая feature и sanitized retrieval query имеют приоритет;
- добавить summary debug fields в `conversation_context`: `summary_available`, `summary_used`, `summary_updated`, `summary_features`, `summary_mode`, `summary_reason`;
- расширить evaluation новыми long-session сценариями: `summary_long_follow_up`, `summary_topic_switch`, `summary_metric_follow_up`, `summary_negative_metric_follow_up`.

Диагностика:

- targeted M4.3 run сначала показал один failed flag: `summary_metric_follow_up` правильно срабатывал как `metric_intent`, но final sources не содержали `metric_row`;
- причина: supplemental search для `required_source_types=["metric_row"]` повторно применял общий score threshold к длинному summary-обогащенному retrieval query;
- исправление: для router-mandated source types supplemental search остается ограниченным по `features` и `source_type`, но не режется тем же score threshold.

Результат:

- targeted run `d48f20eb-0289-44f2-8832-c47de7e99863`: 1 модель x 4 новых summary сценария;
- `errors=0`, `zero_sources=0`, `failed_flags=0`;
- full run `35a9f4df-bf83-4643-9623-d179735016fd`: 5 моделей x 19 сценариев = 95 результатов;
- full regression: `errors=0`, `zero_sources=0`, `failed_flags=0`;
- средняя latency на full run: `qwen2.5:7b-instruct-q8_0` около `5.5s`, `qwen3:14b` около `6.8s`, `qwen3.5:9b` около `7.1s`, `gemma4:12b` около `9.2s`, `qwen2.5:14b-instruct-q8_0` около `15.3s`.

Вывод:

- summary лучше вводить как отдельный наблюдаемый memory layer, а не смешивать с recent history logic;
- rule-based summary дает хороший baseline и debug surface перед будущим LLM-based summarization;
- обязательные source types должны вести себя как evidence floor: если router требует тип источника, fallback retrieval не должен ломаться из-за небольшого падения score на длинном query.

## 2026-07-07: M4.4 LLM-Based Structured Summary

Контекст:

- M4.3 дал стабильный rule-based summary baseline, но для production-like memory нужно попробовать LLM-based summarization;
- важно не смешивать conversation memory с evidence: summary описывает диалог, а факты о продукте по-прежнему должны приходить из Qdrant sources;
- LLM summary потенциально может вернуть плохой JSON, пустой ответ или добавить лишнее, поэтому нужен fallback и validation.

Решение:

- добавить настройки `CONVERSATION_SUMMARY_STRATEGY`, `CONVERSATION_SUMMARY_MODEL`, `CONVERSATION_SUMMARY_TEMPERATURE`;
- сделать `hybrid` strategy: сначала LLM structured summary, при ошибке fallback на rule-based summary;
- просить summarizer возвращать строгий JSON с `main_topics`, `user_goals`, `decisions`, `open_questions`, `constraints`, `summary`;
- сохранять structured summary в `conversation_summaries.metadata_json`, не меняя схему таблицы;
- features для retrieval продолжать извлекать через `FeatureExtractor` из реального текста user messages, а не доверять LLM;
- добавить debug fields: `summary_strategy`, `summary_model`, `summary_structured`, `summary_fallback_used`, `summary_validation_error`.

Результат:

- targeted run `7337aeab-9946-4447-b4ba-258ca56654a4`: 1 сценарий `llm_summary_structured`, `errors=0`, `failed_flags=0`;
- debug snapshot подтвердил `summary_strategy=hybrid`, `summary_model=qwen2.5:3b`, `summary_fallback_used=False`, structured JSON валиден;
- targeted memory regression `1b58271c-9955-4c03-b7f5-7e3ef93b6ac1`: 1 модель x 5 summary/memory сценариев, `errors=0`, `zero_sources=0`, `failed_flags=0`;
- первый full run `31d78815-3424-4270-9d7b-d8a5befd2f0f` был остановлен как diagnostic run: он показал regression в `summary_metric_follow_up` на 2 моделях;
- причина regression: LLM-summary добавлял technical markers вроде `retry`, `worker`, `rate limits`, и router иногда отдавал приоритет technical/release intent над явной формулировкой `А какие метрики...`;
- исправление: explicit metric question markers (`какие метрики`, `метрики по`, `какие показатели`) теперь имеют приоритет над technical markers из summary;
- targeted fix run `f27bd8a3-39d2-43e0-a341-33b73f088a68`: 2 проблемные модели x `summary_metric_follow_up`, `errors=0`, `failed_flags=0`;
- clean full run `8fd546bb-ea64-426e-bd2d-d5350f9becc1`: 5 моделей x 20 сценариев = 100 результатов;
- full regression: `errors=0`, `zero_sources=0`, `failed_flags=0`;
- средняя latency на clean full run: `qwen2.5:7b-instruct-q8_0` около `7.1s`, `qwen3:14b` около `7.3s`, `qwen3.5:9b` около `8.2s`, `gemma4:12b` около `9.2s`, `qwen2.5:14b-instruct-q8_0` около `16.8s`.

Вывод:

- LLM summary можно безопасно вводить поверх rule-based baseline, если есть строгий JSON contract, fallback и observability;
- `metadata_json` оказался полезным extension point: structured memory можно добавить без миграции таблицы;
- следующий логичный шаг после M4.4 - M4.5 prompt memory budget, где recent messages и summary начнут попадать в финальный prompt под контролем token budget.

## 2026-07-07: M4.4.2 Summarizer Model Selection

Контекст:

- ручной review первых LLM summaries показал, что `qwen2.5:3b` технически работает, но теряет decisions/open questions и иногда галлюцинирует features;
- цель не в том, чтобы все модели одинаково хорошо работали на всех задачах, а в том, чтобы выбрать подходящую модель для роли summarizer;
- summary создается не на каждый запрос, поэтому можно выбирать модель крупнее, если качество заметно лучше.

Решение:

- исключить `qwen2.5:14b-instruct-q8_0` из summarizer selection из-за VRAM;
- сравнить candidates: `qwen2.5:7b-instruct-q8_0`, `qwen3.5:9b`, `gemma4:12b`, `qwen3:14b`;
- добавить script `python -m scripts.select_summary_model`, который берет 20 transcript examples, вызывает каждую candidate-модель и сохраняет JSONL/Markdown review artifacts;
- добавить автоматические guardrails: валидный JSON, русский язык, отсутствие hallucinated known features, summary length, наличие user goals/decisions/open questions;
- критерий выбора: минимум 16/20 good/excellent на review и отсутствие critical feature hallucinations.

Результат:

- прогон 20 examples x 4 models = 80 summary calls завершился успешно;
- automatic safe counts: `qwen3.5:9b` 15/20, `qwen2.5:7b-instruct-q8_0` 14/20, `qwen3:14b` 14/20, `gemma4:12b` 13/20;
- `qwen3.5:9b` лучший по automatic guardrails, но почти не сохраняет decisions;
- `qwen2.5:7b-instruct-q8_0` лучше сохраняет decisions, но чаще теряет open questions и иногда галлюцинирует known features;
- ни одна модель пока не достигла порога 16/20 без дополнительных prompt/guardrail улучшений.

Вывод:

- не стоит фиксировать summarizer-модель для M4.5 прямо сейчас;
- следующий шаг: усилить prompt/guardrails, особенно по forbidden features, decisions и open questions, затем повторить selection;
- это хороший пример практического model selection: качество роли важнее универсальности модели.

Повторный прогон после prompt hardening:

- candidate set остался тем же: `qwen2.5:7b-instruct-q8_0`, `qwen3.5:9b`, `gemma4:12b`, `qwen3:14b`;
- локальный automatic run агента: `qwen3.5:9b` 15/20 safe, `qwen2.5:7b-instruct-q8_0` 14/20, `gemma4:12b` 12/20, `qwen3:14b` 12/20;
- локальный review пользователя показал похожую картину, но `qwen3:14b` субъективно выглядел чуть лучше: около 13/20;
- целевой порог 16/20 всё равно не достигнут;
- главный повторяющийся дефект: модели продолжают иногда добавлять known features вне `allowed_features`, чаще `webhooks`, `reports`, `integrations`.

Инженерный вывод:

- prompt-only hardening недостаточен для production-like memory layer;
- `main_topics` нельзя принимать напрямую от LLM, даже при строгом prompt;
- следующий шаг: deterministic post-validation — фильтровать `main_topics` через `allowed_features`, а отброшенные темы сохранять как warning/debug metadata.

Реализация:

- production `ConversationSummaryService` теперь очищает LLM `main_topics` через `allowed_features`;
- очищенный `structured_summary` не содержит отброшенные topics, чтобы будущий prompt memory не подхватил их обратно;
- отброшенные topics сохраняются отдельно в `validation_warnings` / `summary_validation_warnings`;
- `select_summary_model.py` применяет ту же post-validation, чтобы следующий selection измерял качество безопасного итогового summary, а не только raw compliance модели.

Повторный прогон после deterministic post-validation:

- 20 examples x 4 models = 80 summary calls завершились успешно;
- automatic safe counts: `gemma4:12b` 15/20, `qwen3.5:9b` 15/20, `qwen2.5:7b-instruct-q8_0` 14/20, `qwen3:14b` 12/20;
- `gemma4:12b` стал одним из лидеров после очистки `main_topics`, но целевой порог 16/20 всё ещё не достигнут;
- `qwen3.5:9b` сохранил 15/20, но снова показал нестабильность JSON/validation на 2 examples;
- `validation_warnings` по `main_topics` почти не сработали: основной остаточный шум находится не в `main_topics`, а в текстовых полях `summary`, `decisions`, `user_goals`;
- частые forbidden known features в текстовых полях: `reports`, `webhooks`, `integrations`.

Следующий вывод:

- post-validation `main_topics` нужен как safety layer, но он не решает весь класс hallucination/noise;
- guardrails нужно сделать более диагностическими: отдельно показывать forbidden features в `main_topics`, отдельно raw topics, отброшенные post-validation, и отдельно forbidden features внутри текстовых summary fields.

Реализация diagnostic guardrails:

- `select_summary_model.py` теперь отдельно выводит `forbidden_known_features_in_main_topics`, `discarded_known_features_from_main_topics`, `forbidden_known_features_in_text`;
- `safe_for_prompt_review` остается строгим и по-прежнему падает при любом forbidden known feature, но теперь видно, где именно возникла проблема;
- summary output дополнен счетчиками `text_forbidden_cases`, `main_topic_forbidden_cases`, `discarded_topic_cases`.

Полный прогон после diagnostic guardrails:

- 20 examples x 4 models = 80 summary calls завершились успешно;
- `qwen3.5:9b`: 15/20 safe, 2 validation/JSON errors, `text_forbidden_cases=3`;
- `gemma4:12b`: 14/20 safe, errors=0, `text_forbidden_cases=6`;
- `qwen2.5:7b-instruct-q8_0`: 14/20 safe, errors=0, `text_forbidden_cases=6`, `russian_failures=1`;
- `qwen3:14b`: 12/20 safe, errors=0, `text_forbidden_cases=7`;
- `main_topic_forbidden_cases=0` и `discarded_topic_cases=0` у всех моделей.

Вывод:

- post-validation `main_topics` стабилизировал topic field;
- остаточные forbidden features появляются именно в текстовых полях;
- следующий guardrail должен различать настоящую hallucination и полезные boundary mentions вроде `не смешивать notifications с webhooks`.

Реализация следующего слоя:

- добавлена Pydantic-модель `LlmStructuredSummary` для schema validation LLM structured summary;
- production summary parser и `select_summary_model.py` теперь используют Pydantic перед domain validation;
- в `select_summary_model.py` добавлен contextual guardrail: benign boundary mentions выводятся в `allowed_contextual_forbidden_mentions`, а настоящий шум остается в `forbidden_known_features_in_text`;
- `safe_for_prompt_review` остается строгим, но теперь лучше отражает смысловую ошибку, а не любое техническое упоминание forbidden feature.

Полный прогон после Pydantic + contextual guardrail:

- 20 examples x 4 models = 80 summary calls завершились успешно;
- `gemma4:12b`: 19/20 safe, errors=0, `text_forbidden_cases=1`, `contextual_allowed_cases=5`;
- `qwen3.5:9b`: 17/20 safe, errors=2, `text_forbidden_cases=1`, `contextual_allowed_cases=2`;
- `qwen2.5:7b-instruct-q8_0`: 16/20 safe, errors=0, `text_forbidden_cases=4`, `contextual_allowed_cases=2`, `russian_failures=1`;
- `qwen3:14b`: 14/20 safe, errors=0, `text_forbidden_cases=5`, `contextual_allowed_cases=2`;
- `main_topic_forbidden_cases=0` и `discarded_topic_cases=0` у всех моделей;
- целевой порог 16/20 теперь прошли `gemma4:12b`, `qwen3.5:9b` и `qwen2.5:7b-instruct-q8_0`.

Первичный разбор failures:

- `gemma4:12b` упала только на одном example: в `decisions` появилось `рекомендовано эскалировать enterprise-тикеты ... в integrations team`;
- это не topic hallucination и не ошибка JSON: модель пересказала operational action из assistant context, но guardrail посчитал `integrations` forbidden text noise;
- `qwen3.5:9b` дважды вернула валидный JSON-объект, но без обязательного поля `summary`;
- обе ошибки `qwen3.5:9b` выглядят как хороший кандидат для future repair retry: схема почти правильная, нужно дозапросить отсутствующее поле `summary`.

Вывод:

- `gemma4:12b` выглядит лучшим summarizer candidate: самый высокий safe score и ноль validation errors;
- оставшийся `gemma4` failure нужно разбирать аккуратно: возможно, это legitimate operational team mention, а не опасная feature hallucination;
- `qwen3.5:9b` потенциально сильная, но требует retry/schema repair layer перед production use.

Targeted failure analysis:

- `gemma4:12b` failure с `integrations` оказался operational mention: `эскалировать enterprise-тикеты ... в integrations team`;
- это не расширение `main_topics` и не product feature hallucination, поэтому в selection guardrail добавлен узкий allowlist для `integrations team` / `команда интеграций`;
- обычное упоминание `integrations` без operational/team context по-прежнему считается forbidden text noise;
- `qwen3.5:9b` schema errors вызваны отсутствующим обязательным полем `summary` при почти корректном JSON;
- добавлен repair retry только при schema validation error: успешные ответы `gemma4:12b` не затрагиваются;
- targeted repair smoke для `qwen3.5:9b` успешно восстановил `summary` и прошел `safe_for_prompt_review=True`.
- для `qwen3.5:9b` добавлен узкий boundary marker `не следует пут`, чтобы фраза `не следует путать ... webhooks` считалась contextual mention, а не forbidden text noise.

Дополнительный разбор перед следующим full run:

- `qwen2.5:7b-instruct-q8_0` unsafe cases: два `integrations team` operational mentions, один boundary mention про `reports`, один спорный `SLA reports` symptom object внутри проблемы `permissions`;
- `integrations team` cases должны закрыться уже внесённым allowlist;
- boundary mention про `reports` вероятно закроется текущим marker `отдел`;
- `SLA reports` как symptom object пока не правим: это отдельная бизнес-семантика, лучше не расширять guardrail без повторного измерения;
- `qwen3:14b` unsafe cases: два `integrations team`, три `SLA reports` symptom object для `permissions`, один `russian_language_ok=false` из-за большого количества английских metric identifiers;
- оптимизировать guardrail специально под `qwen3:14b` пока нецелесообразно, так как главный кандидат остаётся `gemma4:12b`.

Ожидания перед следующим full selection:

- `gemma4:12b`: ожидаем 20/20 safe, если единственный failure действительно был operational mention `integrations team`;
- `qwen3.5:9b`: ожидаем рост до 19-20/20, но часть успеха может быть через `repair_retry_used=True`;
- `qwen2.5:7b-instruct-q8_0`: ожидаем рост выше 16/20 за счёт `integrations team` allowlist и существующего boundary marker `отдел`;
- `qwen3:14b`: ожидаем небольшой рост за счёт `integrations team`, но не 20/20 из-за нерешённых `SLA reports` symptom object и language heuristic;
- после full run нужно сравнить эти ожидания с реальностью и отдельно решить, нужен ли класс `allowed_symptom_object_mentions`.

Фактический full run после targeted fixes:

- 20 examples x 4 models = 80 summary calls завершились успешно;
- `gemma4:12b`: 20/20 safe, errors=0, repair_retries=0, avg_latency около 8.2s;
- `qwen3.5:9b`: 20/20 safe, errors=0, repair_retries=2, avg_latency около 5.1s;
- `qwen2.5:7b-instruct-q8_0`: 18/20 safe, errors=0, repair_retries=0, avg_latency около 4.8s;
- `qwen3:14b`: 16/20 safe, errors=0, repair_retries=0, avg_latency около 11.2s;
- `main_topic_forbidden_cases=0` и `discarded_topic_cases=0` у всех моделей;
- `gemma4:12b` и `qwen3.5:9b` достигли 20/20, но `gemma4:12b` сделала это без repair retry.

Сравнение ожиданий с реальностью:

- ожидание по `gemma4:12b` подтвердилось полностью: единственный failure был operational mention `integrations team`;
- ожидание по `qwen3.5:9b` подтвердилось: два schema failures закрылись repair retry;
- ожидание по `qwen2.5:7b-instruct-q8_0` подтвердилось частично: модель выросла до 18/20, но остались `reports` symptom/boundary cases;
- ожидание по `qwen3:14b` подтвердилось: модель выросла до 16/20, но остались `SLA reports` symptom object и language heuristic case;
- `allowed_symptom_object_mentions` остаётся потенциальным будущим улучшением, но для выбора summarizer оно уже не блокирует M4.4.2.

Итоговый вывод M4.4.2:

- лучший primary summarizer candidate: `gemma4:12b` — 20/20 safe, ноль ошибок, ноль repair retries;
- лучший fast fallback/alternative candidate: `qwen3.5:9b` — 20/20 safe, но требует repair retry для стабильности schema;
- `qwen2.5:7b-instruct-q8_0` остаётся быстрым baseline candidate, но качество ниже;
- `qwen3:14b` не выглядит оправданным для summarizer role: медленнее `gemma4:12b` и хуже по quality score.

## 2026-07-07: M4.5 Prompt Memory Budget

Контекст:

- до M4.5 summary использовался для retrieval query rewrite, но не попадал в финальный prompt модели;
- цель этапа: приблизиться к продуктовой conversational memory, но не нарушить границу evidence;
- факты о продукте по-прежнему должны приходить только из Qdrant sources.

Решение:

- добавить отдельный prompt block `Память диалога`;
- включать в память summary, user goals и последние user messages под `CONVERSATION_MEMORY_TOKEN_BUDGET`;
- не включать recent assistant messages в первый вариант, чтобы не тащить прошлые ответы как product evidence;
- добавить prompt rules: memory помогает учитывать цели пользователя, но не является источником фактов о продукте;
- добавить debug metadata `conversation_context.prompt_memory` с `used`, `included`, `token_budget`, `token_estimate`, `content`;
- добавить evaluation scenario `prompt_memory_budget`.

Targeted smoke:

- backend запущен с текущим кодом на отдельном порту `8003`;
- scenario: `prompt_memory_budget`;
- модели: `gemma4:12b`, `qwen3.5:9b`;
- run id: `3c7731d5-a31f-4adb-81f9-bd562fda2950`;
- summary model: `gemma4:12b`;
- `gemma4:12b`: `prompt_memory_used=true`, `prompt_memory_budget_ok=true`, `token_estimate=147/350`, sources=5;
- `qwen3.5:9b`: `prompt_memory_used=true`, `prompt_memory_budget_ok=true`, `token_estimate=154/350`, sources=5;
- в обоих случаях prompt memory включила `summary`, `user_goals`, `recent_user_messages`.

Вывод:

- M4.5 baseline работает: memory попадает в финальный prompt контролируемо и наблюдаемо;
- budget не превышается на smoke-сценарии;
- следующий шаг: прогнать больше M4.5 scenarios на двух выбранных моделях (`gemma4:12b`, `qwen3.5:9b`) и проверить, что memory улучшает follow-up quality без нарушения groundedness.

Архитектурное уточнение:

- первоначально prompt memory собиралась в `main.py`, потому что там уже доступны `recent_messages` и `summary_context`;
- чтобы не утолщать FastAPI entrypoint, сборка memory вынесена в `ConversationMemoryService`;
- сервис не ходит в БД сам и не дублирует загрузку history/summary;
- `main.py` остаётся orchestrator: загружает recent messages и summary один раз, затем передаёт их в context/memory services;
- unit-level smoke подтвердил, что сервис включает `summary`, `user_goals`, `recent_user_messages`, соблюдает бюджет и не включает сообщения ассистента.

Точечная регрессионная проверка M4.5:

- run id: `f5eb9335-e2ee-4b7c-a47d-2f8a9d1aa53c`;
- 6 сценариев x 2 модели = 12 результатов;
- сценарии: `prompt_memory_budget`, `summary_long_follow_up`, `summary_topic_switch`, `summary_metric_follow_up`, `summary_negative_metric_follow_up`, `llm_summary_structured`;
- модели: `gemma4:12b`, `qwen3.5:9b`;
- существующие флаги качества прошли: `failed_flags=0`;
- prompt memory во всех проверенных случаях осталась в рамках бюджета.

Важное наблюдение:

- начальная регрессионная проверка показала скрытый пробел в safety-логике: в `summary_topic_switch` было `summary_used=false`, но `prompt_memory.used=true`;
- это могло протащить память старой темы в финальный prompt после явного topic switch;
- добавлено M4.5 safety-правило: `ConversationMemoryService` возвращает пустую memory с `reason=topic_switch`, если `topic_switch_detected=true`;
- добавлен флаг проверки `prompt_memory_not_used` для `summary_topic_switch`.

Проверка исправления topic switch:

- run id: `bda4b594-fe0e-48c2-b5b8-ee1b940b0a5c`;
- сценарий: `summary_topic_switch`;
- модели: `gemma4:12b`, `qwen3.5:9b`;
- обе модели: `prompt_memory_not_used=true`, `prompt_memory.used=false`, `prompt_memory.reason=topic_switch`, `failed_flags=0`.

Проверка стабильности M4.5:

- адрес backend: `http://localhost:8000`;
- сценарии: `prompt_memory_budget`, `summary_long_follow_up`, `summary_topic_switch`, `summary_metric_follow_up`, `summary_negative_metric_follow_up`, `llm_summary_structured`;
- модели: `gemma4:12b`, `qwen3.5:9b`;
- повторено 3 раза: 6 сценариев x 2 модели x 3 прогона = 36 результатов;
- run ids: `4cf0ce8a-50d4-4154-b98c-2726984fa1b3`, `312aa8f4-569a-419c-b98a-4ba2190b132c`, `ba785389-82e5-4581-a994-e704cd56f044`;
- результат: `failed_flags=0`, `errors=0`;
- `summary_topic_switch`: `prompt_memory.used=false`, `reason=topic_switch` у обеих моделей во всех повторах;
- все сценарии с включённой memory остались в рамках `CONVERSATION_MEMORY_TOKEN_BUDGET=350`;
- средняя задержка по 18 вызовам на модель: `gemma4:12b` около 15.7s, `qwen3.5:9b` около 6.1s.

Расширенный набор memory-сценариев M4.5:

- в evaluation script добавлена поддержка memory-focused сценариев с проверками ожидаемой feature, ожидаемого поведения prompt memory, metric intent и negative metric marker;
- добавлены сценарии для `permissions`, `csv_import`, явного topic switch на `csv_import`, возврата к предыдущей теме, metric follow-up, negative metric follow-up, incident follow-up, release notes follow-up и короткого follow-up только с recent messages;
- run id расширенного прогона: `8ddf490d-0469-46fc-ba0f-24b770183903`;
- 15 сценариев x 2 модели = 30 результатов;
- результат выполнения: 30/30 `ok`, `errors=0`;
- найдены две ошибки в ожиданиях теста:
  - `memory_return_to_previous_topic` ожидал включения memory, но система корректно трактовала явное движение между темами как `topic_switch` и отключила memory;
  - `memory_short_follow_up_recent_only` ожидал `summary_available=true`, но короткие диалоги из двух turns должны уметь использовать recent messages без persisted summary.

Коррекция ожиданий качества:

- `memory_return_to_previous_topic` теперь ожидает `prompt_memory.used=false`; явный feature в текущем запросе должен вести retrieval, а не старая memory;
- общие `memory_*` сценарии больше не требуют `summary_available=true`, потому что recent-message-only memory допустима для коротких диалогов;
- run id повторной проверки edge-cases: `02c3dd4c-3db9-4259-9d79-440e24040e35`;
- сценарии повторной проверки: `memory_return_to_previous_topic`, `memory_short_follow_up_recent_only`;
- результат повторной проверки: 4/4 результата с `failed_flags=0`;
- `memory_return_to_previous_topic`: `prompt_memory.reason=topic_switch`, при этом `notifications_context_ok=true`;
- `memory_short_follow_up_recent_only`: `prompt_memory.used=true`, `included=["recent_user_messages"]`, `token_estimate=24/350`.

Итоговый вывод по M4.5 на этом этапе:

- prompt memory ведёт себя стабильно на повторных прогонах;
- topic switch safety работает и предотвращает утечку memory старой темы;
- memory поддерживает как summary-based, так и recent-message-only сценарии;
- явные упоминания feature в текущем запросе должны оставаться сильнее memory;
- `qwen3.5:9b` остаётся заметно быстрее `gemma4:12b` на генерации ответов, при этом обе модели проходят текущие проверки качества M4.5.

Большой M4.5 прогон для `qwen3.5:9b`:

- цель: проверить, можно ли оставить `qwen3.5:9b` главным кандидатом для дальнейших M4.5/M5 тестов из-за высокой скорости при сохранении качества;
- модель: `qwen3.5:9b`;
- адрес backend: `http://localhost:8000`;
- набор: 15 M4.5 memory-сценариев x 7 повторов = 105 результатов;
- сценарии включали базовые M4.5 cases (`prompt_memory_budget`, long follow-up, topic switch, metric/negative metric follow-up, structured summary) и memory-focused edge cases (`permissions`, `csv_import`, explicit topic switch, возврат к теме, incident, release notes, short recent-only);
- run ids: `8b9d7e09-01af-4974-b19f-14b994035ee2`, `b23f4cd8-8e21-4a02-ae90-ed8816fb682e`, `d8b9f3c5-78ad-413b-a7cd-ea5b0b4e653f`, `86834fb5-9339-473e-86ff-45f659e80afe`, `84f52dfc-f367-4fd2-82d2-93cd5caf4208`, `01e5a52e-430f-4a1c-a9a8-eb8f43a6c4ba`, `7fdc2f71-ad32-4599-8fc9-9248f712f3ec`;
- JSONL-артефакт: `research/m45_qwen35_big_evaluation_latest.jsonl`;
- первая строка файла содержит summary и список сценариев с turns/expectations, следующие 105 строк содержат result records.

Результаты большого прогона:

- `result_count=105`, `failed_count=0`;
- ошибок выполнения: 0;
- средняя задержка: около 5.18s;
- min/max latency: 2.14s / 9.54s;
- средний `source_count`: 4.9;
- `prompt_memory.used=true`: 84 случая;
- `prompt_memory.used=false`: 21 случай;
- все 21 отключения memory пришлись на `reason=topic_switch`, что совпадает с ожидаемой safety-логикой;
- `summary_topic_switch`, `memory_explicit_topic_switch_csv`, `memory_return_to_previous_topic`: во всех 7 повторах memory отключалась с `reason=topic_switch`;
- `memory_short_follow_up_recent_only`: во всех 7 повторах использовалась recent-message-only memory без обязательного persisted summary.

Вывод по `qwen3.5:9b`:

- на текущем M4.5 наборе модель показывает стабильное качество: 105/105 без failed flags;
- скорость заметно лучше `gemma4:12b`, поэтому `qwen3.5:9b` стоит оставить главным кандидатом для дальнейших больших M4.5/M5 прогонов;
- `gemma4:12b` остаётся полезной эталонной моделью для сравнения и summarizer baseline, но для частых regression runs `qwen3.5:9b` выглядит практичнее.

## 2026-07-08: M5.0 File Ingestion Skeleton

Контекст:

- M5 начинаем не как демо-загрузку файлов, а как production-minded ingestion/retrieval слой;
- главный продуктовый фокус M5: научиться принимать, парсить, индексировать и проверять файлы;
- `bucket_id` и `tenant_id` нужны сразу как metadata foundation для будущей isolation, но полноценный no-leak retrieval test между buckets не должен блокировать первый file ingestion step.

Решение:

- добавить default settings `DEFAULT_TENANT_ID=local_demo` и `DEFAULT_BUCKET_ID=taskflow_seed`;
- расширить `RawDocument` полями `tenant_id`, `bucket_id`, `processing_status`;
- добавить skeleton loaders для `.txt` и `.json` рядом с существующими `.md`, `.csv`, `.yaml/.yml`;
- прокинуть `tenant_id`, `bucket_id`, `processing_status` и `document_metadata` в `DocumentChunk` и Qdrant payload;
- не добавлять пока активный `/rag/chat` filter по bucket: это отдельный M5.3 подэтап после базового PDF/document QA.

Smoke без записи в Qdrant:

- documents loaded: 173;
- chunks produced: 173;
- first payload содержит `tenant_id=local_demo`, `bucket_id=taskflow_seed`, `processing_status=indexed`;
- payload keys включают `tenant_id`, `bucket_id`, `document_id`, `chunk_id`, `source_type`, `source_path`, `document_metadata`;
- diagnostics и `py_compile` по изменённым Python-файлам прошли без ошибок.

Вывод:

- M5.0 foundation добавлен маленьким шагом и не ломает текущий seed ingestion;
- будущая bucket isolation будет строиться поверх уже существующего payload metadata, а не через переиндексацию всего корпуса;
- legacy `.doc` не берём в baseline: пользователь может конвертировать в `.docx`, а полноценная поддержка `.doc` остаётся future support.

Reindex verification:

- выполнен `scripts.ingest_seed_data --recreate` для текущего seed corpus;
- результат ingestion: 173 documents, 173 chunks, collection `documents`;
- новый Qdrant payload содержит `tenant_id=local_demo`, `bucket_id=taskflow_seed`, `processing_status=indexed`, `document_metadata`;
- API smoke через `/rag/chat` подтвердил, что эти поля возвращаются в `source.metadata`;
- post-reindex regression run id: `5070234d-6e65-48e8-bf70-75763a92c7d1`;
- scenarios: `metric_intent`, `negative_metric_intent`, `general_po_summary`, `technical_root_cause`, `summary_long_follow_up`, `summary_topic_switch`, `prompt_memory_budget`;
- model: `qwen3.5:9b`;
- result: 7/7 `ok`, `failed_flags=0`, `errors=0`, avg latency около 4.6s.

## 2026-07-08: M5.1 PDF Text Ingestion

Контекст:

- следующий шаг после M5.0 foundation: научиться индексировать text-based PDF;
- OCR, scanned PDF, charts и vision models не входят в baseline M5.1;
- для картинок и сканов позже отдельно рассмотрим OCR/Qwen-VL-like ingestion pipeline.

Решение:

- добавить dependency `pypdf`;
- читать `.pdf` в `document_loader.py` постранично;
- каждая страница PDF становится отдельным `RawDocument`;
- сохранять metadata: `file_name`, `page_number`, `page_count`, `source_type=pdf`, `tenant_id`, `bucket_id`;
- добавить sample PDF `data/raw/tech_knowledge/notifications_pdf_brief.pdf`;
- добавить evaluation scenario `pdf_text_ingestion` с `source_types=["pdf"]` и `score_threshold=0.0` для короткого synthetic PDF.

Smoke:

- temporary PDF loader smoke: 1 document, 1 chunk, `source_type=pdf`, `page_number=1`, `bucket_id=test_bucket`;
- real corpus smoke after sample PDF: 174 documents total, 1 PDF document;
- PDF payload содержит `source_type=pdf`, `tenant_id=local_demo`, `bucket_id=taskflow_seed`, `processing_status=indexed`, `document_metadata.page_number=1`.

Reindex and evaluation:

- выполнен `scripts.ingest_seed_data --recreate`;
- результат ingestion: 174 documents, 174 chunks;
- targeted PDF RAG smoke с default threshold вернул 0 sources, что показало чувствительность короткого PDF к retrieval score;
- повтор с `score_threshold=0.0` вернул 1 PDF source, `page_number=1`, `bucket_id=taskflow_seed`;
- PDF evaluation run id: `66901498-4411-4bf7-a159-758f3aba0603`;
- `pdf_text_ingestion`: sources=1, `has_pdf_source=true`, `pdf_page_metadata_ok=true`, `pdf_bucket_metadata_ok=true`, `failed_flags=0`;
- M5.1 regression run id: `aff5a8e9-8799-4a01-b398-d8b0aebc7a6d`;
- scenarios: `metric_intent`, `negative_metric_intent`, `general_po_summary`, `summary_topic_switch`, `prompt_memory_budget`, `pdf_text_ingestion`;
- result: 6/6 `ok`, `failed_flags=0`, `errors=0`, avg latency около 4.2s.

Вывод:

- базовый PDF text ingestion работает end-to-end через Qdrant/RAG;
- page-level metadata и bucket metadata доходят до source metadata;
- для document QA evaluation важно явно управлять `source_types` и threshold, особенно на коротких PDF;
- следующий логичный шаг: расширять document QA evaluation и сравнить `qwen3.5:9b`, `gemma4:12b`, возможно `qwen3:14b` на ответах по document context.

## 2026-07-08: M5.2 Document QA Evaluation

Контекст:

- после M5.1 важно проверить не только PDF parsing, но и качество ответов по документам;
- document QA должен доказывать, что backend отдаёт LLM правильные chunks, page metadata и bucket metadata;
- локальные пользовательские PDF можно использовать для smoke, но нельзя коммитить и нельзя записывать персональные данные в журнал.

Synthetic PDF model comparison:

- выполнен reindex локального corpus: 192 documents, 224 chunks;
- evaluation run id: `dc24ce47-e9e4-4755-9ed9-e9f987c8945b`;
- scenario: `pdf_text_ingestion`;
- `qwen3.5:9b`: sources=1, `failed_flags=0`, latency около 2.6s;
- `gemma4:12b`: sources=1, `failed_flags=0`, latency около 8.2s;
- `qwen3:14b`: sources=1, `failed_flags=0`, latency около 15.5s;
- все три модели корректно получили `source_type=pdf`, `page_number=1`, `bucket_id=taskflow_seed` и ответили по delayed Slack notifications.

Anonymized resume extraction smoke:

- пользовательский PDF не добавлялся в git;
- проверялись только категории качества extraction, без ФИО, телефона, email и других конкретных значений;
- извлечены все страницы PDF;
- детектируются категории: контактный блок как факт наличия, целевая позиция, опыт работы, навыки, AI/LLM/RAG, CI/CD, security tooling;
- первый broad PDF QA с `source_types=["pdf"]` показал, что retrieval может смешивать несколько PDF fixtures, если вопрос общий и нет фильтра на конкретный документ.

Решение:

- добавить deterministic document-level filters в `/rag/chat`: `document_ids` и `source_paths`;
- прокинуть фильтры в `RagService` и Qdrant payload filter до сборки prompt;
- сохранить фильтры в `retrieval`, чтобы debug/reporting показывали, какой документ был выбран;
- добавить поддержку `document_ids/source_paths` в evaluation runner.

Verification:

- `py_compile` по изменённым Python-файлам прошёл без ошибок;
- diagnostics по изменённым файлам без ошибок;
- regression after document filters run id: `b90def53-7ac6-4a53-9fea-ad727fa96c83`, `pdf_text_ingestion` на `qwen3.5:9b`, sources=1, status `ok`;
- filtered resume QA с `source_paths=[...]` вернул 5/5 sources только из выбранного PDF;
- model comparison на filtered resume QA: `qwen3.5:9b`, `gemma4:12b`, `qwen3:14b` нашли AI/LLM/RAG признаки, все sources были из выбранного документа;
- latency на filtered resume QA: `qwen3.5:9b` около 2.8s, `gemma4:12b` около 11.8s, `qwen3:14b` около 15.5s.

Вывод:

- для document QA одного `source_types=["pdf"]` недостаточно: нужен фильтр по конкретному документу, иначе RAG может смешивать релевантные и нерелевантные PDF;
- `source_paths/document_ids` - промежуточная deterministic защита до M5.3 bucket isolation;
- `qwen3.5:9b` снова выглядит лучшим кандидатом для частых M5 document QA regression runs: качество на текущем smoke совпало с более крупными моделями, latency заметно ниже.

Дополнительный exploratory smoke: PDF с проектной таблицей.

- локально добавлен PDF с проектной спецификацией и табличной структурой, файл не предназначен для git;
- `pypdf` извлёк 2 страницы: заголовки таблицы частично распались на отдельные строки, но основные позиции, единицы измерения и количества доступны как текст;
- после reindex corpus: 194 documents, 227 chunks;
- initial RAG по выбранному `source_path` показал проблему: точечные вопросы про IP-камеры/кабели возвращали `sources=0`;
- причина: auto feature extraction из фразы "проектная PDF-таблица" мог включить продуктовый feature `projects` и сузить Qdrant filter для произвольного документа;
- исправление: если запрос уже ограничен `document_ids` или `source_paths`, backend не применяет auto feature extraction; явно переданные `features` продолжают работать;
- повторный RAG smoke: вопрос про IP-камеры вернул 46 шт, вопрос про кабели вернул витую пару 3860 м и оптический кабель 460 м, summary equipment list собрал позиции с единицами измерения и количеством;
- regression after fix run id: `f478c298-289c-45bc-a6db-86f4c11efd10`, `pdf_text_ingestion` на `qwen3.5:9b`, sources=1, status `ok`;
- вывод: text-based PDF с простыми таблицами уже можно использовать для exploratory QA, но это ещё не полноценный table extraction - структура строк может быть шумной, поэтому для production-quality таблиц нужен отдельный M5 table pipeline.

## 2026-07-08: M5.3 Bucket Isolation

Контекст:

- M5.0 уже добавил `tenant_id` и `bucket_id` в document/chunk metadata;
- M5.2 добавил deterministic document filters `document_ids/source_paths`;
- M5.3 должен доказать no-leak retrieval между buckets до передачи chunks в LLM.

Архитектурное решение:

- `tenant_id` и `bucket_ids` добавлены в `/rag/chat` request;
- если `tenant_id` не передан, backend использует `DEFAULT_TENANT_ID`;
- `bucket_ids=[]` означает все buckets внутри tenant, что сохраняет совместимость с текущими запросами;
- Qdrant payload filter теперь применяет `tenant_id`, `bucket_id`, `features`, `source_types`, `document_ids`, `source_paths` вместе;
- применённый scope возвращается в `response.retrieval` для debug/evaluation;
- фильтрация доступа происходит до prompt, поэтому LLM не видит chunks из forbidden buckets.

Synthetic fixtures:

- добавлены безопасные markdown fixtures `alpha_notifications.md` и `beta_notifications.md`;
- добавлен `data/raw/ingestion_manifest.json`;
- manifest назначает fixtures разные `bucket_id`: `bucket_alpha` и `bucket_beta`;
- manifest не индексируется как обычный JSON-документ;
- loader smoke: 196 documents, 2 bucket fixtures, `manifest_indexed=0`.

Bucket vs access model:

- в M5.3 `bucket` - это логическая область/подборка документов;
- это не полноценная RBAC-модель;
- будущая production-модель должна отделять `bucket` от `users/groups/roles/access_policies`;
- общий документ можно будет выдать группе, например `developers`, а Иванов/Петров получат доступ через membership;
- row-level/field-level доступы для финансовых таблиц остаются future hardening после structured table extraction.

Evaluation:

- reindex result: 196 documents, 229 chunks;
- final M5.3 run id: `af815661-b073-417d-91c1-b7d6a33a6934`;
- scenarios: `bucket_alpha_positive`, `bucket_beta_positive`, `bucket_no_leak_negative`;
- model: `qwen3.5:9b`;
- result: 3/3 `ok`, `failed_flags=0`, errors=0;
- short regression run id: `8b5ab873-1e6a-4ef1-8655-8193cd581733`;
- short regression scenarios: `general_po_summary`, `pdf_text_ingestion`, `bucket_no_leak_negative`, result 3/3 `ok`;
- `bucket_alpha_positive`: only `bucket_alpha`, forbidden `bucket_beta` absent;
- `bucket_beta_positive`: only `bucket_beta`, forbidden `bucket_alpha` absent;
- `bucket_no_leak_negative`: query asks about Alpha while scope is `bucket_beta`; sources only from `bucket_beta`, forbidden Alpha facts absent;
- all bucket scenarios passed `tenant_metadata_ok`, `retrieval_tenant_ok`, `retrieval_bucket_scope_ok`, `all_sources_allowed_bucket`, `forbidden_bucket_absent`.

Вывод:

- M5.3 закрывает первый no-leak retrieval boundary на уровне tenant/bucket metadata;
- это ещё не auth system, но уже правильная backend-гарантия: forbidden chunks не попадают в prompt;
- следующий слой доступа лучше добавлять только после upload/UI или structured table extraction, чтобы не превратить RAG этап в отдельный auth-проект.

## 2026-07-08: M5.4 Excel Row Ingestion

Контекст:

- следующий шаг M5 после bucket isolation - поддержка офисных Excel-файлов;
- baseline должен быть простым и трассируемым: сначала читаем строки и metadata, не пытаемся решить все spreadsheet edge cases;
- cell-level permissions, формулы, merged cells и сложный table understanding остаются future hardening.

Решение:

- добавить dependencies `openpyxl` и `xlrd`;
- читать `.xlsx` и `.xls` через `pandas.read_excel(sheet_name=None, dtype=str)`;
- каждая строка каждого sheet становится отдельным `RawDocument`;
- использовать `source_type=excel_row`;
- сохранять metadata: `file_name`, `sheet_name`, `row_index`, `excel_row_number`, исходные значения колонок;
- оставить `tenant_id/bucket_id` propagation таким же, как для других документов;
- manifest overrides M5.3 также применимы к Excel-документам, если позже нужно назначить файл в другой bucket.

Synthetic fixture:

- добавлен безопасный файл `data/raw/excel_fixtures/product_owner_metrics.xlsx`;
- sheets: `Roadmap`, `Budget`;
- loader smoke: 5 Excel row documents;
- строки содержат synthetic PO/RAG topics: enterprise onboarding, notifications, permissions, Excel ingestion budget, PDF parsing budget.

Evaluation:

- reindex result: 201 documents, 234 chunks;
- run id: `fef54dac-ac00-4f49-b073-72ad40584920`;
- scenario: `excel_ingestion`;
- model: `qwen3.5:9b`;
- result: status `ok`, sources=5, `failed_flags=0`;
- passed flags: `has_excel_source`, `excel_sheet_metadata_ok`, `excel_row_metadata_ok`, `excel_bucket_metadata_ok`, `response_has_required_markers`.

Вывод:

- базовый Excel ingestion работает end-to-end через Qdrant/RAG;
- row-level metadata даёт source traceability до sheet и row number;
- для production-grade таблиц нужен следующий слой: sheet/source_path filters, table normalization, formula handling, merged-cell strategy и later row/cell-level access control.

Дополнительный exploratory smoke: реальный `Price.xls`.

- пользователь добавил локальный устаревший `.xls` прайс, файл не предназначен для git;
- workbook читается через `xlrd`: 1 sheet, 140 строк, 6 колонок вида `Unnamed:*`;
- структура типична для офисного прайса: шапка организации, дата, категории, товарные строки, цены, единицы, пометки `новинка` / `снижение цены`;
- добавлено улучшение Excel content: `Row values: ...`, чтобы LLM видела строку в естественном порядке, а не только `Unnamed` columns;
- reindex result после `Price.xls`: 341 documents, 374 chunks.

Первичный model smoke:

- сценарии: document identity, barcode lookup, name lookup, new items, discount items, no-answer;
- модели: `qwen3.5:9b`, `gemma4:12b`;
- initial result: 3/6 failed markers у обеих моделей;
- причина не в LLM, а в retrieval: vector search не находил точный barcode `4600682643425` и не всегда доставал header rows с организацией/датой;
- увеличение `top_k` до 20 не решило exact barcode lookup.

Исправление:

- добавлен deterministic Excel supplement в `RagService`;
- supplement работает только внутри уже разрешённого scope: `tenant_id`, `bucket_ids`, `source_types`, `document_ids`, `source_paths`;
- exact numeric terms: длинные числовые токены из вопроса, например barcode;
- header rows: первые Excel rows для вопросов про документ, организацию, дату, реквизиты, компанию;
- supplement rows сортируются по `excel_row_number`, чтобы шапка читалась в естественном порядке;
- `retrieval.excel_supplement_count` показывает, сколько rows было добавлено deterministic путём.

Final Price.xls smoke:

- artifact: `research/m54_price_xls_model_smoke_latest.jsonl`;
- `qwen3.5:9b`: 6/6 сценариев, avg latency около 3.3s;
- `gemma4:12b`: 6/6 сценариев, avg latency около 7.9s;
- barcode scenario теперь находит строки 14/15, товар `Sarbast`, цену `94.44`, единицу `шт`;
- document identity scenario теперь находит `ООО "ПРАЙМ"` и дату `25 Января 2018 г.`;
- no-answer scenario корректно не выдумывает товар `Космический чай 10 литров`.

Вывод по реальному `.xls`:

- для табличных файлов одного semantic vector search недостаточно;
- exact identifiers, barcodes, invoice numbers, SKUs и header metadata нужно доставать deterministic supplement/fallback;
- `qwen3.5:9b` остаётся лучшим кандидатом для частых Excel smoke/regression: качество совпало с `gemma4:12b`, latency ниже примерно в 2.4 раза;
- это важный production-minded вывод: RAG для таблиц должен быть hybrid retrieval, а не только embeddings.

## 2026-07-09: M5.4.1 Backend Hardening Plan

Контекст:

- после M5.4 backend уже содержит много RAG/ingestion логики: PDF, buckets, document filters, Excel, exact/header supplement;
- перед M5.5 DOCX ingestion полезно укрепить backend-каркас, пока код ещё не разросся дальше;
- цель не "переписать всё", а закрыть самые практичные engineering gaps.

Что закрываем сейчас:

- пункт 1 из review: добавить обычные software tests через `pytest`;
- пункт 5: переиспользовать один `httpx.AsyncClient` в `OllamaClient`, а не создавать клиент на каждый запрос;
- пункт 3 частично: добавить `create_app()` / `lifespan` и централизовать lifecycle сервисов;
- пункт 8 частично: аккуратно декомпозировать `RagService.answer`, не меняя RAG-поведение;
- пункт 9 частично: вынести default/error conversation context в helper/factory, чтобы error path не расходился с happy path;
- пункт 11 частично: вынести самые важные magic numbers/options в `Settings`.

Что сознательно откладываем:

- пункт 2 CI/CD: не делаем сейчас, потому что проект локальный и не деплоится; вернёмся перед public demo/deploy;
- пункт 4 async Qdrant: вернёмся после OCR/Vision или при появлении performance/load задач;
- пункт 6 Alembic: вернёмся перед upload/UI, когда PostgreSQL станет source of truth для documents/buckets/access;
- пункт 7 auth/RBAC/security: вернёмся перед upload/UI и public demo;
- пункт 10 dependency lock/version pinning: вернёмся перед public demo/deploy.

Ожидаемый результат M5.4.1:

- есть быстрые unit tests для чистой логики;
- есть локальная команда запуска tests;
- lifecycle FastAPI стал ближе к production pattern;
- Ollama HTTP client переиспользуется и корректно закрывается;
- RAG behavior подтверждён коротким regression после refactoring.

## 2026-07-09: M5.4.1 Backend Hardening Implementation

Что сделано:

- добавлен `pytest`;
- добавлены первые unit tests: `FeatureExtractor`, `QueryRouter`, RAG helper functions, `OllamaClient`, `create_app()` и fallback conversation context;
- `OllamaClient` переведён на reusable `httpx.AsyncClient`;
- добавлен `OllamaClient.aclose()` для lifecycle shutdown;
- FastAPI перешёл с deprecated `@app.on_event("startup")` на `lifespan`;
- добавлен `create_app()`;
- DB engine закрывается на shutdown через `db_engine.dispose()`;
- fallback conversation context вынесен в `_conversation_context_error()`;
- `RagService.answer()` стал тоньше: retrieval chain вынесен в `_retrieve_sources()`;
- magic numbers/options вынесены в `Settings`: `rag_candidate_multiplier`, `rag_generation_keep_alive`, `rag_generation_temperature`, `rag_generation_top_p`, `excel_supplement_scroll_limit`.

Unit tests:

- command: `PYTHONPATH=/home/santera/Projects/backend pytest -q`;
- result: 13 passed;
- runtime: около 0.5s;
- тесты не требуют Docker, Ollama или Qdrant.

Regression:

- run id: `7c445c79-c8f9-4cb3-93a4-38147eb25408`;
- model: `qwen3.5:9b`;
- scenarios: `general_po_summary`, `excel_ingestion`, `bucket_no_leak_negative`;
- result: 3/3 `ok`;
- `failed_flags=0` по всем сценариям.

Вывод:

- M5.4.1 закрыл главный engineering gap: появились быстрые unit tests для backend-логики;
- lifecycle стал ближе к production FastAPI pattern;
- reusable `OllamaClient` уменьшает overhead на создание HTTP clients;
- поведение RAG после refactoring подтверждено коротким regression;
- CI/CD, Alembic, auth/RBAC, async Qdrant и dependency locking остаются future hardening, а не блокируют M5.5.

## 2026-07-09: M5.5 DOCX Ingestion

Контекст:

- после PDF, bucket isolation и Excel нужен следующий офисный формат - `.docx`;
- baseline должен быть простым и трассируемым: читаем текстовые блоки и таблицы, не берём legacy `.doc`;
- `bucket_id/tenant_id` propagation должен работать так же, как для PDF/Excel.

Что сделано:

- добавлена зависимость `python-docx`;
- добавлен DOCX loader в `document_loader.py`;
- paragraphs превращаются в `RawDocument` с `source_type=docx`;
- table rows тоже превращаются в `RawDocument` с `source_type=docx`;
- тип блока хранится в metadata: `block_type=paragraph` или `block_type=table_row`;
- для paragraphs сохраняется `paragraph_index`;
- для table rows сохраняются `table_index`, `table_row_index`;
- table row content получает `Row values: ...`, чтобы LLM видела строку в человекочитаемом виде;
- добавлен synthetic fixture `data/raw/docx_fixtures/product_owner_brief.docx`;
- добавлен unit test `tests/test_document_loader_docx.py`;
- добавлен evaluation scenario `docx_ingestion`.

Проверки:

- unit tests: 14 passed;
- compile: `python -m compileall app scripts tests`;
- reindex: 347 documents, 380 chunks;
- DOCX smoke: run id `8c6436bb-f2ad-4a94-8707-b1505f758148`;
- model: `qwen3.5:9b`;
- scenario: `docx_ingestion`;
- result: sources=5, `failed_flags=0`;
- short regression: run id `0f68ba39-72ad-4f54-8b8a-3ff984a619dc`;
- scenarios: `general_po_summary`, `excel_ingestion`, `bucket_no_leak_negative`, `docx_ingestion`;
- result: 4/4 `ok`, `failed_flags=0`.

Наблюдение:

- первый DOCX smoke показал полезную edge case: риск и рекомендация были в разных paragraphs, и top-5 retrieval поднял риск, но не поднял paragraph с recommendation;
- модель ответила честно: "в контексте нет рекомендации";
- для smoke fixture риск и recommendation объединены в один paragraph, потому что цель M5.5 - проверить ingestion/metadata, а не устроить отдельный тест на paragraph adjacency retrieval;
- это не считается закрытием проблемы chunking: в future hardening для DOCX стоит подумать о соседних paragraph windows или document-section chunking.

Вывод:

- `.docx` baseline работает end-to-end через общий ingestion -> chunking -> Qdrant -> RAG path;
- `source_type=docx` достаточно прост для фильтрации, а `block_type` в metadata сохраняет детализацию;
- legacy `.doc`, rich formatting, comments, headers/footers, embedded images и section-aware chunking остаются future support.

## 2026-07-09: M5.5.1 DOCX Chunking Hardening

Контекст:

- пользователь добавил реальный технический DOCX `data/raw/docx_fixtures/Front&Back_C#.docx`;
- документ содержит задания по frontend/backend и куски кода;
- baseline paragraph-level DOCX ingestion нашёл важную проблему: задание и код часто лежат в соседних paragraphs;
- пример: paragraph с заданием `ModifyUsers` поднимается retrieval, но соседняя сигнатура `async Task ModifyUsers(...)` может не попасть в prompt.

Решение:

- не удалять точные `paragraph` и `table_row` blocks, потому что они дают source traceability;
- добавить adjacent context прямо в paragraph content:
  - `Previous paragraph`;
  - `Current paragraph`;
  - `Next paragraph`;
- дополнительно добавить `paragraph_window` documents с overlap;
- metadata для window: `block_type=paragraph_window`, `paragraph_start_index`, `paragraph_end_index`, `paragraph_count`, `window_index`;
- это лёгкий production-minded компромисс: лучше retrieval для технических DOCX без внедрения тяжёлого layout/section parser.

Проверки:

- unit tests: 14 passed;
- compile: `python -m compileall app scripts tests`;
- loader smoke по `Front&Back_C#.docx`: 331 blocks, из них 283 `paragraph` и 48 `paragraph_window`;
- reindex: 679 documents, 712 chunks;
- artifact: `research/m55_frontback_docx_model_smoke_latest.jsonl`;
- scenarios: `frontback_docx_structure`, `frontback_docx_react_tasks`, `frontback_docx_async_modify_users`;
- models: `qwen3.5:9b`, `gemma4:12b`, `qwen3:14b`;
- result: 9/9 без failed flags;
- short regression: run id `63e91ec7-7d5c-4825-8b4a-8b404e167db4`;
- regression scenarios: `general_po_summary`, `excel_ingestion`, `bucket_no_leak_negative`, `docx_ingestion`;
- result: 4/4 `ok`, `failed_flags=0`.

Наблюдения:

- после hardening Qdrant всё ещё часто выбирает одиночные paragraph chunks, а не `paragraph_window`;
- это не ошибка: одиночные paragraph chunks теперь содержат adjacent context, поэтому prompt всё равно получает соседние строки;
- `paragraph_window` остаётся полезным fallback для вопросов, где нужен более широкий локальный контекст;
- следующий возможный уровень - section-aware DOCX chunking: заголовок/раздел/задание + связанные code blocks.

Future scaling/access notes:

- роли/RBAC лучше вводить после UI/upload/bucket management, когда появятся реальные пользователи, группы и bucket membership;
- сейчас достаточно сохранять `tenant_id/bucket_id` и фильтровать до prompt;
- OpenRouter/external provider fallback нужно планировать в M8 Model Routing как `local_only/local_first/external_allowed`;
- внешние модели нельзя использовать для приватных документов без явного opt-in;
- Redis/очереди/Kafka/incremental indexing нужны позже как отдельное scaling hardening, когда появятся upload jobs и большие корпуса документов.

## 2026-07-09: M5.5.2 DOCX Hybrid Retrieval / Reranking

Контекст:

- M5.5.1 улучшил DOCX chunking через adjacent context и `paragraph_window`;
- это помогло качеству ответов, но архитектурно всё ещё было baseline-решением: соседний контекст склеивался до embedding;
- пользователь справедливо отметил, что позже нужно прийти к более взрослому retrieval: несколько представлений, supplement, neighbor expansion, reranking.

Что сделано:

- добавлен `docx_supplement_scroll_limit` в `Settings`;
- `RagService` теперь делает DOCX supplement внутри разрешённого scope:
  - `tenant_id`;
  - `bucket_ids`;
  - `document_ids`;
  - `source_paths`;
- supplement срабатывает только для `source_type=docx` и ограниченного document scope;
- добавлен exact/lexical supplement для code-like terms: `ModifyUsers`, `React`, `async`, `Task`, числовые маркеры;
- `File:` line исключается из exact matching, чтобы имя файла `Front&Back_C#.docx` не матчило каждый chunk;
- добавлен neighbor expansion по `paragraph_index` с радиусом 2;
- `paragraph_window` используется как широкий локальный контекст;
- добавлен lightweight reranking:
  - base vector score;
  - exact match boost;
  - небольшой `paragraph_window` boost;
- в response debug появился `retrieval.docx_supplement_count`;
- добавлены unit tests для DOCX exact terms, neighbor expansion и rerank score.

Проверки:

- unit tests: 17 passed;
- compile: `python -m compileall app scripts tests`;
- точечный smoke `async Task ModifyUsers`:
  - `docx_supplement_count=12`;
  - первые sources: `paragraph_window`, paragraph 257, paragraph 258;
  - ответ нашёл и задание, и сигнатуру `async Task ModifyUsers(...)`;
- artifact: `research/m552_frontback_docx_hybrid_latest.jsonl`;
- scenarios: `frontback_docx_structure`, `frontback_docx_react_tasks`, `frontback_docx_async_modify_users`;
- models: `qwen3.5:9b`, `gemma4:12b`, `qwen3:14b`;
- result: 9/9 без failed flags;
- `docx_supplement_count`: 12-14;
- short regression: run id `fc2604a2-230f-485a-9444-eb63d52e4dac`;
- regression scenarios: `general_po_summary`, `excel_ingestion`, `bucket_no_leak_negative`, `docx_ingestion`;
- result: 4/4 `ok`, `failed_flags=0`.

Вывод:

- M5.5.2 стал первым полноценным DOCX hybrid retrieval step;
- теперь backend не просто отдаёт raw top-k Qdrant, а собирает локальный evidence bundle;
- это ближе к production RAG: vector search находит candidates, deterministic supplement добавляет точные/соседние chunks, reranking упорядочивает результат;
- следующий возможный шаг - section-aware DOCX parsing и отдельное распознавание `code_block`.

## 2026-07-09: M5.6.1 Image OCR Baseline Start

Контекст:

- после PDF/Excel/DOCX следующий формат M5 - изображения;
- пользователь добавил реальные fixtures в `data/raw/docx_fixtures`;
- для M5.6 решили идти поэтапно:
  - сначала OCR-only baseline;
  - затем vision digest/caption через multimodal model.

Выбранные fixtures:

- `just_text.png` - чистый русский текст, лучший первый OCR smoke;
- `tablet.png` - таблица/коммерческое предложение, будущий table OCR case;
- `charts.png` и `diagram.jpeg` - графики, лучше подходят для chart/vision digest;
- `image.png` - фото с крупной надписью UFA, подходит для vision/caption smoke;
- `zabbix.jpg` - monitoring chart, сложнее для OCR, полезен позже для vision/chart understanding.

Что сделано:

- добавлены Python dependencies: `pillow`, `pytesseract`;
- добавлен image OCR loader для `.png`, `.jpg`, `.jpeg`;
- loader создаёт `RawDocument` с `source_type=image_ocr`;
- metadata: `file_name`, `block_type=image_ocr`, `image_width`, `image_height`, `image_format`, `ocr_engine=tesseract`, `ocr_languages=rus+eng`;
- `tenant_id/bucket_id` propagation сохраняется;
- если системный Tesseract недоступен, loader не валит весь ingestion, а пропускает image OCR с warning;
- добавлен unit test без реального Tesseract через monkeypatch;
- добавлен evaluation scenario `image_ocr_ingestion`.

Проверки:

- попытка установить Tesseract через `sudo apt-get install ...` не прошла, потому что sudo требует интерактивную авторизацию;
- пользователь установил системный Tesseract вручную;
- доступные языки: `eng`, `rus`, `osd`;
- unit tests: 18 passed;
- compile: `python -m compileall app scripts tests`;
- real loader smoke: 6 `image_ocr` documents;
- `just_text.png` и `tablet.png` распознаны хорошо;
- `charts.png`, `diagram.jpeg`, `zabbix.jpg` распознаются частично, что подтверждает необходимость отдельного vision/chart digest;
- reindex: 685 documents, 718 chunks;
- `image_ocr_ingestion` smoke: run id `4132007a-f610-423e-9f3a-4844525d9c31`;
- result: sources=1, `failed_flags=0`;
- short regression: run id `a7801121-cb2a-4278-950c-3b99f6dadb8b`;
- scenarios: `general_po_summary`, `excel_ingestion`, `bucket_no_leak_negative`, `docx_ingestion`, `image_ocr_ingestion`;
- result: 5/5 `ok`, `failed_flags=0`.

Вывод:

- M5.6.1 OCR baseline работает end-to-end;
- OCR хорошо подходит для картинок с текстом и простых таблиц;
- графики/фото/monitoring charts требуют vision/caption digest, а не только OCR;
- vision/caption остаётся отдельным M5.6.2, потому что OCR и visual understanding решают разные задачи.

## 2026-07-09: M5.6.2 Image Vision Digest

Контекст:

- OCR baseline хорошо распознаёт `just_text.png` и `tablet.png`, но плохо подходит для фото, графиков и monitoring charts;
- локальная модель `gemma4:12b` уже установлена в Ollama и является более актуальным кандидатом для vision digest;
- проверка через `/api/generate` с `images` подтвердила, что `gemma4:12b` умеет vision input.

Что сделано:

- `OllamaClient.generate()` получил optional `images`;
- добавлен `image_digest_service.py`;
- vision digest создаётся во время `scripts.ingest_seed_data`;
- добавлены settings: `image_vision_enabled`, `image_vision_model`;
- изображение нормализуется в PNG через Pillow перед отправкой в vision model;
- digest documents имеют `source_type=image_digest`;
- metadata: `block_type=image_digest`, `image_width`, `image_height`, `image_format`, `vision_model`, `digest_type=vision_caption`;
- добавлен evaluation scenario `image_digest_ingestion`;
- добавлены unit tests для image digest service и image payload в `OllamaClient`.
- evaluator усилен через `required_numeric_values`: числовые факты проверяются после нормализации форматов (`1 416 960,00`, `1416960`, `1,416,960.00`, `1.416.960`).
- evaluator усилен через `required_marker_groups`: семантически равные варианты marker-ов проверяются группами, например `("провер", "валидац", "validation")`.

Проверки:

- `gemma4:12b` описала `image.png`: ребёнок рядом с бирюзовой надписью, но текст надписи прочитан как `UEFA`;
- unit tests: 20 passed;
- compile: `python -m compileall app scripts tests`;
- reindex после `gemma4:12b` и image normalization: 691 documents, 724 chunks;
- `image_digest` sources: 6;
- `image_digest_ingestion` smoke на `tablet.png`: run id `43a7e78b-743b-47c9-b606-ed4cc7adce78`;
- result: sources=1, `failed_flags=0`;
- final short regression: run id `a21a3e9e-00f3-44b0-b494-be338cdb79fa`;
- scenarios: `general_po_summary`, `excel_ingestion`, `bucket_no_leak_negative`, `docx_ingestion`, `image_ocr_ingestion`, `image_digest_ingestion`;
- result: 6/6 `ok`, `failed_flags=0`.

Наблюдения:

- `image.png`: vision digest хорошо описывает сцену, тогда как OCR почти бесполезен;
- `tablet.png`: OCR и vision оба полезны, но дают разные представления: OCR точнее по строкам, vision лучше summarization;
- `diagram.jpeg` и `zabbix.jpg`: vision digest уже полезнее OCR для смысла графика;
- `charts.png` сначала был пропущен vision digest с HTTP 400 от Ollama, потому что Pillow определяет файл как `WEBP` при расширении `.png`;
- это частый пользовательский сценарий: файл переименован без реальной конвертации;
- добавлена нормализация изображения в PNG перед vision call.
- после перехода на `gemma4:12b` модель прочитала надпись на `image.png` как `UEFA` вместо ожидаемого `UFA`;
- это важный quality finding: vision caption полезен для сцены, но точное чтение текста на фото требует OCR/vision reconciliation;
- стабильный smoke перенесён на `tablet.png`, где digest проверяет коммерческое предложение и сумму;
- сумма `1 416 960,00` теперь проверяется не через хрупкий текстовый marker `416`, а через нормализованный числовой факт `1416960`.
- three-model smoke после marker groups: run id `78b0e70f-3a04-4d75-9910-78baa54d2672`;
- artifact: `research/m56_three_model_10_scenario_latest.jsonl`;
- scenarios: `image_ocr_ingestion`, `image_digest_ingestion`, `pdf_text_ingestion`, `excel_ingestion`, `docx_ingestion`, `bucket_alpha_positive`, `bucket_beta_positive`, `bucket_no_leak_negative`, `general_po_summary`, `no_answer_groundedness`;
- result: `qwen3.5:9b` 10/10, avg latency около 9.2s; `gemma4:12b` 10/10, avg latency около 10.9s; `qwen3:14b` 10/10, avg latency около 12.9s.

Вывод:

- для изображений теперь есть два независимых evidence слоя: `image_ocr` для текста и `image_digest` для визуального смысла;
- это соответствует общей M5 retrieval стратегии: разные представления одного source индексируются как text evidence;
- RAG-answer модель получает уже извлечённый текст/digest, а не исходную картинку.

## 2026-07-09: M5.7 Complex Office Files

Контекст:

- пользователь добавил fixtures: `sample-with-images.docx`, `sample-with-table.docx`, `diagramms.xlsx`, `diagramms2.xlsx`, `hard_for_analis.xls`;
- цель этапа: проверить сложные Office-файлы до UI/M6, чтобы ingestion умел доставать не только plain text/table rows, но и embedded media/charts.

Что сделано:

- DOCX embedded images извлекаются из `word/media/*`;
- XLSX embedded images извлекаются из `xl/media/*`;
- embedded images проходят через уже существующие evidence-слои: `image_ocr` и `image_digest`;
- metadata сохраняет `parent_source_type`, `embedded_path`, `embedded_image_index`;
- Excel native charts индексируются как `source_type=excel_chart`;
- для обычных openpyxl charts используется `_charts`;
- для modern chartEx/chart XML добавлен fallback по `xl/charts/chart*.xml` плюс visible workbook context.

Проверки:

- unit tests: 28 passed;
- compile: `python -m compileall app scripts tests`;
- reindex: 1012 documents, 1057 chunks;
- M5.7 qwen smoke: run id `c9633abd-ed9d-4351-b7db-33e1386f5147`, 4/4 сценария, `failed_flags=0`;
- M5.7 three-model smoke: run id `c59e112c-aa33-472c-a15e-55f15a066428`;
- artifact: `research/m57_complex_office_three_model_latest.jsonl`;
- result: `qwen3.5:9b` 4/4, avg latency около 9.9s; `gemma4:12b` 4/4, avg latency около 15.3s; `qwen3:14b` 4/4, avg latency около 13.2s.

Наблюдения:

- `sample-with-images.docx` по тексту выглядит как sample с embedded image, но фактическая картинка оказалась графиком прибыли; evaluator был поправлен на реальное image evidence;
- пользователь подтвердил, что картинка была намеренно заменена без обновления текста документа: это стало полезным mismatch fixture;
- система корректно разделила evidence: `docx` paragraphs говорят про gradient, а `image_digest` / `image_ocr` по embedded image говорят про график прибыли;
- `diagramms.xlsx` содержит декоративную embedded PNG image и отдельно chartEx Pareto chart в XML, поэтому это два разных evidence: `image_digest` и `excel_chart`;
- `diagramms2.xlsx` содержит native `AreaChart`, который openpyxl распознаёт как chart object;
- `.xls` остаётся сложнее для embedded media, потому что это legacy binary формат, не zip-based Office Open XML.

Вывод:

- M5.7 закрыл важную production-minded границу: Office-файл может содержать несколько типов evidence одновременно;
- для графиков в Excel нельзя полагаться только на картинки: часть диаграмм живёт как native chart/XML и должна индексироваться отдельно;
- следующий крупный шаг по M5 - расширить сценарии до большого M5 regression набора и отдельно решить, насколько глубоко поддерживать legacy `.xls` embedded media.

## 2026-07-09: M5.7.5 DOCX Text vs Visual Evidence Mismatch

Контекст:

- `sample-with-images.docx` намеренно содержит mismatch: текст документа описывает `gradient image`, но embedded image фактически является графиком прибыли;
- это полезный portfolio-case: система должна не просто отвечать по картинке, а уметь сравнить разные evidence layers внутри одного файла.

Что сделано:

- добавлен scenario `docx_text_image_mismatch`;
- scenario использует `source_types=["docx", "image_digest", "image_ocr"]` и конкретный `source_path`;
- `RagService` усилен: если запрос находится в document scope и явно просит несколько `source_types`, backend поднимает недостающие source types в первые `top_k`;
- fixed subtle retrieval issue: раньше visual evidence был в candidate list, но оказывался за пределами final `top_k`.

Проверки:

- focused tests: 13 passed;
- compile: `python -m compileall app scripts tests`;
- initial smoke показал retrieval gap: sources были только `docx`, модель честно отвечала, что картинки нет в context;
- после top-k required source type fix sources стали включать `image_ocr`, `image_digest` и `docx`;
- three-model smoke: run id `9bde5707-a50c-4dc7-b250-4b50e739b103`;
- artifact: `research/m575_docx_text_image_mismatch_latest.jsonl`;
- result: `qwen3.5:9b`, `gemma4:12b`, `qwen3:14b` прошли scenario без failed flags.

Наблюдения:

- Qwen-модели сначала слишком осторожно говорили, что без пикселей нельзя проверить изображение;
- scenario prompt был уточнён: `image_digest/image_ocr` являются extracted evidence по фактической embedded image;
- после этого модели корректно зафиксировали mismatch: текст говорит про gradient, visual evidence говорит про график прибыли.

Вывод:

- M5.7.5 подтверждает, что разные representations одного файла могут использоваться совместно;
- следующий hardening-кандидат: создавать отдельный `office_media_consistency` evidence на ingestion этапе, чтобы mismatch был вычислен заранее, а не только во время RAG-answer.

## 2026-07-09: M5.7.6 Office Media Consistency Evidence

Контекст:

- после M5.7.5 стало понятно, что retrieval-time comparison работает, но продуктово удобнее иметь заранее созданный consistency evidence;
- пользователь подтвердил идею: backend должен уметь отвечать на вопрос “есть ли расхождение между текстом и картинками?” без ручного перечисления `docx/image_digest/image_ocr`.

Что сделано:

- добавлен `office_media_consistency_service.py`;
- ingestion создаёт `RawDocument` с `source_type=office_media_consistency` после добавления image digests;
- consistency evidence объединяет document text, embedded image digest и embedded image OCR;
- metadata содержит `parent_source_type`, `embedded_path`, `embedded_image_index`, `compared_source_types`, `consistency_status`;
- deterministic baseline ставит `potential_mismatch`, если document text говорит про gradient, а visual evidence говорит про chart/profit.

Проверки:

- unit tests: 30 passed;
- compile: `python -m compileall app scripts tests`;
- reindex: 1014 documents, 1061 chunks;
- qwen smoke после summary fix: run id `3bcf0552-db06-4c0a-b3e2-dec89b99f8d5`, `failed_flags=0`;
- three-model smoke: run id `ebf63ad4-3b31-4ae0-a259-20579fc3744f`;
- artifact: `research/m576_office_media_consistency_latest.jsonl`;
- result: `qwen3.5:9b`, `gemma4:12b`, `qwen3:14b` прошли scenario без failed flags.

Наблюдения:

- первая версия consistency evidence была слишком длинной: retrieval находил source, но chunk не всегда содержал явный mismatch summary;
- после добавления `Consistency reason` в начало content все модели стабильно увидели расхождение;
- `diagramms.xlsx` получил `review_needed`, потому что декоративная embedded image и табличный Pareto chart не срабатывают на текущую deterministic mismatch rule.

Вывод:

- M5.7.6 добавил первый ingestion-level media consistency layer;
- это лучше, чем каждый раз заставлять RAG собирать `docx + image_digest + image_ocr` вручную;
- future hardening: заменить/дополнить deterministic rule LLM-based consistency checker для сложных caption/image/table случаев.

## 2026-07-09: M5.8 Legacy/Hard Excel Edge Cases

Контекст:

- пользователь добавил `data/raw/excel_fixtures/hard_for_analis.xls`;
- цель этапа: понять, что реально достаёт `pandas/xlrd` из старого `.xls`, есть ли embedded/visual элементы, и нужен ли отдельный heavy fallback.

Что выяснили:

- файл является `Composite Document File V2` / legacy OLE/BIFF Excel;
- `xlrd` видит 1 лист `Прайс с 01.05`, 140+ строк, 12 колонок при `formatting_info=True`, 157 merged cells;
- `pandas.read_excel` достаёт row-level text, включая строку с `ПЯТНИЦКОЕ НЕФИЛЬТРОВАННОЕ`;
- `xlrd` не отдаёт embedded images как структурированные pictures;
- бинарный scan файла показывает JPEG/PNG signatures;
- после полного Pillow validation найдено 27 читаемых embedded images.

Что сделано:

- `iter_office_embedded_images()` теперь учитывает `.xls`;
- для `.xls` добавлен lightweight fallback: валидные JPEG/PNG blobs извлекаются по binary signatures;
- повреждённые blobs отсекаются через полную загрузку изображения, а не только `Image.verify()`;
- legacy images получают metadata `parent_source_type=xls` и `embedded_path=legacy-binary/imageN.jpg|png`;
- existing `image_ocr` и `image_digest` pipelines автоматически начали работать для `.xls` embedded images;
- Excel retrieval supplement усилен: кроме длинных numeric terms он учитывает значимые lexical terms из вопроса, чтобы product-name queries находили нужную row.

Проверки:

- targeted tests после реализации: 21 passed;
- reindex после фильтрации broken blob: 1073 documents, 1145 chunks;
- M5.8 final three-model smoke: run id `1232422c-65b0-4e20-9660-7b65d95f04be`;
- artifact: `research/m58_legacy_hard_excel_latest.jsonl`;
- scenarios: `legacy_xls_text_ingestion`, `legacy_xls_embedded_image_digest`;
- models: `gemma4:12b`, `qwen3.5:9b`, `qwen3:14b`;
- result: 2/2 scenarios x 3 models, `failed_flags=0`.

Наблюдения:

- первый text scenario показал retrieval gap: dense top-k находил похожие строки прайса, но не точную строку с `ПЯТНИЦКОЕ НЕФИЛЬТРОВАННОЕ`;
- это не ingestion problem: строка была в Qdrant, но требовался lexical supplement по product name;
- после добавления Excel lexical exact terms row 11 стала попадать в контекст, и все модели ответили корректно;
- evaluator numeric markers не стоит использовать для каждого числа подряд: `4,1 %` лучше проверять marker group, а `30` и `3500` - numeric normalization.

Вывод:

- для M5 baseline не нужен LibreOffice/headless converter;
- текущий production-minded компромисс: `.xls` rows через `pandas/xlrd`, embedded images через lightweight binary fallback, ограничения честно фиксируются в metadata;
- future hardening: если понадобятся координаты картинок, shapes, OLE objects или восстановление layout, тогда понадобится отдельный legacy Office conversion/parsing layer.

## 2026-07-09: M5.8.1 DOCX/XLSX Image Anchor Metadata

Контекст:

- после M5.8 стало понятно, что legacy `.xls` умеет отдавать картинки как evidence, но не умеет связывать их с конкретными строками;
- пользователь добавил новые fixtures: `sample-with-table 2.docx` и `hard_for_analis_2.xlsx`;
- цель этапа: проверить более реалистичный вопрос “что написано на картинке у продукта с параметрами X и ценой Y?”.

Что выяснили:

- `sample-with-table 2.docx` содержит таблицу товаров, где каждая product row имеет отдельную image cell;
- DOCX XML позволяет связать `word/media/imageN.png` с конкретной table row/cell через `word/document.xml` и relationships;
- `hard_for_analis_2.xlsx` содержит 75 images, и `openpyxl` видит anchors;
- для строки с `ПЯТНИЦКОЕ НЕФИЛЬТРОВАННОЕ`, `4,1 % алкоголь`, `11% плотность`, `3500 р` видны anchors `B11` и `E11`;
- это существенно лучше, чем `.xls` binary fallback, потому что `.xlsx` сохраняет layout anchors в OpenXML.

Что сделано:

- `EmbeddedImage` получил optional `metadata`;
- DOCX extraction добавляет `anchor_type=docx_table_cell` или `docx_paragraph`;
- DOCX table-cell images получают `table_index`, `table_row_index`, `table_cell_index`, `table_row_text`, `linked_text`;
- DOCX paragraph images получают `paragraph_index`, `paragraph_text`, `previous_paragraph_text`, `linked_text`;
- XLSX images извлекаются через `openpyxl` `_images` и получают `anchor_type=xlsx_cell`, `sheet_name`, `anchor_row`, `anchor_col`, `anchor_cell`, `nearby_row_text`, `linked_text`;
- `image_ocr` и `image_digest` content теперь содержит `Linked text`, чтобы vector retrieval мог найти картинку по тексту товарной строки;
- добавлены scenarios `docx_table_image_anchor_digest` и `xlsx_row_image_anchor_digest`.

Проверки:

- focused tests: 13 passed;
- reindex: 1423 documents, 1614 chunks;
- final three-model smoke: run id `ffb874c7-ba06-4d3b-a437-275df3928a6b`;
- artifact: `research/m581_office_image_anchor_latest.jsonl`;
- scenarios: `docx_table_image_anchor_digest`, `xlsx_row_image_anchor_digest`;
- models: `gemma4:12b`, `qwen3.5:9b`, `qwen3:14b`;
- result: 2/2 scenarios x 3 models, `failed_flags=0`.

Наблюдения:

- первый вариант evaluator требовал, чтобы ответ обязательно повторял `ПЯТНИЦКОЕ НЕФИЛЬТРОВАННОЕ`, но часть моделей корректно отвечала про картинку без повторения полного названия;
- product binding лучше проверять metadata flags (`linked_text`, `anchor_type`, `anchor_row`), а response markers оставить для ответа/визуального содержания;
- `image_digest` иногда искажает текст на этикетке (`БУРНИТВО`, `БУЛЬНИТВО` вместо ожидаемого названия), поэтому visual digest полезен, но точное чтение текста на этикетках всё ещё требует OCR/vision reconciliation.

Вывод:

- DOCX/XLSX image anchor metadata закрывает важный product case: “картинка у строки/товара”;
- для `.docx` и `.xlsx` теперь можно строить evidence bundle вокруг table row / anchor cell;
- legacy `.xls` layout linking остаётся future hardening через LibreOffice/headless или специализированный BIFF/Escher parser.

Future access-control note:

- field-level access для таблиц возможен, но это отдельный policy/redaction layer;
- правильная граница: parsing -> structured cell/row metadata -> authorization/redaction -> retrieval/prompt;
- LLM не должен решать, можно ли показывать `price`; backend должен удалить или заменить restricted fields до prompt.

## 2026-07-09: M5.8.2 Scanned Table Layout OCR Baseline

Контекст:

- после DOCX/XLSX anchor metadata пользователь спросил про сканы/скриншоты таблиц, где документ уже не содержит структурных anchors;
- цель этапа: проверить, можно ли восстановить минимальную table structure из пикселей и связать image cell с row text;
- продвинутые инструменты (`PaddleOCR PP-Structure`, `docTR`, `layoutparser`, table detection models, Donut/LayoutLM/Florence-like) решено оставить отдельным research spike после baseline.

Что сделано:

- добавлен PIL-based grid detector без новой тяжёлой зависимости;
- detector ищет длинные непрерывные горизонтальные/вертикальные линии таблицы;
- найденная сетка превращается в row/cell regions;
- последняя колонка используется как baseline image column;
- row crop OCR-ится через Tesseract для `linked_text`;
- image cell crop превращается в `EmbeddedImage` с `parent_source_type=scanned_table` и `anchor_type=scanned_table_cell`;
- `image_ocr` и `image_digest` автоматически получают `linked_text`, `table_row_bbox`, `image_cell_bbox`;
- добавлен fixture `data/raw/scanned_fixtures/scanned-table-products.png`;
- добавлен scenario `scanned_table_image_anchor_digest`.

Проверки:

- focused tests: 10 passed;
- reindex: 1440 documents, 1629 chunks;
- three-model smoke: run id `86d7cdf3-4a8a-4d26-b653-f6970715b83d`;
- artifact: `research/m582_scanned_table_layout_ocr_latest.jsonl`;
- models: `gemma4:12b`, `qwen3.5:9b`, `qwen3:14b`;
- result: 1 scenario x 3 models, `failed_flags=0`.

Наблюдения:

- первый вариант line detector считал суммарные line pixels и ошибочно принимал повторяющиеся края этикеток за линии таблицы;
- fix: считать самый длинный непрерывный сегмент линии, а не сумму пикселей по всей оси;
- Tesseract linked text остаётся шумным, но для retrieval достаточно наличия ключевых фактов (`3500`, `4,1`, `11%`);
- vision digest по crop хорошо описывает именно image cell, а не всю страницу.

Вывод:

- для хороших сканов с явной сеткой можно построить полезный baseline без OpenCV/PaddleOCR;
- задача принципиально отличается от DOCX/XLSX: там структура читается из файла, здесь структура восстанавливается из pixels;
- следующий разумный шаг - отдельный PaddleOCR PP-Structure spike и сравнение с текущим baseline на тех же fixtures.

Future hardening:

- поддержать таблицы без видимых линий;
- определять image column не только как последнюю колонку;
- добавить PDF page rendering для scanned PDF;
- сравнить PaddleOCR PP-Structure, docTR, layoutparser, table detection models и Donut/LayoutLM/Florence-like подходы.

## 2026-07-09: M5.8.3 PaddleOCR PP-Structure Spike Harness

Контекст:

- пользователь хочет посмотреть “взрослый” вариант table/layout OCR, особенно PaddleOCR, потому что встречал его на прошлом проекте;
- после M5.8.2 baseline важно не заменить рабочий код вслепую, а сравнить PaddleOCR PP-Structure с нашим простым grid detector на одном fixture.

Что сделано:

- добавлен optional script `backend/scripts/spike_paddleocr_structure.py`;
- script не добавляет PaddleOCR в обязательные зависимости backend;
- script проверяет наличие `paddleocr` и `paddle`;
- если зависимости доступны, запускает `PPStructureV3`/legacy `PPStructure` на `data/raw/scanned_fixtures/scanned-table-products.png`;
- script поддерживает PaddleOCR 3.7 API через `predict()` и сохраняет compact summary новых result objects;
- если зависимостей нет, сохраняет compatibility artifact со статусом `missing_dependency`.

Проверки:

- fallback check в текущем backend venv: Python 3.14.4;
- `paddleocr` отсутствует;
- `paddle` отсутствует;
- script run завершился штатно, без падения backend;
- artifact: `research/m583_paddleocr_structure_spike_latest.json`;
- fallback status: `missing_dependency`;
- real spike env на Python 3.11.15: `paddleocr==3.7.0`, `paddlex==3.7.2`, `paddlex[ocr]`, `paddlepaddle==3.2.2`;
- `paddlepaddle==3.3.1` на CPU падал с известной oneDNN/PIR ошибкой `ConvertPirAttribute2RuntimeAttribute not support [pir::ArrayAttribute<pir::DoubleAttribute>]`;
- после downgrade до `paddlepaddle==3.2.2` и установки `paddlex[ocr]` script завершился со статусом `completed`;
- PPStructureV3 нашёл `table` block, 7 layout boxes и сформировал HTML таблицы с image references.

Наблюдения:

- PaddlePaddle часто имеет ограничения по Python wheel compatibility;
- с Python 3.14 установка может оказаться проблемной, поэтому безопаснее держать PaddleOCR spike изолированным;
- если установка в текущий `.venv` не пройдёт, стоит создать отдельное Python 3.10/3.11 окружение только для OCR/layout experiments;
- для PaddleOCR 3.7 одного `paddleocr` недостаточно для PPStructureV3: нужен `paddlex[ocr]`.

Вывод:

- M5.8.3 остаётся spike harness, а не полноценной PaddleOCR integration;
- это правильная граница: основной backend остаётся стабильным, а тяжёлые OCR/layout зависимости проверяются отдельно;
- PPStructureV3 даёт более богатый table/layout output, чем наш baseline, но требует тяжёлого отдельного окружения и внимательной нормализации результата в `linked_text` evidence.

## 2026-07-09: M5 Full Regression Follow-Up Fixes

Контекст:

- после большого M5 regression на 49 сценариях и трёх моделях осталось 8 quality-flag failures из 147 результатов;
- технических ошибок не было, но 4 сценария требовали разбора: `excel_ingestion`, `xlsx_row_image_anchor_digest`, `docx_text_image_mismatch`, `office_media_consistency_mismatch`;
- цель follow-up: отделить реальные retrieval/ingestion проблемы от устаревших evaluator expectations.

Что сделано:

- `xlsx_row_image_anchor_digest`: добавлен lexical supplement для XLSX anchored `image_digest` sources;
- supplement использует exact terms из вопроса (`4,1`, `11`, `3500`) и поднимает картинки, чей `linked_text` содержит больше совпадений;
- подтверждено, что для `hard_for_analis_2.xlsx` первыми возвращаются `anchored_image5` и `anchored_image7` с `anchor_row=11`;
- `excel_ingestion`: scenario привязан к правильному fixture `product_owner_metrics.xlsx`, где есть `enterprise onboarding` и рекомендация про `Excel import validation`;
- `excel_ingestion`: literal marker `validation` заменён на marker group `validation / валидац / провер`;
- `office_media_consistency`: evidence сделан compact, чтобы `Consistency status` и `Consistency reason` оставались в первом и единственном chunk;
- добавлены focused tests для XLSX visual exact matching и compact consistency evidence.

Проверки:

- focused tests: `19 passed`;
- reindex после compact consistency evidence: `1440 documents`, `1503 chunks`;
- targeted regression run id: `9dafb2f1-dd15-4c0c-ae98-bef31758c202`;
- targeted regression: 4 scenarios x 3 models = 12 results;
- result: technical errors `0`, quality-flag failures `0`.

Вывод:

- реальные M5 failures после большого прогона закрыты targeted regression;
- перед переходом к `M5.9 Voice UI Bridge` стоит повторить полный M5 regression, чтобы подтвердить отсутствие вторичных регрессий;
- важный retrieval урок: для anchored visual evidence нельзя полагаться только на vector similarity, если пользователь задаёт точные числовые/табличные признаки.

## 2026-07-10: Regression Strategy Before M5.9

Контекст:

- перед переходом к `M5.9 Voice UI Bridge` пользователь предложил разделить большой прогон на два этапа;
- цель: сначала выбрать лучшую модель именно для document-heavy RAG, а затем проверить весь проект без полного Cartesian product;
- long multi-turn user journey решено оставить отдельным третьим слоем чуть позже.

Что сделано:

- добавлен `research/REGRESSION_ENV_COMMANDS.md` с командами для Docker, Postgres/Qdrant, backend server, health check и optional reindex;
- добавлен `research/DOCUMENT_ONLY_REGRESSION_SCENARIOS.md` с document-only набором: 16 document scenarios x 3 models = 48 results;
- добавлен `research/FULL_PROJECT_REGRESSION_SCENARIOS.md` с full project strategy без Cartesian product;
- full project regression разделён на:
  - core chat/context/access: 18 scenarios x 3 models;
  - summary/memory: 15 scenarios x `qwen3.5:9b`;
  - documents: 16 scenarios x best document model from document-only regression.

Вывод:

- такой подход сохраняет диагностируемость и не раздувает прогон до шумной матрицы “всё на всём”;
- document-only regression должен выбрать модель для документов;
- full project regression после этого проверит весь продуктовый цикл более экономно: 85 results вместо 147 для полного Cartesian product.

## 2026-07-10: Final M5 Document And Full Project Regression

Контекст:

- после follow-up фиксов был запущен отдельный document-only regression по трём моделям;
- затем был запущен full project regression без полного Cartesian product;
- цель: подтвердить стабильность M5 перед переходом к `M5.9 Voice UI Bridge`.

Document-only regression:

- run id: `5023f3ef-e5c5-4298-a7c9-4b8ece6fe349`;
- сценарии: `16`;
- модели: `gemma4:12b`, `qwen3.5:9b`, `qwen3:14b`;
- total results: `48`;
- technical errors: `0`;
- marker failures: `0`;
- `gemma4:12b`: `16/16`, avg latency `12798 ms`;
- `qwen3.5:9b`: `16/16`, avg latency `10872 ms`;
- `qwen3:14b`: `16/16`, avg latency `11026 ms`.

Выбор document model:

- все три модели прошли document-only regression без quality failures;
- `qwen3.5:9b` выбран для document slice, потому что показал лучшую среднюю latency при равном качестве;
- `qwen3:14b` оказался близко по средней latency, но имел более высокий max latency (`22085 ms`).

Full project regression:

- core chat/context/access run id: `d3ac1bb1-89a9-4519-b028-3cebe521e04e`;
- summary/memory run id: `58e4bf90-55cd-484c-9863-6ce473c2d534`;
- documents run id: `2ecdcd0b-f505-4327-98cd-ee65fd0194a1`;
- total results: `85`;
- technical errors: `0`;
- marker failures: `0`;
- core chat/context/access: `54/54`;
- summary/memory on `qwen3.5:9b`: `15/15`;
- documents on `qwen3.5:9b`: `16/16`.

Вывод:

- M5 ingestion/retrieval слой стабилизирован на текущем уровне;
- подтверждены PDF, Excel, DOCX, image OCR, vision digest, embedded Office images, Excel charts, legacy `.xls`, anchored DOCX/XLSX images, scanned table baseline и `office_media_consistency`;
- `qwen3.5:9b` остаётся лучшим универсальным кандидатом для следующего этапа, потому что прошёл documents, summary/memory и core сценарии;
- можно переходить к обсуждению `M5.9 Voice UI Bridge`, оставив long multi-turn user journey отдельным будущим e2e regression layer.

## 2026-07-10: Roadmap Realignment After M5

Контекст:

- после final M5 regression стало понятно, что document/RAG слой достаточно стабилен для перехода к следующему крупному направлению;
- ближайший фокус смещён с voice/multi-agent experiments на backend hardening, LoRA Text-to-SQL и analytics UI;
- multi-agent, voice input, multi-collection retrieval и advanced model routing остаются future features.

Решение:

- перед M7/M8 добавить обязательный Backend Hardening Block;
- M7 определить как `LoRA Text-to-SQL Fine-Tuning`;
- M8 определить как `Analytics UI, Dashboards And Reports`;
- fine-tuning делать именно как LoRA/QLoRA прикладной Text-to-SQL кейс, а не как classifier/router baseline;
- baseline models для M7: `qwen3.5:9b`, `gemma4:12b`, `qwen2.5-coder:7b`, опционально `qwen2.5-coder:14b`;
- LoRA candidate: Qwen Coder 7B class model;
- основная метрика M7: не “модель красиво отвечает”, а SQL validity, execution success, schema adherence, read-only safety и latency.

Правила выполнения:

- каждый крупный stage завершается tests/smoke/regression по риску изменения;
- результаты тестирования фиксируются в журнале;
- после завершённого stage делается отдельный commit;
- если coder models показывают слабый baseline, модельная матрица может быть заменена на более сильные локальные модели по фактическим результатам;
- документация описывает только инженерные цели проекта и не привязывает roadmap к внешним причинам.

Вывод:

- новый порядок лучше соответствует текущей зрелости проекта: сначала укрепить backend, затем добавить измеримый LoRA fine-tuning кейс, после этого сделать аналитический UI/reporting layer;
- M5 остаётся закрытым стабильным фундаментом, а дальнейшая работа строится вокруг PostgreSQL analytics, safe SQL generation и воспроизводимых benchmarks.

## 2026-07-10: Backend Hardening Roadmap

Контекст:

- перед M7/M8 нужен отдельный production-readiness проход по backend;
- hardening должен быть не “большим рефакторингом”, а последовательностью небольших проверяемых stages;
- CI/CD пока не входит в scope, фокус остаётся на локально воспроизводимых командах, tests, smoke checks и regression.

Что сделано:

- добавлен `research/BACKEND_HARDENING_ROADMAP.md`;
- roadmap привязан к текущему baseline: FastAPI, async SQLAlchemy, Qdrant, Ollama, document ingestion и evaluation history;
- 11 направлений разложены на implementation stages:
  - Alembic migrations;
  - DB constraints/indexes;
  - config validation;
  - structured logging/request id;
  - error handling policy;
  - request validation/limits;
  - Auth/RBAC foundation;
  - ingestion idempotency/status model;
  - background jobs;
  - health/readiness diagnostics;
  - Redis-backed queueing, rate limiting и Ollama concurrency control.

Вывод:

- первым implementation шагом должен быть Alembic, потому что все дальнейшие DB changes лучше делать через migration discipline;
- Redis/Ollama load protection остаётся обязательным hardening stage, но его безопаснее делать после config, errors, limits и readiness checks;
- перед M7 Text-to-SQL нужен compact backend regression, чтобы подтвердить, что hardening не ослабил уже стабилизированный M5 behavior.

## 2026-07-10: Backend Hardening H1 Alembic Migrations

Контекст:

- до hardening backend создавал таблицы через `Base.metadata.create_all()` на startup;
- для дальнейших DB changes нужен явный migration history;
- при этом local demo не должен сломаться сразу после добавления Alembic.

Что сделано:

- добавлен Alembic scaffold в `backend/alembic`;
- добавлен initial migration `20260710_0001_initial_schema`;
- migration покрывает текущие таблицы: chat sessions/messages, conversation summaries, RAG logs, source logs, evaluation runs/results;
- добавлен `DATABASE_AUTO_CREATE_TABLES` fallback flag;
- startup теперь вызывает `init_db(..., auto_create=settings.database_auto_create_tables)`;
- `/health` показывает `database_auto_create_tables`;
- добавлен `pytest.ini`, чтобы tests запускались из корня без ручного `PYTHONPATH`;
- README и `.env.example` обновлены командами Alembic и fallback policy.

Проверки:

- Alembic smoke на временной PostgreSQL database: `alembic upgrade head` -> `20260710_0001 (head)`;
- Alembic consistency check после upgrade: `No new upgrade operations detected`;
- focused tests: `3 passed`;
- full backend tests: `44 passed`, `1` existing Qdrant compatibility warning;
- lints по изменённым Python-файлам: ошибок нет.

Вывод:

- новая пустая БД теперь воспроизводимо поднимается через migration path;
- `create_all` оставлен только как local fallback и может быть отключён через `DATABASE_AUTO_CREATE_TABLES=false`;
- следующий hardening шаг: DB constraints/indexes через отдельную Alembic migration.

## 2026-07-10: Backend Hardening H3 Config, Readiness And Request Limits

Контекст:

- перед Redis/Ollama load protection backend должен иметь явные лимиты и понятную readiness диагностику;
- старый `/health` смешивал liveness и readiness;
- request validation частично была в Pydantic models, но не была связана с runtime config.

Что сделано:

- добавлены validators в `Settings`: URL, non-empty string, positive numeric values, ranges для score/generation options;
- сохранено поведение `RAG_SCORE_THRESHOLD=""` как отключение score threshold;
- добавлены request limit settings: `MAX_CHAT_MESSAGE_CHARS`, `MAX_RAG_TOP_K`, `MAX_FILTER_VALUES`, `MAX_FILTER_VALUE_CHARS`;
- `/chat` и `/rag/chat` теперь проверяют runtime limits до expensive path;
- добавлены `/health/live` и `/health/ready`;
- `/health` оставлен совместимым и дополнен readiness status, models и limits snapshot;
- README и `.env.example` обновлены.

Проверки:

- focused config/health/limit tests: `10 passed`;
- full backend tests: `52 passed`;
- warnings: existing Qdrant compatibility warning и Starlette TestClient deprecation warning;
- lints по изменённым Python-файлам: ошибок нет.

Вывод:

- backend получил первый слой управляемого отказа до тяжёлых LLM/RAG операций;
- readiness теперь показывает dependency health отдельно от process liveness;
- следующий шаг можно делать как DB constraints/indexes или request tracing/error handling, а Redis/Ollama protection лучше оставить после unified errors и structured logging.

## 2026-07-10: Backend Hardening H4/H5 Request ID And Error Handling

Контекст:

- перед rate limiting/Redis/Ollama overload protection ошибки должны быть трассируемыми;
- без request id сложно связать user-facing error, backend logs и future queue/limiter decisions.

Что сделано:

- добавлен `X-Request-ID` middleware;
- backend принимает внешний `X-Request-ID` или генерирует UUID;
- success и error responses возвращают `X-Request-ID` header;
- добавлены exception handlers для `HTTPException`, `RequestValidationError` и unexpected exceptions;
- error response содержит `detail`, `error_type`, `request_id`;
- README описывает request id и traceable error behavior.

Проверки:

- focused request tracing tests: `10 passed`;
- full backend tests: `55 passed`;
- warnings: existing Qdrant compatibility warning и Starlette TestClient deprecation warning;
- lints по изменённым Python-файлам: ошибок нет.

Вывод:

- backend errors теперь готовы к следующему hardening stage: Redis-backed rate limiting и controlled overload responses;
- будущие `429/503` от queue/concurrency layer смогут возвращаться в едином формате и связываться с логами по request id.

## 2026-07-10: Backend Hardening H11 Redis And Ollama Load Protection

Контекст:

- локальный Ollama inference является узким местом и не должен получать burst traffic напрямую;
- цель hardening stage не в том, чтобы одновременно выполнить 1000 LLM generations, а в controlled backpressure: rate limit, concurrency limit, traceable overload response;
- request id и unified error handling уже подготовлены предыдущим stage.

Что сделано:

- добавлен Redis service в `docker-compose.yml`;
- добавлены Python dependencies `redis` и `hiredis`;
- добавлен `RedisService` с health check и atomic `INCR + EXPIRE`;
- добавлен `RedisRateLimiter` с fixed-window limit и configurable fail-open behavior;
- `/chat` и `/rag/chat` проверяют rate limit перед expensive path;
- добавлен `OllamaLoadGuard` с local semaphore и queue timeout;
- `OllamaClient.generate/embed` теперь проходят через load guard;
- overload от Ollama guard возвращается как traceable `503` с `error_type=ollama_overloaded`;
- readiness учитывает Redis, если `REDIS_ENABLED=true`;
- добавлен `scripts/run_http_burst_smoke.py` для local burst checks;
- README и `.env.example` обновлены Redis/rate/concurrency командами.

Проверки:

- Redis compose smoke: `docker compose up -d redis`, `redis-cli ping` -> `PONG`;
- burst script compile: passed;
- focused load/rate/main tests: `15 passed`;
- full backend tests: `59 passed`;
- warnings: existing Qdrant compatibility warning и Starlette TestClient deprecation warning;
- lints по изменённым Python-файлам: ошибок нет.

Вывод:

- backend получил первый рабочий слой load protection для expensive LLM endpoints;
- rate limiting уже Redis-backed, а Ollama concurrency guard пока process-local, что достаточно для single-process local backend;
- future hardening для production scale: distributed semaphore/queue, worker pool, metrics endpoint и более точные per-user/per-tenant policies.

Follow-up compact regression:

- run id: `d1d86492-d010-48bb-9ba6-f1e527780083`;
- scenarios: `metric_intent`, `no_answer_groundedness`, `follow_up_continuation`, `bucket_no_leak_negative`, `pdf_text_ingestion`, `xlsx_row_image_anchor_digest`;
- model: `qwen3.5:9b`;
- result: `6/6`;
- technical errors: `0`;
- marker failures: `0`.

Вывод regression:

- Alembic/config/health/request-id/Redis/Ollama hardening не сломали ключевой API RAG path;
- можно переходить к M7 Text-to-SQL baseline.

## 2026-07-10: M7 Text-to-SQL Baseline

Контекст:

- перед LoRA fine-tuning нужен честный prompt-only baseline;
- baseline должен измерять не красоту ответа, а SQL validity, execution success, schema adherence, safety и latency;
- Text-to-SQL должен работать только через read-only SQL validator.

Что сделано:

- добавлен `app/services/sql_validator.py`;
- validator извлекает SQL из plain/fenced response;
- validator разрешает один `SELECT` / `WITH ... SELECT` statement;
- validator запрещает destructive keywords: `insert`, `update`, `delete`, `drop`, `alter`, `create`, `truncate` и другие;
- validator проверяет allowed tables и игнорирует CTE aliases как внутренние имена;
- добавлен baseline runner `scripts/run_text_to_sql_baseline.py`;
- schema context строится из SQLAlchemy metadata;
- runner может выполнять valid SQL в read-only PostgreSQL transaction;
- добавлен report `research/TEXT_TO_SQL_BASELINE_2026_07_10.md`;
- artifact: `research/text_to_sql_baseline_latest.json`.

Baseline run:

- models: `qwen3.5:9b`, `gemma4:12b`, `qwen2.5-coder:7b`;
- scenarios: `5`;
- total results: `15`;
- all models: `5/5` valid SQL;
- all models: `5/5` execution success;
- `qwen3.5:9b`: required tables `4/5`, required terms `4/5`, avg latency `863 ms`;
- `gemma4:12b`: required tables `5/5`, required terms `5/5`, avg latency `8534 ms`;
- `qwen2.5-coder:7b`: required tables `5/5`, required terms `5/5`, avg latency `5368 ms`.

Наблюдение:

- `qwen3.5:9b` оказался очень быстрым и сгенерировал executable SQL во всех сценариях;
- главный miss у `qwen3.5:9b`: для `rag_source_type_counts` модель выбрала `rag_request_logs.source_types`, а expected evidence table была `rag_source_logs.source_type`;
- `qwen2.5-coder:7b` показал лучший баланс SQL-specific quality и latency среди perfect-quality candidates;
- `gemma4:12b` тоже дал perfect baseline quality, но был заметно медленнее.

Вывод:

- для следующего M7 этапа сохраняем матрицу `qwen3.5:9b`, `gemma4:12b`, `qwen2.5-coder:7b`;
- LoRA/QLoRA нужно сравнивать с этим baseline, а не считать улучшение заранее;
- следующий шаг: подготовить versioned Text-to-SQL dataset с train/validation/test split.

## 2026-07-10: M7 Text-to-SQL Dataset V1

Контекст:

- после prompt-only baseline нужен versioned dataset для LoRA/QLoRA training spike;
- dataset должен быть валидируемым и воспроизводимым, а не вручную собранным набором случайных строк;
- первый dataset может быть небольшим, если он покрывает разные SQL patterns и имеет clear split.

Что сделано:

- добавлен generator `scripts/generate_text_to_sql_dataset.py`;
- generator строит PostgreSQL schema context из SQLAlchemy metadata с PostgreSQL dialect types;
- generated dataset сохранён в `data/text_to_sql/v1`;
- добавлены `train.jsonl`, `validation.jsonl`, `test.jsonl`, `manifest.json`;
- добавлен report `research/TEXT_TO_SQL_DATASET_V1.md`;
- каждый `output` SQL проходит `validate_read_only_sql`.

Dataset shape:

- total examples: `48`;
- train: `30`;
- validation: `9`;
- test: `9`;
- covered patterns: joins, group by, filtered aggregates, JSONB, lateral joins, order/limit, latency analytics, RAG source analytics, chat/session analytics.

Проверки:

- generation smoke: `48` examples, SQL validation errors `0`;
- script compile: passed;
- full backend tests: `65 passed`;
- lints по изменённым scripts: ошибок нет.

Вывод:

- dataset V1 достаточно хорош для первого LoRA training spike;
- V1 не нужно считать финальным датасетом: после первой оценки LoRA стоит расширить V2 более сложными joins, safety-negative examples и большим числом paraphrases.

## 2026-07-10: M7 LoRA Training Spike

Контекст:

- после Text-to-SQL baseline и dataset V1 нужно проверить, что локальное QLoRA обучение реально запускается на текущем железе;
- base model для spike: `Qwen/Qwen2.5-Coder-7B-Instruct`;
- цель stage: доказать training path, а не получить финальную production LoRA.

Compatibility:

- исходный `torch 2.5.1+cu121` видел RTX 5070 Ti, но не поддерживал compute capability `sm_120`;
- после перехода на nightly `torch 2.12.0.dev20260408+cu128` CUDA op прошёл: `cuda_op_ok [2.0]`;
- `torchvision`/`torchaudio` для LoRA не нужны;
- установлен `kernels>=0.11.1` для bitsandbytes support;
- bitsandbytes 4-bit GPU smoke прошёл.

Что сделано:

- добавлен `scripts/train_text_to_sql_lora.py`;
- script поддерживает 4-bit QLoRA, LoRA params, max steps, max length и `--no-eval`;
- добавлен report `research/TEXT_TO_SQL_LORA_TRAINING_SPIKE_2026_07_10.md`;
- `models/` добавлен в `.gitignore`, чтобы не коммитить большие adapter/checkpoint artifacts.

Training attempts:

- первый 7B QLoRA run загрузил модель, создал adapter и прошёл 2 training steps, но упал на eval с CUDA OOM;
- успешный smoke run: `max_steps=5`, `max_length=512`, `lora_r=8`, `lora_alpha=16`, `--no-eval`;
- trainable params: `20,185,088`;
- train runtime: `11.0894s`;
- train loss: `1.5536`;
- observed loss снизился по шагам: `1.735 -> 1.382`;
- adapter сохранён локально в `models/text_to_sql_lora/qwen2_5_coder_7b_v1_smoke`.

Вывод:

- локальное QLoRA обучение 7B модели жизнеспособно на текущей машине;
- evaluation лучше отделить от training на первых 7B экспериментах, чтобы не ловить OOM;
- следующий шаг: LoRA evaluation на test split против baseline моделей.

## 2026-07-10: M7 LoRA Evaluation

Контекст:

- после успешного LoRA training smoke нужно проверить adapter на held-out test split dataset V1;
- оценка должна использовать тот же SQL validator, что и baseline: read-only SQL, allowed tables, normalized SQL.

Что сделано:

- добавлен `scripts/evaluate_text_to_sql_lora.py`;
- script поддерживает local PEFT adapter и `--base-only`;
- результаты сохраняются в JSON для последующего сравнения;
- выполнены corrected base-only и LoRA adapter runs.

Важная находка:

- первый eval показал плохое качество не только из-за короткого обучения, но и из-за prompt truncation;
- `max_length=512` с default right truncation мог отрезать вопрос и assistant marker;
- исправлено в train/eval scripts: `tokenizer.truncation_side = "left"`;
- после этого model видит вопрос и генерирует SQL по нужному instruction.

Результаты corrected base-only run:

- examples: `9`;
- valid SQL: `8/9`;
- required tables present: `9/9`;
- normalized exact match: `0/9`;
- average latency: `758ms`.

Результаты corrected 5-step LoRA smoke adapter:

- examples: `9`;
- valid SQL: `9/9`;
- required tables present: `9/9`;
- normalized exact match: `0/9`;
- average latency: `1140ms`.

Вывод:

- training/evaluation pipeline для LoRA рабочий;
- 5-step adapter не является финальной моделью, но уже проходит safety/required-table checks на test split;
- exact-match слишком строгий как единственная метрика, но полезен как regression gate;
- следующий качественный шаг: longer corrected training run, semantic checks и dataset V2 с большим количеством paraphrases, joins и JSONB examples.

## 2026-07-10: M7 LoRA 100-Step Run And VRAM Telemetry

Контекст:

- после smoke adapter нужно проверить, может ли LoRA реально выучить V1 Text-to-SQL patterns;
- отдельно нужно понять фактическое потребление VRAM, потому что model file size в Ollama не равен training memory.

Что сделано:

- добавлен `scripts/lora_memory.py`;
- training script теперь пишет `memory_profile.json` и `memory_peak` в `training_summary.json`;
- evaluation script теперь пишет sidecar `*.memory.json` и `memory_peak` в eval output;
- выполнен corrected 100-step QLoRA run на `Qwen/Qwen2.5-Coder-7B-Instruct`;
- добавлен report `research/TEXT_TO_SQL_LORA_STEPS100_2026_07_10.md`;
- добавлен compact summary `research/text_to_sql_lora_steps100_training_summary.json`.

Почему OOM был реалистичным:

- Ollama artifact `4.7 GB` отражает quantized inference weight file;
- training дополнительно держит activations, gradients, optimizer state, CUDA workspace и PyTorch reserved memory;
- в нашем 100-step run base model после load занимала около `10.5 GB` по `nvidia-smi`;
- training peak был около `11.1 GB`;
- eval peak был около `6.65 GB`.

Training result:

- steps: `100`;
- max_length: `768`;
- lora_r/lora_alpha: `8/16`;
- train runtime: `228.8522s`;
- train loss: `0.1547`;
- epoch: `12.5333`;
- training peak by `nvidia-smi`: `11138 MB`.

Evaluation result:

- base model with `max_length=768`: valid SQL `9/9`, required tables `9/9`, exact match `0/9`, avg latency `758ms`;
- 100-step LoRA adapter: valid SQL `9/9`, required tables `9/9`, exact match `9/9`, avg latency `896ms`;
- adapter eval peak by `nvidia-smi`: `6650 MB`.

Вывод:

- LoRA pipeline now works end-to-end: train, save adapter, load adapter, evaluate, measure VRAM;
- 100-step adapter strongly learns V1 patterns;
- quality result must be treated carefully because V1 is small and test examples are not yet a hard unseen-intent benchmark;
- next dataset should use intent-level split and harder semantic checks before calling model quality strong.

## 2026-07-10: M7 LoRA V2-V4 Iterations

Контекст:

- V1 показал, что LoRA pipeline работает, но example-level split был слишком лёгким;
- цель V2+ — проверить не только memorization, но и unseen intent families.

V2 dataset:

- examples: `165`;
- intents: `33`;
- train/validation/test examples: `105/30/30`;
- split policy: `intent_level_split`;
- base model on V2 test: valid SQL `29/30`, required tables `29/30`, required terms `0/30`, exact match `0/30`.

V2 LoRA:

- steps: `300`;
- train loss: `0.0591`;
- training VRAM peak: `11504 MB`;
- test result: valid SQL `30/30`, required tables `30/30`, required terms `16/30`, exact match `15/30`;
- weak intents: latest evaluation errors, average RAG source score by title, summaries by day.

V3 LoRA:

- added support train intents for latest-error filters, avg score with count/null filters, and `DATE_TRUNC`;
- steps: `350`;
- train loss: `0.0529`;
- training VRAM peak: `11491 MB`;
- test result: valid SQL `30/30`, required tables `30/30`, required terms `25/30`, exact match `25/30`;
- fixed score-by-title and summaries-by-day intents.

V4 LoRA:

- added support intent for full latest-error projection with `LIMIT 20`;
- steps: `350`;
- train loss: `0.0532`;
- training VRAM peak: `11490 MB`;
- test result stayed `25/30` exact match;
- remaining failure changed from missing filter/limit to projection mismatch: model outputs `id` instead of `model`.

Вывод:

- LoRA improves the project-specific Text-to-SQL behavior significantly on intent-level V2/V3/V4 tests;
- current best held-out score is `30/30` valid SQL, `30/30` required tables, `25/30` exact match;
- further blind training is not the right next move;
- next improvement should be V5 dataset/evaluator: projection contrast examples, projection coverage metrics, less brittle `IS NOT NULL` required-term check, and optional adapter continuation training.

## 2026-07-10: M7 LoRA V5 Projection Metrics

Контекст:

- V4 exact match остановился на `25/30`;
- оставшаяся ошибка была не в таблицах и не в safety, а в projection: модель путала `id` и `model`/пропускала `model`;
- нужна отдельная метрика на точный набор output columns, иначе такой дефект теряется среди generic SQL checks.

Что сделано:

- добавлен `scripts/generate_text_to_sql_dataset_v5.py`;
- V5 добавляет `required_projection` в metadata каждого example;
- evaluator теперь извлекает SELECT projection через `sqlglot` и пишет `expected_projection`, `generated_projection`, `projection_exact_match`;
- `required_terms` check исправлен: проверяет raw SQL и normalized SQL, чтобы `IS NOT NULL` не давал false negative после AST-normalization;
- создан report `research/TEXT_TO_SQL_DATASET_V5.md`.

Важная находка:

- первая V5 попытка показала, что сам test intent был недостаточно честным: natural-language request не просил `model`, но expected SQL требовал `model`;
- V5 был скорректирован: held-out latest-error request теперь явно перечисляет нужные columns;
- train support при этом не содержит точной копии held-out test SQL, а учит projection contrast через близкие, но отличающиеся examples.

Baseline на исправленном V5:

- base model: valid SQL `29/30`;
- required tables `29/30`;
- projection exact `17/30`;
- normalized exact `0/30`;
- avg latency `543ms`;
- eval VRAM peak by `nvidia-smi`: `6528 MB`.

V5 LoRA:

- adapter: `models/text_to_sql_lora/qwen2_5_coder_7b_v5_projection_steps400`;
- steps: `400`;
- train examples: `160`;
- validation examples: `30`;
- train loss: `0.0483`;
- training VRAM peak by `nvidia-smi`: `11541 MB`;
- eval result: valid SQL `30/30`, required tables `30/30`, required terms `30/30`, projection exact `30/30`, normalized exact `30/30`;
- eval avg latency: `809ms`;
- eval VRAM peak by `nvidia-smi`: `6650 MB`.

Вывод:

- projection metric was necessary: it caught the exact failure class from V4;
- making required columns explicit in the NL instruction is part of dataset quality, not just model quality;
- V5 is the current best local Text-to-SQL adapter result and is strong enough to move toward Analytics UI integration next.

## 2026-07-11: Enterprise Product Expansion Track

Контекст:

- после M5 ingestion, backend hardening и M7 LoRA Text-to-SQL проект готов перейти от backend-first лаборатории к product/enterprise форме;
- следующий большой фокус: UI, auth/RBAC, model gateway, external providers, workflow automation, tool-use/agents and event-driven ingestion;
- overhead на этом этапе не является главным ограничением: цель — изучить и показать архитектурные паттерны, которые встречаются в реальных product/enterprise системах.

Что оформлено:

- создан план `research/ENTERPRISE_PRODUCT_EXPANSION_PLAN.md`;
- план разбит на stages E0-E7:
  - E0 UI Skeleton;
  - E1 Keycloak, BFF And RBAC;
  - E2 Model Gateway And External Providers;
  - E3 Agents, Function Calling And Tool Use;
  - E4 n8n And Email/Workflow Integration;
  - E5 Kafka And Event-Driven Ingestion;
  - E6 Framework Adapters;
  - E7 Product Hardening.

Решение:

- начинать с E0 UI Skeleton: login mock без Keycloak, buckets, upload, ingestion status, chat, source/evidence panel and model selector;
- после появления видимого product surface заменить mock auth на Keycloak/BFF/RBAC;
- сохранить текущее backend/RAG/LoRA ядро как authoritative service layer, а новые framework/gateway/agent слои подключать через adapters.

Вывод:

- UI skeleton теперь является ближайшим product step;
- enterprise layers should be added incrementally while preserving access boundaries, traceability and evaluation discipline.

## 2026-07-11: E0 UI Skeleton And Bucket API Baseline

Контекст:

- после enterprise expansion plan начат первый product surface: frontend UI skeleton и минимальные backend endpoints для buckets/documents;
- backend уже имел `/chat` и `/rag/chat`, но не имел product API для bucket management, document list/upload/status.

Что сделано:

- добавлен `frontend/` на React + Vite + TypeScript + TailwindCSS;
- frontend разложен по FSD слоям: `app`, `pages`, `widgets`, `features`, `entities`, `shared`;
- добавлены prop-driven UI primitives: `Button`, `Card`, `Badge`, `Select`, `Textarea`, `Modal`;
- собран ChatGPT-like shell: sidebar history, top controls, chat workspace, composer, sources panel, bucket workspace;
- добавлен Zustand store, чтобы каждый chat thread имел собственные messages;
- добавлены backend tables `knowledge_buckets` и `document_records`;
- добавлена Alembic migration `20260711_0002_bucket_document_registry.py`;
- добавлены endpoints:
  - `GET /buckets`;
  - `POST /buckets`;
  - `PATCH /buckets/{bucket_id}`;
  - `GET /buckets/{bucket_id}/documents`;
  - `POST /buckets/{bucket_id}/documents/upload`;
  - `GET /documents/{document_id}/status`;
- добавлен CORS baseline для Vite dev server;
- frontend API layer подключён к buckets/documents endpoints с fallback на mock data.

Проверки:

- frontend: `npm run build` passed;
- frontend: `npm run lint` passed;
- backend compile: `python3 -m py_compile ...` passed;
- backend focused tests через `backend/.venv`: `13 passed`;
- системный `python3 -m pytest` не используется, потому что в системном Python нет `pytest`; рабочее окружение backend - `backend/.venv`.

Ограничения baseline:

- upload endpoint сохраняет файл и document registry/status, но пока не запускает Qdrant indexing;
- baseline upload принимает raw body + `X-File-Name`, чтобы не требовать `python-multipart` в системном Python окружении;
- следующий шаг: связать upload registry с ingestion/chunking/embedding pipeline и убрать fallback mock data из UI.

## 2026-07-11: Frontend Flux/Zustand State Rule

Контекст:

- первый UI skeleton начал с гибридного состояния: часть chat state уже была в Zustand, но workspace/auth/ui flags ещё жили в local `useState`;
- для product-grade frontend нужен явный Flux-style flow: user action -> store/server state mutation -> render.

Решение:

- правило зафиксировано в `AGENTS.md`, `research/ENTERPRISE_PRODUCT_EXPANSION_PLAN.md` и UI plan;
- client/business state хранится в Zustand;
- server state хранится в React Query;
- UI components остаются prop-driven;
- page components должны быть orchestrator/view, а не владельцами domain state.

Что изменено:

- добавлен `entities/workspace/store.ts` для `activeView`, `activeBucketId`, `selectedModelId`, `selectedApproach`;
- добавлен `entities/user/store.ts` для mock/current user actions;
- добавлен `shared/ui/store.ts` для login modal UI state;
- `ChatPage` больше не держит domain state через scattered `useState`, а читает Zustand stores и React Query.

Проверки:

- frontend: `npm run build` passed;
- frontend: `npm run lint` passed;
- backend quick tests: `13 passed`.

## 2026-07-11: E0.1 Document Library And Access Model Decision

Контекст:

- baseline `document_records.bucket_id` сделал документ частью одного bucket;
- для product/enterprise модели этого недостаточно: один документ может быть доступен нескольким bucket, а сам bucket не должен расширять права доступа;
- пользовательские upload-документы должны по умолчанию быть private/owner-only.

Решение:

- ввести `document_assets` как системную библиотеку документов;
- ввести `bucket_documents` как связь bucket/document;
- ввести `document_acl_entries` для явных grant rules;
- использовать `visibility`: `private`, `role`, `tenant`, `team`, `public`;
- на первом шаге реально использовать `private`, `role`, `tenant`, а `team/public` оставить как future-compatible values;
- правило: bucket membership never grants access by itself.

Access baseline:

- user видит документ, если он owner;
- admin видит документы tenant;
- `tenant` visibility доступна всем в tenant;
- `role` visibility доступна пользователям с пересечением roles;
- explicit ACL может дать `read`/`admin`.

Вывод:

- E0.1 должен быть реализован до полноценного RAG через UI, чтобы RAG filters сразу строились на корректной модели доступа;
- текущий `document_records` остаётся legacy baseline, новые product flows должны использовать document library model.

## 2026-07-11: E0.2 Staged Upload And Qdrant Indexing Decision

Контекст:

- простой upload в bucket сразу создаёт persistent document, что неудобно для production UX;
- пользователь может случайно выбрать файл, закрыть модалку или передумать;
- RAG не может отвечать по uploaded file, пока файл не прошёл loader/chunking/embedding/upsert в Qdrant.

Решение:

- добавить staged upload flow: файл сначала попадает во временную область и становится draft;
- сохранить bucket changes через явный commit action;
- на commit создавать `document_assets`, `bucket_documents` и `document_indexing_jobs`;
- индексировать committed documents сразу in-process baseline worker'ом, но через job boundary;
- Kafka оставить следующим hardening step: `document_indexing_jobs` позже можно заменить/дополнить event-driven worker.

Важный инвариант:

- PostgreSQL хранит registry/status/access;
- filesystem хранит bytes;
- Qdrant хранит searchable chunks для RAG;
- наличие файла в PostgreSQL ещё не означает, что RAG может по нему отвечать.

## 2026-07-12: E0.2 Staged Upload And Qdrant Indexing Baseline

Контекст:

- после E0.1 document library потребовалось довести upload UX до production-like поведения;
- важный product flow: файл из чата должен попадать в личную библиотеку и быть доступным для добавления в bucket, но не должен автоматически привязываться к последнему открытому bucket;
- bucket membership и global document availability должны иметь разные статусы индексации.

Что сделано:

- добавлены `staged_document_uploads` и `document_indexing_jobs`;
- добавлен staged upload API: `POST /documents/stage`, `DELETE /documents/stage/{upload_id}`;
- добавлен явный commit API для bucket modal: `POST /buckets/{bucket_id}/documents/-/commit`;
- добавлен personal commit API для chat attachments: `POST /documents/-/commit-personal`;
- добавлен `DocumentIndexingService`, который переиспользует текущий ingestion path: `load_raw_documents` -> `chunk_documents` -> Ollama embeddings -> Qdrant upsert;
- indexing одного uploaded file изолирован через временную папку, чтобы соседние файлы в `uploads` не могли уронить текущую job;
- global `DocumentAsset.status` отделён от bucket-specific `BucketDocument.indexing_status`;
- успешная bucket-specific индексация может перевести global document из `index_failed` в `indexed`, но провал bucket-specific job не откатывает global статус;
- frontend bucket modal получила draft/save flow, отдельные скроллы для блоков `В этом bucket` и `Доступные документы`, счётчики документов и sticky header/footer;
- chat attachments теперь отображаются в чате и проходят через personal commit без автоматической привязки к bucket.

Проверки:

- backend focused tests: `backend/tests/test_document_indexing_service.py` и `backend/tests/test_bucket_router.py` passed;
- full backend suite: `81 passed`;
- frontend build/lint были прогнаны пользователем после локальной настройки Node/npm;
- manual UI smoke подтвердил staged upload, chat upload, добавление/удаление документов из bucket и разделение global/bucket статусов.

Вывод:

- E0.2 стал первым production-like upload/indexing baseline;
- Kafka пока не нужен, но `document_indexing_jobs` уже задаёт правильную границу для будущего async/event-driven worker;
- следующий этап перед Keycloak: подключить основной chat UI к реальному `/rag/chat`, чтобы auth/RBAC защищали уже настоящий chat contract, а не mock flow.

## 2026-07-12: E0.3 Chat RAG Integration Baseline

Контекст:

- UI chat всё ещё возвращал mock response, хотя backend `/rag/chat` уже умел отвечать через RAG;
- перед Keycloak/RBAC важно зафиксировать настоящий chat contract: какие поля frontend отправляет, какие sources отображает и где проходит граница доступа.

Что сделано:

- добавлен typed frontend API client `entities/chat/api.ts` для `/rag/chat`;
- Zustand chat store разделён на явные actions: user message, assistant message, thread session id и thread context;
- mock assistant response удалён из chat store;
- `ChatPage.handleSendMessage` теперь вызывает backend `/rag/chat`;
- в request передаются `message`, `model`, `tenant_id`, `bucket_ids` или `document_ids`, а также mock user headers;
- `ChatWorkspace` показывает loading state во время генерации и использует real sources из assistant response;
- ошибки backend отображаются как assistant error message, чтобы пользователь видел проблему в контексте чата.

Важное ограничение:

- текущий Qdrant filter использует `bucket_ids` и `document_ids` как сужающие условия вместе;
- поэтому E0.3 baseline применяет правило: если есть indexed chat attachments, отправлять explicit `document_ids` без `bucket_ids`; если attachments нет, использовать выбранный bucket;
- полноценное смешивание bucket context + personal document context лучше сделать отдельным backend шагом через OR/filter groups или multi-search merge.

Проверки:

- frontend: `npm run lint` passed;
- frontend: `npm run build` passed;
- backend focused tests: `11 passed`;
- backend full suite: `81 passed`;
- IDE diagnostics по изменённым frontend файлам: no linter errors.

Вывод:

- E0.3 закрывает главный product gap между UI и RAG backend;
- следующий архитектурный шаг перед Keycloak: решить, нужен ли backend OR-context для одновременного bucket + personal attachments, или это станет частью будущего tool/context router.

## 2026-07-12: E0.3 Chat History Persistence Baseline

Контекст:

- после подключения `/rag/chat` история чатов всё ещё жила в Zustand и терялась при перезагрузке frontend;
- backend уже имел базовые `chat_sessions`/`chat_messages`, но не было product endpoints для UI и явной привязки к mock user/tenant.

Что сделано:

- `chat_sessions` расширены полями `tenant_id`, `owner_user_id`, `active_bucket_id`, `model_id`, `approach`, `metadata_json`;
- добавлена Alembic migration `20260712_0006_chat_session_context.py`;
- добавлены endpoints:
  - `GET /chat/sessions`;
  - `POST /chat/sessions`;
  - `GET /chat/sessions/{session_id}/messages`;
- `/chat` и `/rag/chat` сохраняют exchange с tenant/user metadata;
- `/rag/chat` сохраняет sources в message metadata, чтобы frontend мог восстановить панель источников после reload;
- frontend добавил typed chat history API и загружает sessions/messages через React Query;
- кнопка `Новый чат` создаёт backend session, а не только local Zustand thread.

Ограничения baseline:

- удаление/переименование чатов пока не реализованы;
- старые sessions без `tenant_id` не будут видны в новом user-scoped списке, если их не мигрировать отдельным data backfill;
- attachments в исторических сообщениях пока не восстанавливаются как вложения, только как обычные saved messages/sources.

Проверки:

- frontend: `npm run lint` passed;
- frontend: `npm run build` passed;
- backend focused tests: `31 passed`;
- backend full suite: `86 passed`;
- IDE diagnostics: no linter errors.

## 2026-07-12: E0.3 Chat Context Scope Refinement

Контекст:

- manual smoke показал, что пользовательская фраза `по всем доступным документам` не должна зависеть от выбранного bucket;
- если chat session уже сохранена, выбор bucket/model/approach должен восстанавливаться вместе с историей чата.

Что изменено:

- добавлен `PATCH /chat/sessions/{session_id}` для сохранения dropdown state;
- frontend сохраняет `active_bucket_id`, `model_id`, `approach` при изменении dropdown;
- при выборе chat session frontend восстанавливает dropdown state из backend session;
- `/rag/chat` принимает и сохраняет `approach`;
- если выбран `Без bucket` или вопрос явно просит `все доступные документы`, frontend передаёт indexed accessible `document_ids` вместо bucket scope.

Вывод:

- chat scope стал явным: `bucket_ids` для выбранного bucket, `document_ids` для all-accessible/document-library поиска;
- это временно реализовано на frontend через already-authorized `documents/available`, а после Keycloak/RBAC стоит перенести scope resolution в backend service.

## 2026-07-12: E0.3 Filename-Aware Retrieval Fix

Контекст:

- manual smoke с `AGENTS.md` показал, что документ был `indexed` и лежал в Qdrant, но вопрос по имени файла возвращал пустой контекст;
- причина: embedding по фразе `о чем написано в файле AGENTS.md` давал лучший chunk около `0.59`, а default threshold `0.68` отсеивал все chunks;
- имя файла хранится в metadata, но semantic vector search сам по себе не обязан находить файл по имени.

Что изменено:

- frontend теперь распознаёт явное имя файла в вопросе и передаёт matching indexed `document_ids`;
- matching учитывает имя файла, stem и title без регистра/пробелов/пунктуации;
- backend снижает score threshold до `0.45`, если задан узкий document scope (`1-3` document/source path filters) и пользователь не передал threshold явно;
- широкий режим `все доступные документы` не получает такое снижение автоматически, чтобы не тащить слишком много мусорного контекста.

Вывод:

- вопрос по конкретному файлу должен идти через exact document scope, а не только через embedding similarity;
- после Keycloak/RBAC стоит перенести filename/document scope resolution из frontend в backend, чтобы UI не владел access-sensitive логикой.

## 2026-07-12: E0.3 UI Context Versus Retrieval Scope

Контекст:

- manual smoke показал, что после ответа dropdown context сбрасывался в `Без bucket`;
- причина: retrieval scope (`bucket_ids=[]`, `document_ids=[...]`) использовался как UI session context и затирал `chat_sessions.active_bucket_id`;
- второй симптом: `AGENTS.md` попадал в retrieved chunk, но prompt header показывал только заголовок `AI Development Rules...`, поэтому модель не видела связь chunk с файлом `AGENTS.md`.

Что изменено:

- `/rag/chat` получил отдельное поле `active_bucket_id`;
- frontend отправляет `active_bucket_id` отдельно от `bucket_ids/document_ids`;
- `ChatHistoryService` обновляет `chat_sessions.active_bucket_id` только из UI context, а не из retrieval scope;
- RAG prompt source header теперь включает `file=<document_file_name>`.

Вывод:

- UI context, retrieval filters и evidence metadata должны быть отдельными слоями;
- нельзя восстанавливать состояние dropdown'ов из retrieval filters, потому что exact document search и all-doc search могут легитимно использовать `bucket_ids=[]`.

## 2026-07-12: E0.3 Image-Only Upload Indexing Fallback

Контекст:

- manual upload фото дерева через chat/bucket уходил в `index_failed`;
- причина: baseline image loader для `png/jpg/jpeg` сначала делает OCR, а фото без текста не создаёт `RawDocument`;
- без `RawDocument` chunking возвращал пустой список, и `DocumentIndexingService` падал с `No chunks produced for uploaded document.`

Что изменено:

- `DocumentIndexingService` получил image-only fallback через `image_digest_service`;
- если OCR/обычный loader не дали документов для `png/jpg/jpeg`, сервис строит `image_digest` через vision model;
- fallback сохраняет исходные `tenant_id`, `bucket_id`, `document_id`, `source_path`, `document_file_name`;
- добавлены unit tests на image digest fallback и supported image source types.

Ограничения:

- fallback зависит от доступности `IMAGE_VISION_MODEL` в Ollama;
- если vision model недоступна, документ всё ещё может перейти в `index_failed`, но причина будет уже инфраструктурная, а не пустой OCR.

Проверки:

- backend focused tests: `backend/tests/test_document_indexing_service.py` passed;
- backend full suite: `92 passed`;
- frontend lint/build: passed.

## 2026-07-12: E0.3 Chat Attachment Image Context

Контекст:

- после загрузки изображения через chat пользователь сразу спросил `что изображено на картинке?`;
- ответ ушёл в старые текстовые документы, потому что `Без bucket` сначала превращался в all-accessible `document_ids`, а attachment context проверялся позже;
- после ответа локальное attachment-сообщение пропадало, потому что frontend перезагружал backend chat history, где attachment message пока не сохраняется.

Что изменено:

- приоритет chat context стал: explicit filename -> indexed attachments -> all available/no bucket -> selected bucket;
- backend `QueryRouter` распознаёт image intent (`картинка`, `изображение`, `фото`, `image`, `picture`);
- для image intent выбираются `image_digest` и `image_ocr`, а required source type включает `image_digest`;
- frontend merge history теперь сохраняет локальные attachment messages при загрузке server messages.

Вывод:

- attachment context должен быть сильнее глобального `Без bucket`, потому пользователь ожидает ответ по только что прикреплённому файлу;
- persistence attachment messages стоит сделать отдельным backend шагом, чтобы после полного reload они восстанавливались не только из локального state.

## 2026-07-12: E0.3 Uploaded Document Deduplication

Контекст:

- после нескольких загрузок одного и того же `images.jpeg` через chat personal upload в доступных документах появилось много одинаковых файлов;
- диагностика PostgreSQL показала несколько `document_assets` с одинаковым `file_name`, `owner_user_id`, `size_bytes` и разными UUID;
- часть старых дублей была `index_failed`, часть стала `indexed` после image digest fallback.

Причина:

- staged upload всегда создавал новый `DocumentAsset`;
- у staged upload/document asset не было `content_sha256`, поэтому backend не мог понять, что это тот же самый файл;
- `/documents/available` честно возвращал все доступные assets.

Что изменено:

- staged upload и raw upload сохраняют `content_sha256` в `metadata_json`;
- commit personal/bucket upload ищет существующий document asset того же tenant/user/file/hash/size и переиспользует его;
- если existing document добавляется в bucket, создаётся только `bucket_documents` link, а не новый asset;
- `/documents/available` дедуплицирует видимые документы: для старых записей без hash используется fallback key `owner + file_name + size_bytes`, предпочитая `indexed` документ.

Ограничение:

- старые дубли физически остаются в БД/файловой системе, но больше не должны размножаться и не должны отображаться пачкой в available list;
- отдельный cleanup/backfill можно сделать позже, когда появится admin maintenance endpoint.

## 2026-07-12: E0.3 Personal Document Delete Guardrail

Контекст:

- после dedup появилась необходимость удалять личные документы из доступной библиотеки;
- важно не смешивать `убрать из bucket` и `удалить файл полностью`.

Что изменено:

- добавлен backend endpoint `DELETE /documents/{document_id}`;
- удаление разрешено только пользователю, который может управлять документом;
- для обычного пользователя baseline дополнительно ограничивает удаление личными `private` документами;
- если документ ещё используется в одном или нескольких bucket, backend возвращает `409 document_in_use` со списком bucket names;
- frontend показывает кнопку `Удалить` только в блоке `Доступные документы`, только для личных private документов;
- перед удалением показывается confirmation modal;
- если документ используется в bucket, modal показывает сообщение с именами bucket.

Вывод:

- `Убрать` в bucket modal означает unlink из текущего bucket;
- `Удалить` в available documents означает delete личного `DocumentAsset`, но только если нет активных bucket links;
- это защищает shared/admin documents от случайного удаления обычными пользователями.

## 2026-07-14: E0.3 Polish — Retry Indexing, Chat/Bucket CRUD, Compact Answers

Контекст:

- после document delete оставался polish-хвост E0.3 перед Keycloak;
- нужны retry для `index_failed`, rename/delete чатов, edit/delete buckets и более компактные RAG-ответы.

Что изменено:

1. Retry indexing
- endpoint `POST /documents/{document_id}/retry-indexing` (+ optional `bucket_id`);
- создаёт новый `DocumentIndexingJob` с `source=retry_indexing`;
- UI кнопка «Повторить» для `index_failed` в bucket и в available documents.

2. Chat CRUD
- `DELETE /chat/sessions/{session_id}` удаляет session и messages (CASCADE);
- rename через существующий `PATCH` + UI modal в sidebar;
- delete с confirmation; если чатов не осталось — создаётся новый.

3. Bucket CRUD
- `DELETE /buckets/{bucket_id}` удаляет bucket; `BucketDocument` links cascade-delete;
- `DocumentAsset` остаются в available documents (unlink, не delete файлов);
- edit modal для name/description; delete modal с предупреждением про сохранение документов.

4. Compact answers
- RAG prompt просит краткие grounded-ответы (3–6 предложений / короткий список);
- меньше эссе и повторений; источники ограничены до 1–3 реально использованных.

Проверки:

- backend focused + full suite green;
- frontend `lint` + `build` green.

Future hardening:

- Qdrant cleanup при retry/delete document/bucket;
- owner checks для bucket delete после Keycloak/RBAC;
- optional UI toggle «Краткий / подробный ответ».

## 2026-07-14: E0.3 Bucket Context Regression Fix

Контекст:

- при выбранном bucket с `diagramms.xlsx` вопрос `Что изображено на диаграмме в бакете?` возвращал no-context answer;
- вопрос `Какие файлы есть в бакете?` тоже пытался отвечать через semantic retrieval, хотя это metadata/inventory-вопрос.

Причины:

- frontend мог приоритизировать indexed chat attachments выше явно выбранного bucket;
- backend Excel/chart supplement считал узким scope только `document_ids/source_paths`, но не `bucket_ids`;
- `/rag/chat` не разворачивал выбранный bucket в список document IDs из БД, поэтому retrieval зависел от того, как именно chunks были записаны в Qdrant;
- inventory-вопросы по bucket не должны зависеть от embedding similarity.

Что изменено:

- если пользователь явно спрашивает `в bucket/бакете/выбранном/текущем`, frontend отправляет выбранный bucket scope раньше attachments;
- `bucket_ids` теперь считается валидным narrow retrieval scope для RAG supplements и lowered threshold;
- `/rag/chat` разворачивает выбранные bucket IDs в indexed document IDs через `BucketService.list_documents`;
- для вопроса `какие файлы есть в бакете` backend отвечает детерминированно по metadata из БД;
- добавлены regression tests для bucket inventory и bucket-scoped supplement rules.

Проверки:

- `backend/.venv/bin/python -m pytest -q` -> 102 passed;
- frontend `npm run lint && npm run build` -> green.

## 2026-09-24: Таблица на картинке, слои evidence

Контекст:

- скрин «Таблица 3 – Смета покупки материалов» отвечал не по столбцам;
- большой чат-моделью это не лечится, если в контексте кривой OCR или вообще другой файл.

Что показали слои на `data/raw/scanned_fixtures/smeta-materials-table.png`:

- OCR (Tesseract): столбцы склеены, итог `4825` без десятичной точки. Этот слой врёт про ячейки. Маркер `4825` не ослабляли.
- Сетка PIL: 0 crops. Детектор не сработал, это не false positive. Сетку не чинили.
- Старый digest (`gemma4:12b`, промпт «3–8 предложений»): итог верный, ячеек нет.
- Новый digest: одна markdown-таблица, «Лента широкая» 5,5 и 49,5, итог 482,5. Default остаётся `gemma4:12b`.

Что изменено:

- upload PNG/JPG/JPEG пишет OCR и digest вместе, даже если Tesseract что-то прочитал. Office upload digest встроенных картинок не трогали.
- промпт digest: таблица — одна компактная markdown-таблица; фото и график без таблицы остаются в 3–8 предложениях.
- `_looks_like_targeted_image_reanalysis` больше не считает «материалов» визуальным признаком «материал». Явный `source_paths` не даёт live vision подменить pin другими картинками бакета.

Проверки:

- первый eval `5d063b35-977b-42c7-b52e-d479fce6a822` напечатал `ok=2`, но `required_source_types_present=false`. В источники попали `image_targeted_digest` загрузок `avto.jpg` и `таблица в картинке.png`. Числа 482,5 / 5,5 / 49,5 пришли из live vision копии скрина, не из фикстурных чанков. HTTP-ok здесь не качество.
- фикстура не была в `document_assets`, поэтому ACL `allowed_source_paths` её не пускал. После точечного upsert в Qdrant помог `sync_seed_document_registry` (`created_docs=1`).
- второй eval `89237d20-7f02-49d6-acab-3e52f8679e75`, `qwen3.5:9b`: оба сценария, sources=`image_digest` и `image_ocr` этой фикстуры, digest чуть выше по score, все quality flags true, ответы 482,5 и 5,5/49,5. Модель не скопировала OCR `4825`.
- pin на один файл: оба чанка помещаются в top-k. Это проверка внимания, не ranking в густом бакете. Lexical supplement не добавляли.
- one-off digest `tablet.png` на новом промпте сохраняет `1 416 960` и «конференц». Живой `image_digest_ingestion` не перегоняли: в Qdrant у этой картинки ещё старый digest. `--recreate` не делали.

Вывод:

- ломался не «глупый» `qwen3.5:9b`. Сначала ложный маршрут live vision, затем отсутствие фикстуры в ACL. Когда в контексте оказались оба слоя фикстуры, 9b взял digest.
- PaddleOCR по-прежнему не default: у этой сметы сетка просто не сработала, а столбцы вытащил vision digest.

Future hardening:

- ranking digest против кривого OCR, когда в бакете много чанков и `source_paths` не задан;
- переиндексация старых image digest после смены промпта;
- upload digest для встроенных картинок DOCX/XLSX.

## 2026-09-24: Липкий файл в чате

Контекст:

- в одном чате были резюме и картинка с таймингом. Вопрос без имени файла собирал все вложения, и агент отвечал по резюме;
- режим был Agent, `qwen3.5:9b`, подход hybrid, контекст «Без bucket».

Правило этого шага:

- активный файл — последний загруженный, и он держится на следующие вопросы;
- имя файла в вопросе переключает активный файл и дальше держится уже он;
- слова темы («смета», «advanced») сами по себе файл не переключают;
- вопрос про список файлов и «по всем документам» область не сужает;
- `rag_search` и `analyze_image` не могут выйти за `document_ids` этого хода.
- пока активен файл, `text_to_sql` и `execute_readonly_sql` не попадают в список tools и отклоняются исполнителем (`sql_blocked_by_active_file`). Иначе вопрос про результат в картинке уходит в аналитическую схему `results`.

Проверки: `tests/test_sticky_document_scope.py`. Переход к старому файлу по памяти диалога, если факта нет в активном, остаётся следующим шагом.

## 2026-09-24: Цепочка правок от сметы на картинке до липкого файла

Один чат, режим Agent, `qwen3.5:9b`, подход hybrid, контекст «Без bucket», пользователь Analyst. Ниже слои по порядку. Модель на этих шагах не была причиной.

1. Смета на картинке. Tesseract склеил столбцы и записал итог как `4825`. Сетка PIL дала 0 crops, её не меняли. Старый digest описывал итог прозой без ячеек. Починка: промпт digest пишет одну компактную markdown-таблицу; upload PNG/JPG/JPEG кладёт OCR и digest рядом. Eval `89237d20-7f02-49d6-acab-3e52f8679e75`: оба слоя фикстуры в контексте, ответ 482,5 и «Лента широкая» 5,5 / 49,5. Подробности в записи «Таблица на картинке».

2. Ложный зелёный eval `5d063b35-977b-42c7-b52e-d479fce6a822`. HTTP был `ok`, но `required_source_types_present=false`. Маркер «материал» срабатывал внутри «материалов», live vision брал чужие загрузки, цифры совпали со сметой случайно. Починка: «материалов» больше не визуальный признак; явный `source_paths` не подменяется другими картинками; фикстура зарегистрирована через `sync_seed_document_registry`.

3. Несколько файлов в одном чате. Вопрос без имени искал все вложения: резюме отвечало про картинку с таймингом, смета попадала в пересказ резюме. Починка: активный файл — последний загруженный, держится на следующие вопросы; имя файла в тексте переключает его. Слова темы («смета», `advanced`) файл не меняют.

4. Агент показывал JSON вместо поиска. Ответ `{"rag_search":{"query":"..."}}` не совпадал с конвертом `tool_calls`, поиск не запускался, в чат попадал сырой JSON. Починка: короткая форма известного инструмента исполняется как вызов. `tests/test_tools_foundation.py`.

5. Картинка с таймингом уходила в SQL. Analyst может вызывать `text_to_sql`, и вопрос про «результат» получал «таблица results не найдена в схеме аналитики». Починка: пока активен файл, `text_to_sql` и `execute_readonly_sql` скрыты из списка tools и отклоняются (`sql_blocked_by_active_file`).

Живой прогон после шагов 3 и 5:

- картинка с таймингом, вопрос про самый медленный `advanced` → 121.3 с, 22:03:30 и 22:08:08;
- после загрузки сметы «длина узкой ленты» → 9 метров, строка 4 файла `таблица в картинке.png`;
- следующий вопрос про самый быстрый `advanced` остался на смете и сказал, что данных о скорости там нет.

Дальше по тем же трём дырам:

- «что ты видишь» про PDF: `analyze_image` говорит, что это не изображение, и просит сразу прочитать файл через `rag_search`. Для png/jpg vision остаётся;
- стек работодателя: хвост предыдущей страницы в начало следующей забивал окно `rag_search` в 800 символов, и строка технологий до модели не доходила. Заменено нарезкой HeadHunter при индексации, см. запись «Резюме HeadHunter: блок места работы». Уже проиндексированное резюме нужно загрузить заново;
- если факта нет в активном файле, агент может вызвать `rag_search` с `document_id` другого файла этого чата (`chat_document_ids`). Файлы вне чата по-прежнему закрыты.

Что по-прежнему не трогаем: таймаут BFF 30 с, ranking digest в густом бакете, переиндексация старых digest, digest встроенных картинок DOCX/XLSX, PaddleOCR. Живая проверка стека работодателя прошла, см. запись «Резюме HeadHunter: блок места работы». Доступы после неё не начинали.

## 2026-09-24: Резюме HeadHunter: блок места работы

Контекст:

- Agent, `qwen3.5:9b`, файл `резюме.pdf`. Вопросы про стек «АО "БАРС Групп"» и «ООО "ИН РЕВ"» отвечали чужими технологиями: Vue, MobX, Jest, Docker, PHP, SonarQube.
- Золото в файле. «БАРС», июль 2022 — июнь 2023: React, Redux, TypeScript, Flutter, react-hook-form, AntD UI. «ИН РЕВ», июнь 2023 — май 2025: React, React Native, Electron JS, Redux, electron-store, TypeScript, react-hook-form, Chart.js, Tailwind CSS, Material UI. Общий список «Навыки» и «Обо мне» шире и не является стеком одной компании.

Наблюдение:

- Страница PDF резала место работы. У «БАРС» название компании стоит внизу листа, строка технологий — на следующем. Хвост предыдущей страницы на 700 символов клался в начало следующего куска и почти целиком занимал выдержку `rag_search` в 800 символов. Модель видела заголовок «БАРС» и не видела Flutter и AntD UI.
- У «ИН РЕВ» строка технологий на той же странице, внутри этих 800 символов. Модель её видела и всё равно дописывала Vue, MobX, Jest и Docker из «Навыков» и «Обо мне». Правило в промпте этот добор не удержало: слово «технологии» сильнее тянет общий список навыков.
- Повторный вопрос шёл по старым точкам. В Qdrant оставались 12 кусков `page 1`…`page 7` от индексации в 05:01, без метки `resume_section`. Новая загрузка того же файла узнаётся по имени, размеру и хешу и не запускает индексацию заново. Старые id при дозаписи тоже не удаляются.
- После сброса хеша новая загрузка в 07:27 получила `index_failed`. Блок «4 организации» на 5663 символа не влез в контекст `nomic-embed-text` (2048 токена), Ollama вернул 500 на `/api/embeddings`. «БАРС» (1999 символов) и «ИН РЕВ» (1738) эмбеддились.

Решение:

- При индексации PDF с двумя и более диапазонами «месяц год — месяц год» режется на блоки мест работы. Блок продолжается на следующую страницу до следующего диапазона. «Навыки» и «Обо мне» — отдельные куски с `resume_section`. Обычный PDF остаётся постраничным, без хвоста предыдущей страницы.
- Если вопрос называет организацию, в контекст остаётся только её блок `employment`. Навыки и другие места работы отсекаются до модели.
- Выдержка такого блока в `rag_search` до 8000 символов, не 800.
- Кусок для эмбеддинга не длиннее 2200 символов. У длинного места работы строка технологий повторяется на каждом куске. «ИН РЕВ» и «БАРС» остаются одним куском.
- Универсальный разрез «модель сама делит любой файл» не делали. Это отдельный этап индексации, не обучение.

Вывод:

- Добор из того же блока места работы нормален. В живом ответе про «БАРС» модель добавила код-ревью, тестирование и связь с бэкендом: это текст того же куска, не выдумка и не чужой работодатель.
- Живой Agent, `qwen3.5:9b`, около 07:40, документ `5e8ccce8-340f-4734-b653-4f460318f852`, 14 точек. «БАРС»: React, Redux, TypeScript, Flutter, react-hook-form, AntD UI. «ИН РЕВ»: React, React Native, Electron JS, Redux, electron-store, TypeScript, react-hook-form, Chart.js, Tailwind CSS, Material UI. Vue, MobX, Jest, Docker и PHP в эти ответы не попали.
- Тесты: `tests/test_hh_resume_sections.py`. Уже проиндексированный файл сам не переложится: старые точки надо удалить, а повторная загрузка того же хеша без сброса записи индексацию не запустит.

## 2026-09-24: Grafana TaskFlow Overview — накопление, не скорость

Контекст:
- После `docker compose --profile observability up -d` дашборд был весь в No data. Scrape `taskflow-api-host` при этом был up, счётчики HTTP/RAG/indexing уже ненулевые.

Наблюдение:
- Панели считали `rate(...[5m])`. Запросы прошли до старта Prometheus, в окне прирост нулевой, `histogram_quantile` от нулевой скорости даёт пустоту, Grafana пишет No data.

Решение:
- **TaskFlow Overview** показывает накопленные счётчики по времени и p95 с момента старта процесса. Сверху четыре числа: HTTP, RAG, Agent, indexing. Скорость за 5 минут убрана.

Вывод:
- Линия обнуляется вместе с процессом uvicorn. Панели Agent остаются пустыми, пока в этом процессе не было agent-запроса: нулевой счётчик без меток `outcome` / `agent_runtime` в разрез по ним не попадает.
- Живая проверка 2026-09-24 около 09:00, Last 1 hour: HTTP 129, RAG 2, Agent 0, indexing 2. Линии HTTP и p95 видны с момента старта сбора, не пустой дашборд.

## 2026-09-24: Доступы к файлам в общем бакете

Контекст:
- После резюме проверили уже существующих пользователей Keycloak, без новых учёток и без отдельных прав на бакет. Тенант `local_demo`, `admin@local`, `analyst@local`, `viewer@local`.

Наблюдение:
- Бакеты видны всем учёткам тенанта. Состав файлов внутри разный. Не-админ видит свои файлы, чужие с `visibility=tenant` и role-файлы, если его роль в списке. Чужой `private` скрыт. `admin@local` видит все документы тенанта, включая чужие private.
- Без входа кнопка «База знаний» открывала экран бакетов и падала на пустом пользователе. Кнопка **Observability** у админа открывает Grafana `http://localhost:3000`; пока контейнер не запущен, браузер показывает `ERR_CONNECTION_REFUSED`.

Решение:
- «База знаний» недоступна, пока нет сессии. Подсказка: «Войдите, чтобы открыть базу знаний». Если сессия пропала на этом экране, интерфейс возвращается в чат.
- Новых ролей и per-bucket ACL не добавляли: текущий `access_policy` эту проверку закрывает.

Вывод:
- Общий бакет и разный список файлов — ожидаемая модель, не дыра. Изоляция `bucket_alpha` / `bucket_beta` по-прежнему про запрос, а не про запрет открыть бакет.
