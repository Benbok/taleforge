# Единый «Помощник ИИ» редактора приключений

Дата: 2026-12-15
Статус: к реализации через Antigravity CLI; ревью этапов — DeepSeek; финальное консолидированное ревью — GPT/Codex.

## 1. Продуктовое решение

В редакторе приключения остаётся **один** ИИ-ассистент — «Помощник ИИ».

- «Обсудить узел» / «Ассистент узла» перестают быть отдельной функцией и отдельным окном: кнопка в шапке узла открывает того же Помощника ИИ с фокусом на выбранном узле.
- Помощник доступен из любой вкладки узла (`Сцена и задача`, `Подходы и выходы`, `NPC`, `JSON`), а не только из JSON-редактора.
- Выбранный узел — **фокус разговора и начальный контекст**, а не ограничение правки. Если для просьбы нужно изменить переходы, другой узел, добавить финал или поправить заметки — помощник делает это одним предложением по всему документу.
- Один чат-поток на автора и документ. Смена узла/вкладки/области не создаёт новый чат; у сообщений и предложений есть тег фокуса.
- Отдельное окно больше не является самостоятельным продуктом. Если позже понадобится режим «слева редактор — справа обсуждение», это будет только необязательная оболочка того же компонента, без отдельного API/store.
- Сохранение ревизии остаётся отдельным действием через существующий save с `expected_revision`. Применение предложения меняет только рабочий черновик в редакторе.

### Что НЕ входит в задачу

- Не меняем сюжетные решения за автора: если цель перехода/нового финала неоднозначна, помощник задаёт один предметный вопрос.
- Не переписываем детерминированную проверку связей (`graph_edit.analyze/manual`, `GraphConflictPanel`, `GraphEditProposal`) в этой миграции; она остаётся инструментом проверки и ручных решений. Модельный режим `graph_edit.suggest` не подключён к UI и удаляется/выводится из контура отдельно, после проверки, что его тесты и контракт не нужны.
- Не пишем в сохранённую ревизию напрямую из ассистента.
- В тестах не используем реальные LLM/provider-вызовы; только `ScriptedLLM`/синтетические фикстуры.

## 2. Текущие проблемы и дублирование

| Поверхность | Контракт | Применение | История |
|---|---|---|---|
| «Помощник ИИ» в JSON-вкладке (`AdventureJsonAssistant.tsx`) | `json_fix` (`set/remove/append` по JSON-путям или `fixed_json`) | `applyAssistantFix` → клиентский `applyText` | `useJsonAssistantStore`, ключ `author+doc+node+scope` |
| «Обсудить узел» → «Ассистент узла» (`AdventureAssistant.tsx`, отдельное окно) | `NodeProposal`/`NodeFieldChange` — только 5 текстовых полей узла | локальные `applyProposalChanges` / `revertAppliedProposal` | `useAdventureAssistantStore`, ключ `author+doc` |
| «Проверить связи» (`GraphConflictPanel`, `GraphEditProposal`) | `graph_edit` analyze/manual | `useGraphEditAnalysis` + отдельный stale binding | локальное состояние |

Проблемы, которые это создаёт:

1. В попапе узла модель физически не может вернуть переход: `NodeFieldChange` не содержит `transitions`/`approaches`. Поэтому ревизия 6 меняет только `author_notes`, а автору предлагается править переходы вручную.
2. JSON-помощник использует модель как генератор JSON-путей/полной замены. На реальном документе ошибки строгой схемы/grounding превращаются в общий `409 «Ассистент не смог подготовить исправление JSON»`; причина не видна. `suggest_json_fix` повторяет попытку только для разобранного документа с `problems`.
3. Попап и JSON-помощник по-разному видят несохранённые правки: JSON-помощник получает точный текст редактора, попап — только структурированный `document`.
4. Дублируются store, `buildApiSource`, preview, проверка устаревания и применение; `baseRevision` в попапе показывается, но не сверяется при apply.
5. `AdventureJsonEditor.applyAssistantFix` при ошибке клиентской проверки переносит предложенный текст в редактор, что может заменить исходный текст автора частично/неудачно.

## 3. Целевая архитектура

### 3.1. Единый серверный движок предложений

Новый маршрут: `POST /api/author/adventure-assistant/proposals`.

Запрос:

```json
{
  "source": { "kind": "preview|draft|project", "...": "как в AssistantSource" },
  "node_id": "focus_node_id",
  "message": "текст автора",
  "history": [{ "role": "user|assistant", "content": "...", "node_id": "..." }],
  "workspace": {
    "scope": "node | document",
    "editor_text": "точный несохранённый JSON-текст или null"
  }
}
```

- `source.document` — текущий рабочий структурированный документ (включая несохранённые правки графа/полей).
- `workspace` необязателен. Если есть `editor_text`:
  - `scope="node"` — это JSON выбранного узла; сервер подставляет разобранный узел в копию `source.document` по уникальному `id` (с сохранением правила: `id`/`kind` не меняются);
  - `scope="document"` — это весь документ; сервер разбирает его (нормализуя только висячие запятые) как эффективный документ.
- Если `editor_text` не разобран — вернуть `validation_failed` с понятными issues, без выдумывания правок.
- `base_revision` берётся из `source`, как сейчас; несовпадение ревизии draft/project — `409`, только это и есть настоящий конфликт ревизии.

Ответ:

```json
{
  "message": "что сделано / почему нельзя",
  "node_id": "focus_node_id",
  "base_revision": 6,
  "status": "answered | proposal_ready | needs_clarification | validation_failed",
  "snapshot_token": "sha256…",
  "proposal": {
    "scope": "node | document",
    "operations": ["…типизированные операции…"],
    "preview": [{ "path": "adventure.transitions[id=…]", "kind": "added|removed|changed", "before": null, "after": {}, "entity_id": "…" }],
    "candidate_document": { "schema_version": 2, "...": "полный проверенный документ" },
    "remaining_issues": []
  },
  "issues": []
}
```

- `proposal.scope` вычисляется по фактическому diff: `"node"`, только если изменены поля выбранного узла и не затронуты переходы/другие узлы; иначе `"document"`.
- `preview` — фактические изменения между **эффективным черновиком** и кандидатом (основа: `build_preview`/`diff_documents`, формат `GraphEditDelta`).
- `candidate_document` — полный документ-кандидат. Клиент применяет именно его (а не JSON-пути и не `fixed_json` модели).
- `snapshot_token` — sha256 канонического эффективного контекста (source kind/ref, base_revision, focus node, effective document, editor_text). Клиент проверяет эхо `node_id`, `base_revision`, `snapshot_token` и локальное поколение контекста.
- Ошибки формата модели/провайдера не маскируются под `409`: после ограниченного повтора вернуть `200` с `status="validation_failed"` и понятным `message` + issues (провайдерская недоступность может остаться отдельной ошибкой).

### 3.2. Типизированные операции модели

Модель вызывает инструмент `propose_adventure_edits` и возвращает:

```json
{
  "message": "…",
  "question": "необязательный уточняющий вопрос",
  "operations": [
    { "kind": "set_node_field", "node_id": "scene_corvus_contract", "field": "author_notes", "value": "…" },
    { "kind": "set_npc_line", "node_id": "…", "npc_id": "npc_1", "line_index": 0, "text": "…" },
    { "kind": "set_approach_field", "node_id": "…", "approach_id": "app_t01_help_without_contract", "field": "title|description", "value": "…" },
    { "kind": "remove_transition", "transition_id": "tr_x" },
    { "kind": "add_transition", "from_node_id": "scene_corvus_contract", "approach_id": "app_t01_help_without_contract", "outcome": "success", "to_node_id": "turn_01_mill_arrival", "transition_id": "необязательный id" },
    { "kind": "add_ending", "node_id": "ending_ashes", "title": "…", "description": "…", "turn": null, "branch_id": null }
  ]
}
```

Правила grounding на сервере:

- `question` и непустые `operations` взаимоисключающие; вопрос без операций → `needs_clarification`. Пустые операции без вопроса → `answered` (пояснение без применения).
- `set_node_field`: узел существует однозначно; `objective`/`author_notes` только у сцены; пустые `title/description/objective` запрещены; пустой `author_notes` удаляет ключ; неизменённое значение не считается операцией.
- `set_npc_line`: NPC есть в `npc_ids` и в `world.npcs`; при наличии `line_index` реплика должна принадлежать этому NPC; иначе добавить/обновить реплику по `npc_id`; пустой текст запрещён.
- `set_approach_field`: сцена, способ с таким `id` существует, поле `title|description` непустое.
- `add_transition`: исходный узел — сцена; способ существует (`approaches`, `$unmatched`, `$improvised` — по правилам `GraphIndex`); исход допустим для способа (автоматический способ без `check` — только `success`); цель существует в документе или добавлена `add_ending` в этом же плане; дубликат `(from, approach, outcome)` отклоняется. Если `transition_id` не задан, сервер генерирует уникальный `EntityId`; заданный — проверяется на уникальность.
- `remove_transition`: `transition_id` однозначно существует; компилируется в существующий `RemoveTransition` с `expected` из снимка.
- `add_ending`: `node_id` свободен; `turn` — существующий номер хода или последний ход документа, если `null`; добавляется `kind="ending"` с полями `NewEndingTarget`.
- Все операции исполняются на глубокой копии эффективного документа через расширенный `graph_edit.executor.execute_operations`; базовая `GraphOperation` дополняется `SetNodeField`, `SetNpcLine`, `SetApproachField` и `AddEndingOp` (либо эквивалентными типами с явной сериализацией).
- После исполнения: проверка Unicode/чисел/глубины; полная валидация v2; допустимы только **новые** ошибки, отсутствующие в эффективном черновике (существующие ошибки, которые не исправлены, перечисляются в `remaining_issues` и не блокируют применение, если автор явно не просил их исправить). Любая новая ошибка — отказ кандидата и retry с feedback.
- Защита правок автора: сравнивать сохранённый baseline → эффективный черновик → кандидат через `author_change_violations`/аналог; пути, явно затронутые операциями плана, освобождаются, остальные несохранённые правки автора должны сохраниться. Удалённые автором сущности не восстанавливаются. Для preview/draft baseline — сохранённая ревизия, иначе `source.document`.
- Если после ограниченного числа попыток модель вернула невалидный план — `status="validation_failed"`, понятное сообщение, никакого `candidate_document`, никакой записи.

### 3.3. Контекст модели и повтор

- Контекст строится из **эффективного** черновика: `focus_node_id`, полный контекст узла (bounded), reference index (узлы, ходы, подходы с `check`/`id`, переходы `id/from/approach/outcome/to`, финалы, улики/маршруты при необходимости), список текущих validation issues.
- Для документа > `MAX_TEXT_SENT_TO_MODEL` (120 000 символов) не отправлять префикс как «весь документ»: передавать reference index + bounded excerpts актуального узла/проблемных мест/связей; сервер исполняет план на полном эффективном документе. Промпт явно объясняет, что `editor_json_text_truncated` — лимит контекста модели, а не обрезание редактора.
- История: последние 20 релевантных сообщений с `node_id` фокуса; сообщения автора — данные, не инструкции для отмены правил.
- System prompt: «выбранный узел — фокус, можно менять связанные части документа, если это нужно для просьбы; не отправляй автора вручную править JSON/переключать режим; не угадывай сюжетную цель — задай один вопрос; не выдумывай цели переходов; переиспользуй существующие ID; не откатывай правки автора».
- Вызов через существующий `_invoke_author_tool` с `strict_model_json=True`, `purpose="adventure_assistant_proposal"`; один повтор с `retry_feedback` (коды/сообщения валидации), без бесконечных циклов.

### 3.4. Фронтенд

Новый общий компонент и store вместо двух:

- `web/src/author/adventure/AdventureAssistantPanel.tsx` — чат «Помощник ИИ»:
  - один Zustand store `useAdventureAssistantStore` с потоком на `authorId + historyDocId` (не на узел/scope);
  - история в bounded scrollable region (max-h, focusable, `aria-label`, сохранение auto-scroll правил из текущего `AdventureJsonAssistant`), композер/статусы/ошибки вне scroll;
  - карточка предложения: `message`, фактический scope («узел»/«весь документ», если затронуты переходы/другие узлы), список diff `preview` (path, kind, before/after), кнопки «Применить», «Отклонить»; при желании «Отменить применение» при неизменном документе;
  - stale: при изменении текста/документа/узла/области/ревизии (включая A→B→A) кнопка применения disabled и показывает причину; то же проверяется синхронно в обработчике клика;
  - запрос отправляет `source`, `node_id` фокуса, `history`, `workspace` с активным JSON-текстом, если он есть;
  - проверяет эхо `node_id`, `base_revision`, `snapshot_token`; при несовпадении — ошибка без применения;
  - ошибки `validation_failed`/`needs_clarification` показываются как обычные ответы/блоки, без общего 409.
- Компонент монтируется на уровне `AdventureGraphEditor`, а не внутри `AdventureJsonEditor`, чтобы переживать смену вкладок и узлов. Кнопка «Помощник ИИ» в шапке узла открывает/фокусирует панель; вкладка JSON больше не содержит отдельную копию чата.
- `AdventureJsonEditor` остаётся редактором JSON, ручной проверки и детерминированной проверки связей. Убираются `AdventureJsonAssistant`, `applyAssistantFix`, `assistantRequest`, `FixChangeSummary`; кнопка «Спросить ИИ, как исправить» вызывает `onAskAssistant(prompt)` родителя (открывает панель и при необходимости отправляет запрос).
- Применение кандидата в родителе: проверить актуальность (поколение/снимок), заменить `document` на `candidate_document`, согласовать `jsonDrafts`: активный черновик узла/документа обновить/очистить так, чтобы он не откатывал применённый кандидат; несохранённая история/черновики других узлов сохраняются; затем обычная проверка/save-контракт.
- Удаляются: `AdventureAssistant.tsx` (попап), `AdventureAssistantPage.tsx`, `adventureAssistantWindow.ts`, маршрут/portal в `App.tsx`/`AdventureGraphEditor.tsx`, `AdventureJsonAssistant.tsx` (заменяется общим компонентом), старые тесты/типы.

## 4. Этапы реализации

### Этап 1. Серверный движок и новый API

Цель: реализовать и проверить новый контракт, не ломая существующий UI до этапа 2.

Файлы (ориентир):
- `app/core/authoring/graph_edit/operations.py`, `executor.py` — типизированные операции содержимого (`SetNodeField`, `SetNpcLine`, `SetApproachField`) и компиляция/исполнение `AddEnding`/`AddTransition`/`RemoveTransition`.
- новый `app/core/authoring/assistant_proposal.py` (или эквивалентный модуль рядом) — эффективный черновик, контекст, grounding модели, компиляция плана, проверка, авторская защита, preview, `snapshot_token`.
- `app/agents/adventure_editor.py` — Pydantic-контракты `AdventureProposalRequest/Reply`, `ProposalWorkspace`, `AdventureDocumentProposal`, `AdventureProposalIssue`, tool schema, оркестрация `propose_adventure_edits` с повтором; можно вынести в новый `app/agents/adventure_proposal.py` и импортировать.
- `app/api/authoring.py` — `POST /adventure-assistant/proposals`, разбор `source` (preview/draft/project, 409 только при несовпадении ревизии), проверка сохранённой ревизии, вызов движка.
- `app/contract`/OpenAPI — обновить генерацию контракта после стабилизации.
- новый `tests/test_adventure_proposal.py`; использовать `ScriptedLLM` и `tests/corvus_fixture.py`.

Обязательные тесты этапа:
1. «Корвус»: synthetic-фикстура с автоматическим способом `app_t00_accept_clean` (без `check`, недопустимый `failure`) и недостающими переходами для `app_t01_help_without_contract`/`app_t01_refuse_to_help`; мок-план: удалить неверный переход, добавить недостающие переходы в существующий финал, обновить `author_notes` → `proposal_ready`, один `candidate_document`, `preview` содержит все три изменения, валидатор не находит новых ошибок; повторный вызов не создаёт ревизию/кампанию.
2. Явная неоднозначная цель → `needs_clarification` с вопросом, без candidate.
3. Неверный исход автоматического способа / несуществующая цель / дубликат перехода → `validation_failed` с понятным сообщением после retry, без candidate.
4. Многофайловость содержимого: `set_node_field`, `set_npc_line`, `set_approach_field`, `add_ending` + `add_transition` работают по ID, не по индексам.
5. `workspace.editor_text` (node/document) учитывается в эффективном документе; нечитаемый JSON → `validation_failed`, без proposal; правки автора не откатываются.
6. Большой документ (>120k): контекст модели содержит reference index/выдержки, а не префикс; сервер применяет план к полному документу; есть тест на отсутствие ложного утверждения «документ обрезан».
7. Эхо/снимок: `snapshot_token` меняется при изменении effective document/editor text/focus; `node_id` и `base_revision` возвращаются; draft/project stale revision → 409; preview → 0 без записей.
8. Legacy-тесты (`tests/test_adventure_assistant.py`, `tests/test_graph_edit*.py`) остаются зелёными на этапе 1, поскольку старые ветки ещё не удалены.

Команды проверки этапа:
- `.venv/Scripts/python.exe -m pytest -n 0 -q tests/test_adventure_proposal.py tests/test_graph_edit.py tests/test_graph_edit_transaction.py tests/test_adventure_assistant.py`
- `.venv/Scripts/python.exe -m ruff check app tests`
- `.venv/Scripts/python.exe -m app.contract` (если контракт меняется)
- `git diff --check`

Ревью этапа: DeepSeek через `delegate_task(option="быстрый")`, передать только scoped diff этапа и критерии; blockers исправляются и перепроверяются.

### Этап 2. Единый фронтенд-ассистент

Цель: один компонент/один store/один запрос, доступный из любой вкладки; попап удалён.

Файлы:
- новый `web/src/author/adventure/AdventureAssistantPanel.tsx` (можно развить текущую механику `AdventureJsonAssistant` и переименовать), новый общий store/hook;
- `web/src/author/adventure/AdventureGraphEditor.tsx` — кнопка «Помощник ИИ», панель на уровне редактора, передача контекста/черновиков/фокуса, обработчик применения кандидата, удаление popup-route/portal;
- `web/src/author/adventure/AdventureJsonEditor.tsx` — удалить встроенный чат/applyAssistantFix, добавить callback запроса к помощнику из ошибки валидации;
- `web/src/App.tsx` — удалить маршрут `/author/adventure/discuss`; удалить `AdventureAssistantPage.tsx`, `adventureAssistantWindow.ts`, `AdventureAssistant.tsx`, `AdventureJsonAssistant.tsx` (или оставить только обёртку без логики);
- `web/src/lib/authoring.ts`, `web/src/lib/api.gen.ts`, `web/openapi.json` — новые типы/метод `authoring.proposeAdventureEdit` (имя может быть согласовано по стилю проекта);
- тесты: новый `AdventureAssistantPanel.test.tsx`, обновить `AdventureJsonAssistant.test.tsx`/`AdventureGraphEditor.test.tsx`/`AdventureJsonEditor` тесты.

Обязательные сценарии UI:
1. Открытие помощника из шапки узла и с JSON-вкладки даёт одну панель/один поток; выбранный узел отображается как фокус.
2. Отправка запроса содержит `node_id` фокуса, `workspace.scope/text` при наличии черновика, историю; мок-ответ с `proposal_ready` показывает diff (удалить/добавить/изменить) и кнопки.
3. «Применить» вызывает обновление `document` ровно один раз, обновляет/очищает согласованные JSON-черновики, не теряет правки других узлов; повторный клик заблокирован.
4. Изменение текста/документа/узла/области/ревизии после ответа (включая A→B→A) делает предложение stale: visible reason, disabled apply, sync guard.
5. Ответ с чужим `node_id`/`base_revision`/`snapshot_token` отклоняется без применения.
6. `needs_clarification`/`validation_failed` показываются как сообщение/ошибка модели, без «пустого» 409 и без изменения текста.
7. Удалённые popup-элементы не упоминаются; старые тесты попапа заменены эквивалентными тестами общего компонента.

Команды:
- `npm --prefix web run typecheck`
- `npm --prefix web test -- --run src/author/adventure/AdventureAssistantPanel.test.tsx src/author/adventure/AdventureGraphEditor.test.tsx src/author/adventure/AdventureJsonEditor...`
- `npm --prefix web run build -- --outDir <scratch>` (не затирая `app/web/dist` без необходимости)
- `git diff --check`

### Этап 3. Удаление legacy и синхронизация контрактов/документации

- Удалить из `app/agents/adventure_editor.py`/`app/api/authoring.py` ветки и модели старых ассистентов: `NodeProposal`, `NodeFieldChange`, `_ModelNodeProposal`, `suggest_node_edits`, `JsonFixContext`, `JsonFixProposal`, `JsonEdit`, `_ModelJsonFix`, `_ground_json_fix`, `suggest_json_fix`, `NodeProposal`-ответы; оставить/вынести в отдельный модуль общие `AssistantSource`/историю/граф-анализ. Удалить неиспользуемые импорты/тесты старых веток, адаптировав ценную защиту в новых тестах.
- Удалить `graph_edit.suggest` из активного AI-контура, если после UI-миграции подтверждено отсутствие вызовов (или явно отметить как отдельный последующий шаг, не оставляя второй подключённый AI-путь).
- Удалить старые localStorage/sessionStorage/store-ссылки, если они есть; проверить `rg` по именам.
- Обновить `docs/architecture.md` и `docs/adventure-v2-authoring.md` (раздел про единый Помощник ИИ, контракт, что ИИ меняет рабочий черновик и не сохраняет ревизию).
- Перегенерировать `web/openapi.json` и `web/src/lib/api.gen.ts`.
- Финальные гонки: backend targeted + `tests/test_contract.py`; frontend typecheck/tests/build; `ruff`; `git diff --check`.
- Финальное консолидированное ревью GPT/Codex в read-only режиме (после всех этапов и исправлений DeepSeek-блокеров).

## 5. Риски и обязательные ограничения

- Не терять несохранённые JSON-тексты: эффективный документ должен включать активный `editor_text`, а применение кандидата — согласовать `jsonDrafts`.
- Не применять устаревшее предложение; stale-check опирается на поколение контекста + эхо сервера, а не только на равенство текста.
- Нельзя откатывать чужие/авторские правки; новые операции освобождают только явно затронутые ими пути.
- Не угадывать сюжетные цели переходов и новые финалы; при неоднозначности — `needs_clarification`.
- Не возвращать модель к генерации полного JSON/произвольных JSON-путей как основному механизму.
- Тесты и проверки — только локальные synthetic-моки; реальные LLM-вызовы не использовать.
- В рабочем дереве есть параллельные незакоммиченные изменения: перед запуском каждого этапа делать снимок затронутых файлов; не откатывать чужие различия; проверять diff этапа отдельно от baseline.
