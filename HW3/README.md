# HW3: ДЗ модуля 3 «Подключение контекста и streaming» (урок 9)

**Задание:** реализовать передачу контекста и потоковый ответ агента. Шаги: простой источник контекста (файл или API); подключение к агенту; streaming ответа; простой сценарий взаимодействия; зафиксировать архитектуру подключения. Формат сдачи: код + короткое видео/скрин. Дедлайн: 08.12.2026.

**Решение:** продолжение кейса «ABAP Code Copilot» (ДЗ1, ДЗ2). Агент-рецензент получает контекст двумя путями: код проверяемого файла прикрепляется к запросу, стандарты агент добывает сам тулом `search_standards` по файлу `context/standards.json`. Ответ стримится событиями (SSE): контекст, вызовы тулов, токены, метрики. Модель: локальная `qwen/qwen3.5-9b` в LM Studio; есть детерминированный мок-режим для воспроизводимого прогона.

## Запуск

Требования: Python 3.10+ (`pip install -r requirements.txt`), Node.js + abaplint (`npm i -g @abaplint/cli`), для реального режима LM Studio с моделью `qwen/qwen3.5-9b` и запущенным сервером (`lms server start`, модель загружена).

```
python -X utf8 demo.py           # мок-режим: отчет out/report.md, детерминирован
python -X utf8 demo.py --real    # реальная модель: отчет out/report_real.md
python -X utf8 -m uvicorn abap_copilot.server:app --port 8000
                                 # веб-клиент: http://127.0.0.1:8000
```

Скриншоты выполнения в реальном режиме: `out/screenshot_streaming_real.png` (поток токенов, таймлайн тулов), `out/screenshot_done_real.png` (вердикт по правилам S-2, S-5).

## Структура

```
HW\HW3\
├── README.md
├── SOP — search_standards.md     ← порядок работы агента с контекстом и тулами
├── requirements.txt              ← fastapi, uvicorn, httpx
├── context\standards.json        ← шаг 1: источник контекста, 12 карточек правил
├── abap_copilot\
│   ├── context_provider.py       ← шаг 2: keyword-поиск по своду + контракт тулa
│   ├── tools.py                  ← run_abaplint (из ДЗ2) и search_standards
│   ├── runtime.py                ← реестр, валидация, policy, retry, trace + async-обёртка
│   ├── llm.py                    ← LMStudioLLM (стрим) и MockLLM за одним интерфейсом
│   ├── agent.py                  ← шаг 3: ReAct-цикл как генератор событий
│   ├── server.py                 ← SSE /chat/stream и блокирующий /chat
│   └── fixtures\src\zcl_order_calc.clas.abap
├── web\index.html                ← клиент: запрос, таймлайн, поток токенов, Стоп
├── demo.py                       ← шаг 4: два сценария и отчёты
└── out\                          ← report.md, report_real.md, скриншоты
```

## Архитектура подключения контекста

```mermaid
flowchart TD
    U["Запрос пользователя<br/>(вопрос + путь к файлу)"]:::u
    C["build_messages:<br/>system (роль, guardrail) + вопрос<br/>+ код файла блоком ```abap```"]:::c
    S["context/standards.json<br/>12 карточек правил (id, текст, ключевые слова)"]:::s
    P["context_provider.search()<br/>keyword-поиск RU+EN"]:::s
    T1["тул run_abaplint<br/>(из ДЗ2, реальный линтер)"]:::t
    T2["тул search_standards<br/>(контракт как в ДЗ1)"]:::t
    R["runtime: registry → policy →<br/>validator → executor (+retry)"]:::r
    L["LLM: LM Studio qwen3.5-9b<br/>reasoning_effort=none | MockLLM"]:::l

    U --> C
    C --> L
    L -->|"tool_call"| R
    R --> T1
    R --> T2
    T2 --> P
    P --> S
    T1 -->|"observation"| L
    T2 -->|"правила S-2, S-5"| L
    C -.->|"код видим на каждом шаге"| L

    classDef u fill:#e8eaf6,stroke:#3949ab,color:#1f2328
    classDef c fill:#e8f5e9,stroke:#43a047,color:#1f2328
    classDef s fill:#fff3e0,stroke:#fb8c00,color:#1f2328
    classDef t fill:#f3e5f5,stroke:#8e24aa,color:#1f2328
    classDef r fill:#fce4ec,stroke:#c2185b,color:#1f2328
    classDef l fill:#e0f7fa,stroke:#00838f,color:#1f2328
```

## Поток событий (streaming)

```mermaid
sequenceDiagram
    participant W as веб-клиент
    participant SV as FastAPI /chat/stream
    participant A as run_agent (генератор)
    participant M as модель
    participant RT as runtime + тулы

    W->>SV: POST {question, file_path, mode}
    SV->>A: события генератора
    A-->>W: SSE context_attached (код прикреплен, 991 симв.)
    A->>M: шаг 1 (messages + tools)
    M-->>A: tool_call run_abaplint
    A->>RT: run_tool_async (asyncio.to_thread)
    A-->>W: SSE tool_start / tool_end (337 мс, clean=false)
    A->>M: шаг 2 (+observation)
    M-->>A: tool_call search_standards
    A-->>W: SSE tool_end (rule_ids: S-2, S-5)
    A->>M: шаг 3 (+правила)
    M-->>A: текст ответа по токенам
    A-->>W: SSE token x N (TTFT ~7 с, локальная модель)
    A-->>W: SSE done {ttft_ms, total_ms, steps}
    W->>SV: клиент закрыл поток (Стоп)
    SV->>A: is_disconnected → aclose (генерация останавливается)
```

## Что именно попадает в контекст модели

| Элемент | Куда | Объем |
|---|---|---|
| Системный промпт: роль, порядок работы, дисциплина тулов, guardrail | system, каждый шаг | ~900 символов |
| Меню тулов (name, description, JSON Schema) | параметр `tools` запроса | 2 тула |
| Вопрос пользователя | user | как введен |
| Код файла | user, блок ```abap``` | до 8000 символов (фикстура 991) |
| Observations тулов | role=tool, компактный JSON | только findings/counts или правила |
| Найденные правила | observation search_standards | top_k ≤ 3 карточки целиком |

Guardrail вердикта: модель обязана ссылаться только на rule_id из результата `search_standards`; пустой результат = честное «правило не найдено» (сценарий 2 в `demo.py`). Ключевые слова карточек двуязычные (RU+EN), поэтому поиск работает от запросов на обоих языках.

## Соответствие критериям принятия

| Критерий | Где смотреть |
|---|---|
| Реализована передача контекста | `agent.py: build_messages` (код файла), `context_provider.py` + тул `search_standards` (стандарты); событие `context_attached` в `out/report.md`; сценарий 1 находит S-2, S-5 |
| Работает streaming ответа | `server.py: /chat/stream` (SSE), `agent.py: run_agent` (async-генератор токенов/тулов), скриншоты `out/screenshot_*.png`; метрики TTFT/total в отчетах |
| Сценарий воспроизводим | `python -X utf8 demo.py` (мок, детерминированный) и `--real`; два сценария: happy path и «правило не найдено» |

## Ключевые решения

- **Два режима LLM за одним интерфейсом** (`llm.py`): реальный LM Studio (`httpx`, SSE-парсинг, `reasoning_effort="none"` - проверено: Qwen3.5 думает по умолчанию, из способов отключения работает только этот параметр) и мок (текст стримится кусочками по ~30 мс, ответы собираются из реальных observations). Переключение: `LLM_MODE` или поле `mode` запроса.
- **Path containment** (закрывает замечание из ревью ДЗ2): `run_abaplint` принимает только файлы внутри папки проекта. Путь резолвится, разворачивается (`resolve()`) и сравнивается с корнем без учета регистра и слэшей (`normcase`); абсолютные пути и `..`-обходы наружу отвергаются как `semantic_error` до вызова линтера. Ограничение объявлено модели в описании тула и схеме (поле `file_path`), fail-closed.
- **Async без заморозки loop**: executor тула - subprocess до 30 с, retry - `time.sleep`; весь путь вызова завернут в `asyncio.to_thread` (`runtime.py: run_tool_async`), стриминг продолжается параллельно.
- **Отмена при разрыве**: `is_disconnected` в SSE-генераторе + `aclose` генератора агента; начатый шаг тула не прерывается посередине, новые шаги не начинаются.
- **Контракт `search_standards` совпадает с ДЗ1** (query, category, top_k): на ДЗ урока 11 keyword-поиск заменяется векторным (Chroma + bge-m3) без изменения цикла агента.
- **Разделение языков по аудитории** (как в ДЗ2): описания тулов и hints ошибок на английском (читает модель), карточки правил, отчеты и README на русском (читает человек).
- **Блокирующий `/chat` оставлен для сравнения**: тот же ответ одним куском, TTFT = total (экран молчит до конца) - наглядная пара к SSE на лекции 8.
- Замер на стенде (RTX 4060, qwen3.5-9b Q4_K_M целиком на GPU, ~32 ток/с): сценарий 1 - TTFT 7,1 с (4 шага тулов до первого токена), полный ответ 24,8 с; мок - TTFT 0,35 с. Тул `run_abaplint` ~0,3 с, поиск ~1 мс.

## Связь с финальным проектом

- Структура «тулы + runtime + стриминг» совпадает с оркестратором проекта: событие `tool_end` служит точкой guardrail (патч принимается только при `clean=true`).
- `standards.json` - источник данных для векторного RAG урока 11; карточки уже имеют id и категорию, нужные для проверки «вердикт ссылается на существующий rule_id».
- Локальная модель = реализация local-only питча из ДЗ1: код и запросы не покидают машину, что открывает путь к подключению реальных регламентов на работе.

## Окружение проверки

Windows 10, Python 3.13.5 (fastapi 0.165, uvicorn 0.55, httpx 0.28), Node.js 22.16, abaplint 2.120, LM Studio 0.4.30 (llama.cpp CUDA 12), модель `qwen/qwen3.5-9b` Q4_K_M (6,10 GiB на GPU).
