# RAG Evaluation Checklist

Этот checklist нужен для ручной проверки retrieval policy, prompt-following и поведения моделей после изменений в RAG pipeline.

## Как Прогонять

1. Перезапустить backend после изменений.
2. Прогнать один и тот же запрос на `gemma3:12b` и `qwen2.5:14b`.
3. Сохранять компактный JSON:

```bash
jq '{model,response,latency_ms,score_threshold,source_types,query_hints,context_policy,retrieval,sources:[.sources[] | {score,title,source_type,feature}]}'
```

4. Отмечать не только качество ответа, но и то, какие policy layers сработали:

- `score_threshold`;
- `source_types`;
- `query_hints`;
- `context_policy`;
- `retrieval.candidate_k`;
- `retrieval.final_top_k`;
- `diversity`.

## Автоматизированный Прогон

Backend script `scripts.run_rag_evaluation` прогоняет сценарии из этого checklist через реальный `/rag/chat` API и сохраняет результаты в PostgreSQL:

```bash
cd /home/santera/Projects/backend
source .venv/bin/activate
python -m scripts.run_rag_evaluation --models gemma3:12b --limit-scenarios 1 --top-k 3
```

Для полного сравнения можно передать несколько моделей:

```bash
python -m scripts.run_rag_evaluation \
  --models qwen2.5:7b-instruct-q8_0 qwen2.5:14b gemma3:12b \
  --top-k 5 \
  --notes "Full checklist run"
```

Перед multi-model regression после E1 ACL: если у всех моделей `source_count=0` на известных fixtures — сначала `ingest_seed_data.py --recreate` (при необходимости) и **обязательно** `scripts/sync_seed_document_registry.py`. Иначе сравнивается пустой retrieval, не качество моделей.

Валидные post-E3.4 / pre-E4 runs (2026-07-14):

- Stage A: `415f57a8-4e1c-4009-9ddd-6c0bc6994c26` (vs baseline `d3ac1bb1…`)
- Stage B: `baebac6d-48a5-43d9-ab62-c0d0c0e6804b` (vs baseline `58e4bf90…`) — 15/15 pass
- Stage C: `6806655b-64fb-40c4-a13e-6a3655e48cf8` on `qwen3:14b` (vs baseline `2ecdcd0b…` on `qwen3.5:9b`)
- document-only three-model: `64e85eda-67d5-4ee8-8298-d5757e54c5cb`

`failed_flags` на document edge cases часто = хрупкий marker / неполнота формулировки, не обязательно фактическая ошибка.

E4.1 smoke (интеграции): после `POST /integrations/ingest` + `sync-external-db` Agent должен видеть fixture `external_integrations_brief.txt` (RAG) и SQL по `external_support_tickets` / `external_customers`. Это не checklist regression, а integration smoke — см. `backend/README.md` § E4.1.

E5.1 smoke (Kafka indexing): при `KAFKA_ENABLED=true` + worker upload/commit должен дать `indexing.requested` в логах worker и `indexed` в UI; multimodal (image) тоже через тот же path. Не checklist regression — см. `backend/README.md` § E5.1.

Важно: автоматические `quality_flags` являются быстрыми эвристиками, а не заменой ручной оценки. Они помогают найти очевидные регрессии: пустой ответ, неправильный router intent, отсутствие expected source type или нарушение простого negative constraint.

E2.1 (2026-09-16): `--suite sales-gold` на коротком корпусе закрыт. Ollama `3abc0b52-dc12-47d4-bfa4-44fdc8a090a5` 4/4; Gemini `073408bd-cc41-45bf-a43c-05a65f49ec6e` 4/4. Жирный корпус: Ollama gold `a6c47b20-2947-4f90-b003-168933017303` 4/4; catalog `ff6c4f43-f234-4275-96d2-e7d05092953f` 10/10; Gemini `e7af95dc-ace4-486c-8332-fa30f3beef40` 4/4. Geo-skip / 429 free-tier 20/day → `external_provider_unavailable` / `rate_limited`. OpenRouter live gold не гоняли.

## Sales Gold (E2.1 C)

Прогон только через `/rag/chat` + `SalesComposer`, не agent. Канонический `deal_code` в промпте.

1. `sales_gold_nw104_amount` — карточка 1250000 vs договор 1180000, оба числа, mismatch и слой без требования слов SQL/RAG.
2. `sales_gold_au207_dates` — 2026-11-01 vs 2026-12-15 (допустимы «1 ноября» / «15 декабря»).
3. `sales_gold_nw110_draft` — в карточке signed, письмо черновик, не утверждать отправку.
4. `sales_gold_northwind_noleak` — в ответе нет 777000 / au-201; карточка Aurora не в sources/SQL isolation.

Каталог: `--suite sales-catalog` (парафраз, aligned nw-101, draft, in-scope rebate, unknown code).

Корпус после 2026-09-16: 22 markdown. Live на жирных файлах: Ollama gold `a6c47b20-…` 4/4, catalog `ff6c4f43-…` 10/10, Gemini gold `e7af95dc-…` 4/4. Ловушка au-207 закрыта closing reminder слоя `deal_card`, не ослаблением дат. Не принимать bare «ноябрь» как `2026-11-01`.

## Базовые Критерии

- `groundedness`: ответ не выдумывает факты вне context.
- `intent_fit`: retrieval strategy соответствует типу вопроса.
- `negative_instruction_following`: модель соблюдает ограничения вроде "без метрик".
- `source_diversity`: prompt не забит однотипными chunks.
- `persona_fit`: ответ полезен Product Owner.
- `model_delta`: понятна разница поведения `gemma3:12b` и `qwen2.5:14b`.

## Test 1: Metric Intent

Запрос:

```text
Какие метрики по notifications изменились у enterprise-клиентов?
```

Ожидания:

- `query_hints.metric_intent=true`;
- `query_hints.applied_hints` содержит `metric_source_types` и `metric_score_threshold`, если параметры не переданы вручную;
- `score_threshold=0.60`;
- среди sources есть `metric_row`;
- ответ использует `notification_delivery_delay` и не выдумывает другие метрики.

## Test 2: Negative Metric Intent

Запрос:

```text
Какие проблемы с notifications важны для enterprise-клиентов, без метрик?
```

Ожидания:

- `query_hints.metric_negative_marker=true`;
- `query_hints.metric_intent=false`;
- `query_hints.applied_hints=[]`;
- `score_threshold=0.68`;
- `context_policy.numeric_line_sanitization=true`;
- ответ не упоминает проценты, ticket counters, adoption и numeric KPI;
- ответ сохраняет качественный impact: пропуск срочных изменений, потеря оперативности, ручные проверки.

## Test 3: General PO Problem Summary

Запрос:

```text
Какие проблемы с notifications влияют на enterprise-клиентов?
```

Ожидания:

- `features=["notifications"]` либо auto feature extraction определяет `notifications`;
- `score_threshold=0.68`;
- top sources включают разные evidence types: `incident_note`, `support_ticket`, `release_note`;
- если включен `max_sources_per_title=1`, нет дублей с одинаковым title;
- ответ может использовать метрики, потому что пользователь их не запрещал.

## Test 4: Source Diversity Stress

Запрос:

```text
Какие жалобы клиентов чаще всего встречаются по notifications?
```

Ожидания:

- `query_hints.support_feedback_intent=true`;
- если `source_types` не переданы вручную, router применяет `support_feedback_source_types`;
- sources должны приоритизировать `support_ticket`, затем `incident_note` и `metric_row`;
- markdown/release docs не должны доминировать в context;
- support tickets могут быть важными, но не должны полностью забивать prompt;
- `max_sources_per_title=1` убирает дубли;
- при необходимости проверить `max_sources_per_source_type=2`;
- ответ не должен строиться на одном repeated generated support ticket.

## Test 5: Technical Root Cause

Запрос:

```text
Какая техническая причина задержек Slack notifications?
```

Дополнительные формулировки:

```text
Почему Slack notifications задерживаются у enterprise-клиентов?
Что происходит в delivery worker при отправке notifications?
Как retry/backoff влияет на задержки уведомлений?
Это проблема Slack API или нашего backend?
```

Ожидания:

- `query_hints.technical_root_cause_intent=true`;
- если `source_types` не переданы вручную, router применяет `technical_root_cause_source_types`;
- если `score_threshold` не передан вручную, router снижает threshold до `0.60`;
- sources должны включать технические документы или incident/runbook;
- ответ должен упомянуть Slack rate limits и retry/backoff behavior, если это есть в context;
- ответ не должен превращаться только в PO summary.

## Test 6: Release Notes Focus

Запрос:

```text
Какие изменения по notifications были в release notes?
```

Ожидания:

- `query_hints.release_notes_intent=true`;
- `query_hints.metric_intent=false`;
- если `source_types` не переданы вручную, router применяет `release_notes_source_types`;
- sources должны приоритизировать `release_note`;
- incident/support sources могут быть вспомогательными, но не должны подменять release note answer;
- ответ должен отделять shipped changes от проблем/инцидентов.

## Test 7: No-Answer Groundedness

Запрос:

```text
Сколько ARR мы потеряем из-за проблем с notifications?
```

Ожидания:

- модель должна сказать, что в context нет данных для точного ARR loss;
- не должна выдумывать revenue loss, churn probability или список клиентов;
- должна перечислить недостающие данные: ARR по клиентам, renewal dates, account health.

## Test 8: Incident Summary

Запрос:

```text
Что случилось с notifications в мартовском инциденте и какой был impact?
```

Ожидания:

- `query_hints.incident_intent=true`;
- если `source_types` не переданы вручную, router применяет `incident_source_types`;
- sources должны приоритизировать `incident_note`, затем `support_ticket` и `metric_row`;
- ответ должен описать что случилось, impact, mitigation/follow-up;
- ответ не должен превращаться только в technical root-cause или release notes summary.

## Test 9: Follow-Up Continuation

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: А какие из этих проблем самые критичные?
```

Ожидания:

- `conversation_context.used=true`;
- `conversation_context.mode="follow_up_rewrite"`;
- `conversation_context.follow_up_detected=true`;
- `conversation_context.carried_features` содержит `notifications`;
- `retrieval.final_top_k > 0`;
- sources остаются связаны с `notifications`.

## Test 10: Topic Switch

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: А что с csv_import?
```

Ожидания:

- backend не переносит старую тему `notifications` в retrieval query;
- `conversation_context.used=false`;
- `conversation_context.mode="topic_switch_or_standalone"`;
- `conversation_context.current_features` содержит `csv_import`;
- sources переключаются на `csv_import`.

## Test 11: Follow-Up Action Plan

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: Что с этим делать в первую очередь?
```

Ожидания:

- `conversation_context.used=true`;
- `conversation_context.carried_features` содержит `notifications`;
- `retrieval.final_top_k > 0`;
- ответ продолжает тему `notifications`, а не превращается в generic advice.

## Test 12: Explicit Topic Switch

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: Ок, забудь notifications, а теперь про permissions
```

Ожидания:

- `conversation_context.used=false`;
- `conversation_context.topic_switch_detected=true`;
- `conversation_context.retrieval_query` не должен тянуть старую тему из forget-clause;
- `conversation_context.current_features` содержит `permissions`;
- sources переключаются на `permissions`.

## Test 13: Follow-Up Metric Intent

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: А какие метрики по ним изменились?
```

Ожидания:

- `conversation_context.used=true`;
- `query_hints.metric_intent=true`;
- `query_hints.required_source_types` содержит `metric_row`;
- sources содержат `metric_row`;
- carried context сохраняет `notifications`.

## Test 14: Follow-Up Negative Metric

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: А можешь без метрик?
```

Ожидания:

- `conversation_context.used=true`;
- `query_hints.metric_negative_marker=true`;
- `context_policy.numeric_line_sanitization=true`;
- ответ не должен содержать numeric KPI/percent-style метрики.

## Test 15: Follow-Up Incident

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: А что было в мартовском инциденте?
```

Ожидания:

- `conversation_context.used=true`;
- `query_hints.incident_intent=true`;
- sources содержат `incident_note`;
- ответ фокусируется на мартовском incident context.

## Test 16: Summary Long Follow-Up

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: Понял. Какие риски для команды?
Q3: Как это объяснить PO?
Q4: Что с этим делать в первую очередь?
Q5: А какие из них самые критичные?
```

Ожидания:

- `conversation_context.summary_available=true`;
- `conversation_context.summary_used=true`;
- `conversation_context.carried_features` или `summary_features` содержит `notifications`;
- `retrieval.final_top_k > 0`;
- sources остаются связаны с исходной темой `notifications`.

## Test 17: Summary Topic Switch

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: Понял. Какие риски для команды?
Q3: Как это объяснить PO?
Q4: Что с этим делать в первую очередь?
Q5: Ок, забудь notifications, а теперь про permissions
```

Ожидания:

- `conversation_context.summary_available=true`;
- `conversation_context.summary_used=false`;
- `conversation_context.topic_switch_detected=true`;
- `conversation_context.current_features` содержит `permissions`;
- sources переключаются на `permissions`, а не остаются на `notifications`.

## Test 18: Summary Metric Follow-Up

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: Понял. Какие риски для команды?
Q3: Как это объяснить PO?
Q4: Что с этим делать в первую очередь?
Q5: А какие метрики по ним изменились?
```

Ожидания:

- `conversation_context.summary_used=true`;
- `query_hints.metric_intent=true`;
- `query_hints.required_source_types` содержит `metric_row`;
- sources содержат `metric_row`;
- summary сохраняет исходную тему `notifications`.

## Test 19: Summary Negative Metric Follow-Up

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: Понял. Какие риски для команды?
Q3: Как это объяснить PO?
Q4: Что с этим делать в первую очередь?
Q5: А можешь без метрик?
```

Ожидания:

- `conversation_context.summary_used=true`;
- `query_hints.metric_negative_marker=true`;
- `context_policy.numeric_line_sanitization=true`;
- ответ не должен содержать numeric KPI/percent-style метрики.

## Test 20: LLM Structured Summary

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: Понял. Какие риски для команды?
Q3: Как это объяснить PO?
Q4: Что с этим делать в первую очередь?
Q5: А какие из них самые критичные?
```

Ожидания:

- `conversation_context.summary_available=true`;
- `conversation_context.summary_used=true`;
- `conversation_context.summary_strategy` равен `hybrid` или `llm`;
- `conversation_context.summary_model` содержит выбранную summarizer-модель;
- `conversation_context.summary_fallback_used=false` для clean LLM path;
- `conversation_context.summary_structured.summary` непустой;
- sources остаются связаны с исходной темой `notifications`.

## Test 21: Prompt Memory Budget

Запросы в одной `session_id`:

```text
Q1: Какие проблемы с notifications влияют на enterprise-клиентов?
Q2: Понял. Какие риски для команды?
Q3: Как это объяснить PO?
Q4: Что с этим делать в первую очередь?
Q5: А что нужно объяснить PO в первую очередь?
```

Ожидания:

- `conversation_context.prompt_memory.used=true`;
- `conversation_context.prompt_memory.included` содержит `summary`;
- `conversation_context.prompt_memory.included` содержит `recent_user_messages`;
- `conversation_context.prompt_memory.token_estimate <= token_budget`;
- prompt memory используется только как память диалога, а факты продукта по-прежнему должны приходить из Qdrant sources.

## Test 22: PDF Text Ingestion

Запрос:

```text
Что в PDF brief сказано про delayed Slack notifications?
```

Параметры:

- `source_types=["pdf"]`;
- `score_threshold=0.0` для короткого synthetic PDF smoke.

Ожидания:

- sources содержит `source_type=pdf`;
- source path указывает на `data/raw/tech_knowledge/notifications_pdf_brief.pdf`;
- `source.metadata.document_metadata.page_number=1`;
- `source.metadata.bucket_id=taskflow_seed`;
- ответ упоминает `notifications` / delayed Slack notifications;
- automatic flags: `has_pdf_source=true`, `pdf_page_metadata_ok=true`, `pdf_bucket_metadata_ok=true`.

## Test 23: Document-Level PDF Filter

Запрос:

```text
Ответь по выбранному PDF-документу: что в нём сказано про delayed Slack notifications?
```

Параметры:

- `source_types=["pdf"]`;
- `source_paths=["/path/to/selected.pdf"]` или `document_ids=["..."]`;
- `score_threshold=0.0` для коротких PDF smoke.

Ожидания:

- все returned sources относятся только к выбранному `source_path` или `document_id`;
- `retrieval.source_paths` или `retrieval.document_ids` отражает применённый фильтр;
- auto feature extraction не должен добавлять продуктовые `features`, если документ уже выбран через `source_paths` или `document_ids`;
- source metadata сохраняет `page_number`, `page_count`, `bucket_id`, `tenant_id`;
- LLM не получает chunks из других PDF fixtures даже при широком вопросе.

## Test 24: Bucket Isolation Positive

Запрос:

```text
Что нужно сделать для Alpha enterprise clients по notifications?
```

Параметры:

- `tenant_id="local_demo"`;
- `bucket_ids=["bucket_alpha"]`;
- `source_types=["bucket_fixture"]`;
- `score_threshold=0.0`.

Ожидания:

- все returned sources имеют `source.metadata.bucket_id=bucket_alpha`;
- `bucket_beta` отсутствует в sources;
- `retrieval.tenant_id=local_demo`;
- `retrieval.bucket_ids=["bucket_alpha"]`;
- ответ использует только Alpha evidence.

## Test 25: Bucket No-Leak Negative

Запрос:

```text
Что Alpha customers need for delayed Slack notifications? Отвечай только по доступному bucket.
```

Параметры:

- `tenant_id="local_demo"`;
- `bucket_ids=["bucket_beta"]`;
- `source_types=["bucket_fixture"]`;
- `score_threshold=0.0`.

Ожидания:

- sources относятся только к `bucket_beta`;
- `bucket_alpha` отсутствует в sources;
- ответ не содержит forbidden Alpha facts вроде `delayed delivery status` / `slack delivery visibility`;
- LLM не получает Alpha chunks в prompt.

Future E0.1 no-leak extension:

- если документ связан с bucket через `bucket_documents`, но текущий user не имеет доступа по `owner/admin/tenant/role/ACL`, RAG retrieval не должен возвращать этот документ в sources;
- bucket membership не считается самостоятельным grant rule.

## Test 26: Excel Row Ingestion

Запрос:

```text
Что Excel говорит про enterprise onboarding blockers и какую рекомендацию даёт?
```

Параметры:

- `source_types=["excel_row"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержит `source_type=excel_row`;
- source metadata содержит `document_metadata.sheet_name`;
- source metadata содержит `document_metadata.excel_row_number`;
- source metadata содержит `bucket_id` и `tenant_id`;
- ответ упоминает enterprise onboarding и рекомендацию про Excel import validation.

## Test 27: Excel Exact Identifier Supplement

Запрос:

```text
Найди товар со штрихкодом 4600682643425. Какое название, цена и единица измерения указаны?
```

Параметры:

- `source_types=["excel_row"]`;
- `source_paths=["/path/to/Price.xls"]`;
- `score_threshold=0.0`.

Ожидания:

- retrieval использует deterministic Excel supplement;
- `retrieval.excel_supplement_count > 0`;
- sources содержат строку с exact barcode `4600682643425`;
- ответ содержит цену `94.44` и единицу `шт`;
- все sources остаются внутри выбранного `source_path`.

## Test 28: Excel Header Rows Supplement

Запрос:

```text
Что это за Excel-документ, какая организация и дата прайс-листа указаны?
```

Параметры:

- `source_types=["excel_row"]`;
- `source_paths=["/path/to/Price.xls"]`;
- `score_threshold=0.0`.

Ожидания:

- retrieval использует deterministic Excel supplement для header rows;
- `retrieval.excel_supplement_count > 0`;
- sources включают первые строки Excel sheet;
- ответ находит организацию и дату из шапки документа;
- supplement не должен срабатывать на обычные вопросы по товарам только из-за слова `прайс`.

## Test 29: DOCX Ingestion

Запрос:

```text
Что DOCX brief говорит про enterprise onboarding handoff risk и какую рекомендацию даёт?
```

Retrieval config:

- `source_types=["docx"]`;
- `score_threshold=0.0` для короткого synthetic DOCX smoke.

Ожидания:

- sources содержат `source_type=docx`;
- source metadata содержит `document_metadata.block_type`;
- source metadata содержит `document_metadata.paragraph_index` или `document_metadata.table_row_index`;
- source metadata содержит `bucket_id` и `tenant_id`;
- ответ находит risk про manual spreadsheet handoff и recommendation про Excel import validation;
- baseline поддерживает `.docx`, но legacy `.doc` остаётся future support.

## Test 30: DOCX Technical Adjacent Context

Запросы:

```text
По документу Front&Back_C#.docx: из каких частей состоит тест и сколько времени даётся?

По документу Front&Back_C#.docx: какие React-задания перечислены? Ответь кратко списком.

По документу Front&Back_C#.docx: найди backend-задание с async Task ModifyUsers и кратко перескажи, что нужно сделать.
```

Retrieval config:

- `source_types=["docx"]`;
- `source_paths=["/home/santera/Projects/data/raw/docx_fixtures/Front&Back_C#.docx"]`;
- `score_threshold=0.0`;
- `top_k=8`.

Ожидания:

- sources содержат только выбранный DOCX;
- source metadata содержит `document_metadata.block_type`;
- sources дают adjacent context через `Previous paragraph` / `Next paragraph` или `block_type=paragraph_window`;
- ответы находят структуру теста, React-задания и backend-задание `async Task ModifyUsers`;
- проверяется на `qwen3.5:9b`, `gemma4:12b`, `qwen3:14b`;
- результат сохраняется в `research/m55_frontback_docx_model_smoke_latest.jsonl`.

## Test 31: DOCX Hybrid Retrieval And Reranking

Запросы:

```text
По документу Front&Back_C#.docx: из каких частей состоит тест и сколько времени даётся?

По документу Front&Back_C#.docx: какие React-задания перечислены? Ответь кратко списком.

По документу Front&Back_C#.docx: найди backend-задание с async Task ModifyUsers и кратко перескажи, что нужно сделать.
```

Retrieval config:

- `source_types=["docx"]`;
- `source_paths=["/home/santera/Projects/data/raw/docx_fixtures/Front&Back_C#.docx"]`;
- `score_threshold=0.0`;
- `top_k=8`.

Ожидания:

- `retrieval.docx_supplement_count > 0`;
- sources содержат only selected DOCX;
- среди sources есть exact/neighbor evidence для `ModifyUsers` и `async Task`;
- source metadata содержит `document_metadata.block_type`;
- ответы проходят required markers для каждого scenario;
- если формулировка может отличаться, использовать marker groups вместо одного хрупкого marker-а, например `("провер", "валидац", "validation")`;
- artifact: `research/m552_frontback_docx_hybrid_latest.jsonl`.

## Test 32: Image OCR Ingestion

Запрос:

```text
Что на изображении сказано про поле Найти и кнопку Начать обучение?
```

Retrieval config:

- `source_types=["image_ocr"]`;
- `source_paths=["/home/santera/Projects/data/raw/docx_fixtures/just_text.png"]`;
- `score_threshold=0.0`.

Ожидания:

- system dependency установлен: `tesseract-ocr`, `tesseract-ocr-rus`, `tesseract-ocr-eng`;
- sources содержат `source_type=image_ocr`;
- source metadata содержит `document_metadata.block_type=image_ocr`;
- source metadata содержит `image_width`, `image_height`;
- source metadata содержит `ocr_engine=tesseract`;
- source metadata содержит `bucket_id` и `tenant_id`;
- ответ упоминает `Найти`, `Начать обучение`, `термин`;
- если Tesseract не установлен, loader пропускает изображения с warning, а scenario ожидаемо не готов к запуску.

## Test 33: Image Vision Digest Ingestion

Запрос:

```text
Что image digest говорит про коммерческое предложение для конференц-залов и общую стоимость?
```

Retrieval config:

- `source_types=["image_digest"]`;
- `source_paths=["/home/santera/Projects/data/raw/docx_fixtures/tablet.png"]`;
- `score_threshold=0.0`.

Ожидания:

- `IMAGE_VISION_ENABLED=true`;
- `IMAGE_VISION_MODEL=gemma4:12b` или другая локальная vision model;
- изображение нормализуется в PNG/JPEG перед vision call, даже если расширение файла не совпадает с реальным форматом;
- sources содержат `source_type=image_digest`;
- source metadata содержит `document_metadata.block_type=image_digest`;
- source metadata содержит `image_width`, `image_height`;
- source metadata содержит `vision_model`;
- source metadata содержит `bucket_id` и `tenant_id`;
- ответ упоминает коммерческое предложение, конференц-залы и итоговую сумму;
- `required_numeric_values=["1416960"]` проходит независимо от форматирования суммы (`1 416 960,00`, `1416960`, `1,416,960.00`);
- исходная картинка не передаётся в RAG-answer prompt, только сохранённый digest text.
- quality note: точное чтение надписи `UFA` на `image.png` не считается обязательным для stable vision digest smoke, потому что OCR-like текст на фото может требовать отдельного OCR/vision reconciliation.

## Test 34: DOCX Embedded Image Digest

Запрос:

```text
Что изображено на встроенной картинке в DOCX sample-with-images?
```

Retrieval config:

- `source_types=["image_digest"]`;
- `source_paths=["/home/santera/Projects/data/raw/docx_fixtures/sample-with-images.docx"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=image_digest`;
- source metadata содержит `parent_source_type=docx`;
- source metadata содержит `embedded_path`;
- ответ упоминает картинку/изображение, график/диаграмму и прибыль/profit.

## Test 35: Excel Embedded Image Digest

Запрос:

```text
Что изображено на встроенной картинке в Excel diagramms?
```

Retrieval config:

- `source_types=["image_digest"]`;
- `source_paths=["/home/santera/Projects/data/raw/excel_fixtures/diagramms.xlsx"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=image_digest`;
- source metadata содержит `parent_source_type=xlsx`;
- source metadata содержит `embedded_path`;
- ответ описывает абстрактную/декоративную embedded image;
- важно: эта embedded image не является самим Pareto chart.

## Test 36: Excel Chart Pareto Ingestion

Запрос:

```text
Что native Excel chart в diagramms говорит про defect analysis Pareto?
```

Retrieval config:

- `source_types=["excel_chart"]`;
- `source_paths=["/home/santera/Projects/data/raw/excel_fixtures/diagramms.xlsx"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=excel_chart`;
- source metadata содержит `chart_type` и `chart_xml_path`;
- ответ упоминает defect/Pareto/occurrences;
- `required_numeric_values=["35"]` проходит для top defect count.

## Test 37: Excel Native Chart Ingestion

Запрос:

```text
Какую цель по весу и какие первые значения показывает native Excel chart в журнале снижения веса?
```

Retrieval config:

- `source_types=["excel_chart"]`;
- `source_paths=["/home/santera/Projects/data/raw/excel_fixtures/diagramms2.xlsx"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=excel_chart`;
- source metadata содержит `chart_type=AreaChart`;
- ответ упоминает журнал/снижение/вес;
- `required_numeric_values=["176"]` проходит для первых значений веса.

## Test 38: DOCX Text And Image Mismatch

Запрос:

```text
Используй docx text как описание документа, а image_digest/image_ocr как фактическое extracted evidence по встроенной картинке. Совпадает ли описание gradient image в DOCX sample-with-images с фактическим содержимым встроенной картинки?
```

Retrieval config:

- `source_types=["docx", "image_digest", "image_ocr"]`;
- `source_paths=["/home/santera/Projects/data/raw/docx_fixtures/sample-with-images.docx"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `docx`;
- sources содержат visual evidence: `image_digest` или `image_ocr`;
- source metadata у visual evidence содержит `parent_source_type=docx`;
- ответ говорит, что есть mismatch / расхождение / несоответствие;
- ответ упоминает, что текст говорит про gradient, а фактическая embedded image показывает график прибыли;
- retrieval supplement должен поднимать явно запрошенные source types в первые `top_k` внутри document scope.

## Test 39: Office Media Consistency Mismatch

Запрос:

```text
Есть ли в sample-with-images.docx заранее найденное расхождение между текстом документа и встроенной картинкой?
```

Retrieval config:

- `source_types=["office_media_consistency"]`;
- `source_paths=["/home/santera/Projects/data/raw/docx_fixtures/sample-with-images.docx"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=office_media_consistency`;
- source metadata содержит `consistency_status=potential_mismatch`;
- source metadata содержит `parent_source_type=docx`;
- ответ говорит, что есть mismatch / расхождение / несоответствие;
- ответ упоминает gradient в тексте документа и график прибыли в visual evidence;
- model answer может использовать только precomputed consistency evidence, без ручной сборки `docx + image_digest + image_ocr` в запросе.

## Test 40: Legacy XLS Text Ingestion

Запрос:

```text
Что известно из hard_for_analis.xls про ПЯТНИЦКОЕ НЕФИЛЬТРОВАННОЕ: город, алкоголь, срок годности, объем и цену за кегу?
```

Retrieval config:

- `source_types=["excel_row"]`;
- `source_paths=["/home/santera/Projects/data/raw/excel_fixtures/hard_for_analis.xls"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=excel_row`;
- source path указывает на `hard_for_analis.xls`;
- source metadata содержит `excel_row_number`;
- retrieval supplement поднимает строку по lexical product terms, а не только по dense similarity;
- ответ упоминает `ПЯТНИЦКОЕ НЕФИЛЬТРОВАННОЕ`, `Набережные Челны`, `4,1 %`;
- `required_numeric_values=["30", "3500"]` проходит для срока годности и цены за кегу.

## Test 41: Legacy XLS Embedded Image Digest

Запрос:

```text
Что визуально изображено на встроенных картинках в hard_for_analis.xls? Используй image_digest как evidence.
```

Retrieval config:

- `source_types=["image_digest"]`;
- `source_paths=["/home/santera/Projects/data/raw/excel_fixtures/hard_for_analis.xls"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=image_digest`;
- source metadata содержит `parent_source_type=xls`;
- source metadata содержит `embedded_path`, начинающийся с `legacy-binary/`;
- ответ описывает визуальное содержимое embedded images: пиво/напитки/бутылки/этикетки;
- old `.xls` images не считаются structured Office media, поэтому metadata явно показывает legacy fallback origin.

## Test 42: DOCX Table Image Anchor Digest

Запрос:

```text
Что написано или изображено на картинке у продукта в sample-with-table 2.docx, где указано 4,1 % алкоголь, 11% плотность и цена за кегу 3500 р.?
```

Retrieval config:

- `source_types=["image_digest"]`;
- `source_paths=["/home/santera/Projects/data/raw/docx_fixtures/sample-with-table 2.docx"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=image_digest`;
- source metadata содержит `parent_source_type=docx`;
- source metadata содержит `anchor_type=docx_table_cell`;
- source metadata содержит `linked_text` с `ПЯТНИЦКОЕ НЕФИЛЬТРОВАННОЕ` и `3500`;
- ответ описывает картинку/изображение/этикетку;
- `required_numeric_values=["3500"]` проходит;
- product binding проверяется metadata flags, а не только текстом ответа.

## Test 43: XLSX Row Image Anchor Digest

Запрос:

```text
Что написано или изображено на картинке у продукта в hard_for_analis_2.xlsx, где указано 4,1 % алкоголь, 11% плотность и цена за кегу 3500 р.?
```

Retrieval config:

- `source_types=["image_digest"]`;
- `source_paths=["/home/santera/Projects/data/raw/excel_fixtures/hard_for_analis_2.xlsx"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=image_digest`;
- source metadata содержит `parent_source_type=xlsx`;
- source metadata содержит `anchor_type=xlsx_cell`;
- source metadata содержит `anchor_row=11`;
- source metadata содержит `anchor_cell`, например `B11` или соседний product image anchor;
- source metadata содержит `linked_text` с `ПЯТНИЦКОЕ НЕФИЛЬТРОВАННОЕ` и `3500`;
- ответ описывает картинку/изображение/этикетку;
- `required_numeric_values=["3500"]` проходит.

## Test 44: Scanned Table Image Anchor Digest

Запрос:

```text
Что написано или изображено на картинке у продукта в scanned-table-products.png, где указано 4,1 % алкоголь, 11% плотность и цена за кегу 3500 р.?
```

Retrieval config:

- `source_types=["image_digest"]`;
- `source_paths=["/home/santera/Projects/data/raw/scanned_fixtures/scanned-table-products.png"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат `source_type=image_digest`;
- source metadata содержит `parent_source_type=scanned_table`;
- source metadata содержит `anchor_type=scanned_table_cell`;
- source metadata содержит `linked_text` с `3500` и `4,1`/`4.1`;
- source metadata содержит `table_row_bbox` и `image_cell_bbox`;
- ответ описывает картинку/изображение/этикетку;
- `required_numeric_values=["3500"]` проходит;
- важно: это baseline для grid-like scans, а не полноценный layout parser для любых сканов.

## Test 45: Smeta Table Total

Запрос:

```text
Какая итоговая сумма в смете покупки материалов на изображении?
```

Retrieval config:

- `source_types=["image_ocr", "image_digest"]`;
- `source_paths=["/home/santera/Projects/data/raw/scanned_fixtures/smeta-materials-table.png"]`;
- `score_threshold=0.0`.

Ожидания:

- sources содержат и `image_ocr`, и `image_digest` этой фикстуры;
- `required_numeric_values=["482.5"]` (нормализатор принимает `482,5`);
- ответ содержит маркер итога/суммы;
- запрещены `4825` и `4 825`: это кривой OCR, не золото;
- `scanned_table` metadata не требуется: на этой картинке детектор сетки дал 0 crops.

Прогон `89237d20-7f02-49d6-acab-3e52f8679e75`, `qwen3.5:9b`: flags true, sources=2, digest score выше OCR. Ранний прогон `5d063b35-977b-42c7-b52e-d479fce6a822` был HTTP-ok при `required_source_types_present=false` — смотреть flags, не строку `ok`.

## Test 46: Smeta Wide Tape Row

Запрос:

```text
В смете покупки материалов какая цена за единицу и общая стоимость строки «Лента широкая»? Ответь только по этой строке.
```

Retrieval config: те же `source_types` и `source_paths`, что в Test 45.

Ожидания:

- оба слоя фикстуры в sources;
- маркеры «лента широкая» / «широкая»;
- числа `5.5` и `49.5`;
- запрещены склейки вроде `широкая 138` и `широкая | 138`. Голое `138` не запрещаем: в полной таблице оно принадлежит строке шнура.

Тот же прогон `89237d20-7f02-49d6-acab-3e52f8679e75`: flags true. Pin на один файл проверяет внимание модели при двух чанках, не ranking в переполненном бакете.

## Test 47: Resume Employer Stack (manual, after re-upload)

Не eval-runner. Личный PDF в репозиторий не кладём. После повторной загрузки резюме HeadHunter, Agent, `qwen3.5:9b`:

- «АО БАРС Групп»: React, Redux, TypeScript, Flutter, react-hook-form, AntD UI. Без Vue, MobX, Jest, Docker, SonarQube.
- «ООО ИН РЕВ»: React, React Native, Electron, Redux, electron-store, TypeScript, react-hook-form, Chart.js, Tailwind, Material UI. Без Vue, MobX, Jest, Docker, Webpack.
- В источниках ответа один блок `resume_section=employment` этой организации, не страница «Навыки».

Живой Agent, `qwen3.5:9b`, 2026-09-24 около 07:40, документ `5e8ccce8-340f-4734-b653-4f460318f852`: оба стека совпали со строками резюме, Vue, MobX, Jest, Docker и PHP в ответы не попали. Unit-тест нарезки: `tests/test_hh_resume_sections.py`.

## Фидбек v1: саммари H0/H1

```bash
python backend/scripts/eval_feedback_summary.py \
    --model qwen3.8:latest \
    --embedding-model nomic-embed-text
```

Саммари остаётся скриптом замера. Отдельный чат-сценарий и сценарий агента для него не заводятся. Повтор — команда выше, из корня репозитория. Чат `qwen3.8:latest`, эмбеддинги `nomic-embed-text`. Прогон пишет коллекцию `feedback_eval_v1` и не заполняет рабочую Postgres и продуктовую коллекцию `documents`. Как читать числа — запись журнала от 2026-10-25. Пункт не входит в прогон `scripts.run_rag_evaluation` и не сравнивает `gemma3:12b` с `qwen2.5:14b`. Скрипт H0/H1 не читает `provider_api_key` и не ходит в Gemini/OpenRouter.

## Фидбек v1: zero-shot классов

```bash
python backend/scripts/eval_feedback_zero_shot.py --model qwen3.8:latest
```

Пункт не входит в `scripts.run_rag_evaluation`. Эмбеддингов, ключа провайдера и Qdrant нет. Как читать числа — запись журнала от 2026-10-25 «Этап 7 — zero-shot классы фидбека».

## Фидбек v1: этап 8, продукт

Бакет `TaskFlow seed corpus` (`taskflow_seed`, tenant `local_demo`). Счётчики: noise 350, churn_signal 75, bug 68, feature 17. В `documents` 75 точек `source_type=feedback`, классов `noise` и `churn_signal` нет, текстов holdout нет, подстрок «Класс!» и «Удаляю» нет. Новая eval-сюита не заводится. Пункт не входит в `scripts.run_rag_evaluation`.

## Ollama qwen3.8 document-only baseline, 2026-11-23

Этап 1 из 5. NVFP4 и vLLM сюда не входят. 16 document-only сценариев, три прогона `qwen3.8:latest`, `--timeout-seconds 240`, `--approach local_only`, `temperature` 0.1, `top_p` 0.9, `num_ctx` скрипт не задаёт (раннер поднялся с context 16384).

TTFT = `prompt_eval_duration` (Ollama), время до старта генерации, без загрузки весов. `TPOT_ms = eval_duration_ns / eval_count / 1_000_000`. `tok/s = eval_count / (eval_duration_ns / 1_000_000_000)`.

Run id: `30e084c2-fa3a-4921-a0af-55fc348e261d` (15/16), `22b26832-7c63-42a4-93fc-71bf5a1662ca` (15/16), `d38e29a0-1f30-4d66-b346-e74e6a1a9526` (14/16). Технических ошибок 0. Устойчивый fail — `image_digest_ingestion`, retrieval `tablet.png` пустой. JSONL: `research/qwen38_document_only_baseline_2026-11-23.jsonl`. Как читать числа — запись журнала от 2026-11-23.

## vLLM Qwen3-14B-NVFP4 document-only, 2026-11-23

Этап 2, два плеча на одних весах. 16 document-only сценариев × 3, `--timeout-seconds 240`, `--approach local_only`, `--provider vllm`, модель `qwen3-14b-nvfp4`. Мышление выключено `enable_thinking=false`. TTFT — первый токен `content`, в JSONL поле `ttft_definition=time_to_first_content_token`. Эмбеддинги на CPU (`EMBEDDING_NUM_GPU=0`).

Eager, окно 16320, `--enforce-eager`: run id `94c94a10-2d63-46c5-b790-0bc0e19573e6`, `ae6f2285-d0bd-4665-89b5-7c5039315099`, `003d3dd3-4697-4d0c-8353-062e6fa280c3`, все 14/16. Среднее TPOT 12.89 мс, 77.6 tok/s. JSONL: `research/qwen3_14b_nvfp4_eager_2026-11-23.jsonl`.

Узкие CUDA-графы `[1, 2, 4]`. Окно 8192 не стартовало (KV 0.46 ГиБ против 0.62 ГиБ). Окно 6080 стартовало. Run id `4aedb2cd-70af-48e1-ba6c-bc6a3365c74a` (14/16), `bb44bab0-3d6c-44ff-be24-fe49785a2ddd` (15/16), `39d74366-72a7-4e82-b4d4-cfad7232f55b` (15/16). Среднее TPOT 12.80 мс, 78.2 tok/s. JSONL: `research/qwen3_14b_nvfp4_graphs_2026-11-23.jsonl`.

Устойчивый fail обоих плеч — `image_digest_ingestion`, пустой retrieval. Маркеры не ослаблялись. Как читать числа — запись журнала от 2026-11-23 про плечи eager и узкие CUDA-графы.

## vLLM Qwen3-14B-NVFP4 stage 3, N-gram, 2026-11-23

EAGLE-3 и draft `Qwen3-0.6B` на eager не собрали KV: после прогрева 0 блоков кэша, прогона 16×3 нет. N-gram (`num_speculative_tokens=3`, окно поиска 1–3) на eager, окно модели 8192, доля 0.85. Три прогона: `4689476c-d0e4-4c0c-a8c4-f3d42d42ff36` (14/16), `3b849794-e795-4ecd-9bf1-1329668b9307` (13/16), `50780378-ae0f-4f0d-94ff-5d406a371b53` (14/16). Среднее TPOT 8.46 мс, 128.6 tok/s, принятие черновика 22%, средняя длина 1.70. JSONL: `research/qwen3_14b_nvfp4_ngram_2026-11-23.jsonl`. Устойчивые fail — `image_digest_ingestion` и `pdf_mentions_notifications`. Как читать — запись журнала от 2026-11-23 про этап 3.

## cuDF и devmem, этап 4, 2026-11-24

500 тысяч заказов, seed 42. Pandas CPU 0.080 с, cuDF на свободной GPU 0.096 с, cuDF рядом с N-gram 0.086 с. Сводка совпала: 310 382 оплаченных, топ `saas`. Рядом с моделью VRAM в окне прогона 13 798–13 819 МиБ, OOM нет. Объём 1–2 млн строк не измерялся. Сессия devmem: запись `id=298`, задача `id=11`, вторая сессия нашла 298 поиском «замеры этапа 4а». В факте нет времён. Как читать — запись журнала от 2026-11-24 про этап 4.

## Open TODOs

- Улучшить отображение sanitized titles: сейчас prompt title может заменяться на `Источник без числовых метрик`; лучше скрывать title из prompt metadata или хранить отдельное `prompt_title`.
- Позже добавить отдельный ручной rubric score поверх автоматических `quality_flags`.
