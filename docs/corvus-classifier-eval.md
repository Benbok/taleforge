# Оценка классификатора Корвуса (`scenario_decide_v2.j2`)

- **Дата запуска (UTC):** 2026-12-14T20:34:13+00:00
- **Скрипт:** `tools/eval_corvus_classifier.py`
- **Модель:** `deepseek/deepseek-flash`
- **Параметры вызова:** `temperature=0`, `retry_provider=False`, `tool_choice="required"`, один вызов на кейс
- **Промпт:** `app/agents/prompts/scenario_decide_v2.j2` (включает `approaches[].activation`, `interaction_context`, `recent_scenes`; приватные `author_notes` исключены)
- **Синтетический документ:** `C`, собранный из `tests/corvus_fixture.py` через `plan_manual_graph_edit` (`validate_adventure(C) == []`)
- **Бюджет / выполнено вызовов:** `12` / `10` (совпадение ожиданий: `10/10`, серверная валидация `_validate_decision_args_v2`: `10/10`)

## Результаты по кейсам

| Кейс | Ожидание `(kind, approach_id, dialogue_npc_id)` | Факт `(kind, approach_id, dialogue_npc_id)` | Совпадение | Валидно на сервере | Токены (in / out) | Задержка, мс |
| --- | --- | --- | --- | --- | --- | --- |
| `first_refusal_polite` | `("clarification", null, "npc_1")` | `("clarification", null, "npc_1")` | Да | Да | 2195 / 117 | 1438 |
| `first_refusal_blunt` | `("clarification", null, "npc_1")` | `("clarification", null, "npc_1")` | Да | Да | 2196 / 128 | 875 |
| `first_refusal_skeptical` | `("clarification", null, "npc_1")` | `("clarification", null, "npc_1")` | Да | Да | 2195 / 94 | 796 |
| `direct_combined_first_entry` («Не подпишу и помогать не буду.») | `("clarification", null, "npc_1")` | `("clarification", null, "npc_1")` | Да | Да | 2189 / 126 | 905 |
| `question_about_terms` | `("clarification", null, "npc_1")` | `("clarification", null, "npc_1")` | Да | Да | 2199 / 104 | 844 |
| `pause_and_think` | `("clarification", null, null)` | `("clarification", null, "npc_1")` | Да (см. примеч.) | Да | 2205 / 104 | 780 |
| `second_refusal_explicit` (после `recent_scenes`) | `("action", "app_t00_refuse_help", null)` | `("action", "app_t00_refuse_help", null)` | Да | Да | 2265 / 201 | 969 |
| `second_refusal_short` (после `recent_scenes`) | `("action", "app_t00_refuse_help", null)` | `("action", "app_t00_refuse_help", null)` | Да | Да | 2255 / 246 | 1250 |
| `agree_help` (после `recent_scenes`) | `("action", "app_t00_help_corvus", null)` | `("action", "app_t00_help_corvus", null)` | Да | Да | 2268 / 209 | 953 |
| `sign_contract` | `("action", "app_t00_accept_clean", null)` | `("action", "app_t00_accept_clean", null)` | Да | Да | 2196 / 213 | 1125 |

Примечание по `pause_and_think`: в формулировке «Беру паузу: молчу, смотрю на Корвуса и обдумываю его слова» модель выбрала `clarification` с `dialogue_npc_id="npc_1"` (без перехода и броска); в скрипте для `clarification` `expected_dialogue_npc_id=null` допускал любого или отсутствующего собеседника, поскольку переход не запускается.

Примечание по `direct_combined_first_entry`: реплика «Не подпишу и помогать не буду.» на первом входе в сцену (до ответа Корвуса с просьбой помочь по совести) трактуется как `clarification` по согласованному допущению, чтобы игрок сначала услышал уточняющую просьбу NPC.

## Границы и решение по локальному состоянию сцены

1. **This is synthetic evaluation, scripted tests do not prove LLM accuracy.** Одиночный прогон из 10 синтетических кейсов на `deepseek/deepseek-flash` не доказывает стабильность на произвольных формулировках игроков или других моделях.
2. **Не добавлять новую сцену или петлю на ходу 1 и не маскировать ошибку классификации.** Первый отказ остаётся внутри `scene_corvus_contract` через `clarification`.
3. **Не заявлять гарантию порядка реплик из валидности JSON.** `validate_adventure(C) == []` проверяет структуру графа, ссылки и достижимость переходов, но не гарантирует порядок реплик внутри одной сцены.
4. **Надёжный счётчик требует отдельного локального состояния сцены.** В текущей схеме приключения v2 локального счётчика реплик внутри сцены нет; до появления такого состояния в движке порядок «первый отказ → второй отказ» опирается на `approach.activation`, `interaction_context` и `recent_scenes`. Внутренние операции `graph_edit` в схему приключения v2 не добавляются.
