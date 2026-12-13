# Документы Taleforge

Проектные документы игры и мира «Эхо Левиафанов». Если текст расходится с кодом или пакетом `content/echo-leviathans/`, прав канон мира, а данные пакета подтягиваются к нему.

## Приложение

- [Карта архитектуры](architecture.md) — текущее устройство приложения: подсистемы, точки входа и сквозные сценарии.
- [Формат приключений v2](adventure-v2-authoring.md) — как проектировать сюжетный граф: модель исполнения, четыре исхода хода, жёсткие инварианты валидатора, паттерны вариативности и границы невозможного.

- [tz-ai-master.md](tz-ai-master.md) — техническое задание «AI-Мастер»: архитектура, правила, инструменты мастера, память, пакеты контента. Копия документа из Claude Docs (ревизия 42).
- [campaign-preparation.md](campaign-preparation.md) — подготовка кампании: анкета, сюжетный каркас, вступление, характер мастера.
- [Адаптация истории](superpowers/specs/2026-10-12-master-narrative-adaptation-design.md) — проект архитектуры творческого мастера: развитие решений игроков, локальная адаптация, режиссёр, канон, нити и изолируемые контракты.
- [План адаптации истории](superpowers/plans/2026-10-12-master-narrative-adaptation.md) — реализация по проверяемым поставкам: первый игровой срез, устойчивый режиссёр, адаптивные модули и приёмка.
- [Исправления после ревью адаптации](superpowers/plans/2026-10-12-master-narrative-adaptation-fixes.md) — подтверждённые дефекты, порядок исправлений, регрессионные тесты и оставшиеся проверки Gate D.
- [master-narrative-adaptation.md](master-narrative-adaptation.md) — мастер-адаптация сюжета (Gates A–D): режимы, локальные слоты, защита исходов, фронты, безопасность и метрики качества.
- [world-objects-stage0.md](world-objects-stage0.md) — **этап 0 системы игровых объектов**: точная схема хранения, жизненный цикл, операции, сюжетные ограничения, совместимость с картой.
- [world-objects-stage0-verification.md](world-objects-stage0-verification.md) — тестовая матрица, архитектурные риски и декомпозиция будущих PR.
- [world-objects-foundation.md](world-objects-foundation.md) — **World Objects, этап 1**: таблицы хранения, миграция и совместимое чтение старых предметов.
- [item-catalog-audit.md](item-catalog-audit.md) — аудит библиотеки предметов и таблиц добычи: покрытие, `canon/proposal`, редкость и требования к генерации.
- [interface-stage7.md](interface-stage7.md) — план этапа 7 «Интерфейс». Макеты экранов лежат в [stage7/](stage7/).
- [stage8/](stage8/) — снимки этапа 8 «Офлайн и голосования»: переподключение, голосование, игра за ушедшего, возврат со сводкой. Как устроено — в конце раздела 11 [ТЗ](tz-ai-master.md).
- [ai-players-stage9.md](ai-players-stage9.md) — план этапа 9 «ИИ-игроки и живой характер» и как сделана часть 9а; снимки — [stage9/](stage9/).
- [audio-mixer.md](audio-mixer.md) — звуковой микшер ИИ-мастера: слои, библиотека `audio/`, инструменты, синхронизация. Треки для подготовки — [audio-tracklist.md](audio-tracklist.md).
- [location-maps-delivery1.md](location-maps-delivery1.md) — генерация локаций, поставка 1: blueprint, геометрия и переходы.
- [location-maps-delivery2.md](location-maps-delivery2.md) — генеративные карты локаций, поставка 2: визуальная SVG-карта, память героев и переходы на карте.
- [location-maps-delivery3.md](location-maps-delivery3.md) — генеративные карты локаций, поставка 3: каркас, модель структуры, первая сцена и учёт расходов.

## Мир «Эхо Левиафанов»

- [setting/echo-leviathans-canon.md](setting/echo-leviathans-canon.md) — **канон мира**, главный документ.
- [setting/echo-leviathans-rules.md](setting/echo-leviathans-rules.md) — правила сеттинга поверх SRD 5.1.
- [setting/echo-leviathans-races.md](setting/echo-leviathans-races.md) — Кормчие и Отзвучные.
- [setting/locations.md](setting/locations.md) — карта и опорные туши.
- [setting/items.md](setting/items.md) — предметы, магия и сокровища.
- [setting/living-lore.md](setting/living-lore.md) — как решения игроков меняют лор внутри кампании.
- [setting/open-questions.md](setting/open-questions.md) — вопросы по миру и ответы Arty.

История (не канон):

- [setting/echo-leviathans-draft.md](setting/echo-leviathans-draft.md) — исходный черновик Arty, не редактируется.
- [setting/echo-leviathans-review.md](setting/echo-leviathans-review.md) — разбор черновика.

В обоих файлах «Матрица» — старое имя Резонанса (переименован 2026-09-28).
- [master-resolution.md](master-resolution.md) — внебоевой фолбек, творческие решения, атомарные последствия и диагностика.
