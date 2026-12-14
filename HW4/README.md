# HW4: ДЗ модуля 4 «Память агента» (урок 11 «Графовая память и сложный контекст»)

**Задание:** реализовать поиск по данным и извлечение связей для повышения точности ответа. Шаги: небольшой набор данных; векторный поиск; хранение связей между объектами; гибридный поиск (по смыслу + по связям); проверка на примере запроса. Формат сдачи: код + пример запроса/ответа. Рекомендуемый дедлайн: 27.12.2026.

**Решение:** продолжение кейса «ABAP Code Copilot» (ДЗ1–ДЗ3). Keyword-поиск по своду стандартов из ДЗ3 заменен гибридным: векторный поиск по эмбеддингам правил (bge-m3 через локальный LM Studio) + обход связей графа знаний «правило → область → пример» (Neo4j 5, векторный индекс и Cypher-обход в одной базе). Контракт тула `search_standards` (query, category, top_k) не изменился - цикл агента из ДЗ3 не тронут, выдача обогатилась полями `related` (связи с обоснованием), `examples` (good/bad сниппеты) и `sources` (provenance: vector|graph).

## Запуск

Требования: Python 3.10+ (`pip install -r requirements.txt`), Node.js + abaplint (`npm i -g @abaplint/cli`), для реального режима LM Studio (`lms server start`) с моделями `qwen/qwen3.5-9b` и `text-embedding-bge-m3` (GGUF Q8_0), для основного режима - Docker с контейнером Neo4j.

```
docker run -d --name hw4-neo4j -p 7474:7474 -p 7687:7687 -e NEO4J_AUTH=neo4j/hw4pass2026 neo4j:5
python -X utf8 seed_graph.py      # векторизация 12 правил + MERGE в граф (идемпотентно)
python -X utf8 demo.py            # мок-режим: отчет out/report.md, детерминирован
python -X utf8 demo.py --real     # реальная модель: отчет out/report_real.md
python -X utf8 -m uvicorn abap_copilot.server:app --port 8000
                                  # веб-клиент: http://127.0.0.1:8000
```

Без Docker: `HW4_GRAPH=json python -X utf8 demo.py` - тот же гибрид на встроенном сторе (кэш векторов + adjacency из `graph_seed.json`), отчет честно помечает backend.

## Структура

```
HW\HW4\
├── README.md
├── SOP — search_standards.md     ← порядок работы агента с гибридным поиском
├── requirements.txt              ← fastapi, uvicorn, httpx + neo4j, numpy
├── seed_graph.py                 ← шаги 1-3 ДЗ: данные → векторизация → MERGE в граф
├── context\
│   ├── standards.json            ← 12 карточек правил (источник данных из ДЗ3, не менялся)
│   ├── graph_seed.json           ← шаг 1 ДЗ: области, RELATED_TO (why), примеры good/bad
│   └── embeddings_cache.json     ← кэш векторов (заполняется seed'ом; мок-режим офлайн)
├── abap_copilot\
│   ├── embeddings.py             ← клиент /v1/embeddings (bge-m3) + файловый кэш
│   ├── graph_store.py            ← гибрид: Neo4jStore | JsonGraphStore, общий алгоритм слияния
│   ├── context_provider.py       ← search() = гибрид; контракт тула прежний
│   ├── tools.py                  ← run_abaplint (из ДЗ2) и search_standards
│   ├── runtime.py                ← реестр, валидация, policy, retry, trace + async-обертка
│   ├── llm.py                    ← LMStudioLLM (стрим) и MockLLM за одним интерфейсом
│   ├── agent.py                  ← ReAct-цикл как генератор событий (из ДЗ3)
│   ├── server.py                 ← SSE /chat/stream и блокирующий /chat
│   └── fixtures\src\zcl_order_calc.clas.abap
├── web\index.html                ← клиент: запрос, таймлайн, поток токенов, Стоп
├── demo.py                       ← три сценария и отчеты (шаг 5 ДЗ)
└── out\                          ← report.md, report_real.md
```

## Схема графа знаний

```mermaid
flowchart LR
    subgraph правила["12 узлов Rule"]
        S2["S-2 Динамический WHERE<br/>без конкатенации"]:::r
        S7["S-7 Ограничение<br/>EXEC SQL и ADBC"]:::r
        S5["S-5 AUTHORITY-CHECK<br/>перед изменением"]:::r
    end
    subgraph области["9 узлов Area"]
        A1["Динамический SQL"]:::a
    end
    subgraph примеры["12 узлов Example"]
        E7B["S-7 bad: значение<br/>в строке запроса"]:::e
        E7G["S-7 good: белый список<br/>перед нативным SQL"]:::e
    end

    S2 --"RELATED_TO<br/>оба про динамический SQL"--> S7
    S2 --"IN_AREA"--> A1
    S7 --"IN_AREA"--> A1
    S7 --"HAS_EXAMPLE"--> E7B
    S7 --"HAS_EXAMPLE"--> E7G
    S5 -.->|"S-3 → S-5: валидация, потом AUTHORITY-CHECK"| S5

    classDef r fill:#e8eaf6,stroke:#3949ab,color:#1f2328
    classDef a fill:#fff3e0,stroke:#fb8c00,color:#1f2328
    classDef e fill:#e8f5e9,stroke:#43a047,color:#1f2328
```

Полный набор: 12 `Rule` (свойство `embedding` - вектор bge-m3, 1024d), 9 `Area`, 12 `Example` (good/bad для 6 правил), 7 `RELATED_TO {why}` (S-2↔S-7, S-3→S-2, S-3→S-5, S-1→S-3, ST-2↔ST-3, ST-4→ST-5, ST-4→ST-7), рёбра `IN_AREA` и `HAS_EXAMPLE`. Идемпотентность - MERGE: `RELATED_TO` мерджится по паре узлов (`SET rel.why` обновляет обоснование), `Example` - по ключу (rule, label).

## Архитектура гибридного поиска

```mermaid
sequenceDiagram
    participant M as модель (ReAct-шаг)
    participant RT as runtime (to_thread)
    participant CP as context_provider.search
    participant EM as embeddings (bge-m3, кэш)
    participant GS as graph_store (Neo4j | JSON)

    M->>RT: tool_call search_standards {query, category, top_k}
    RT->>CP: execute (валидация схемы уже пройдена)
    CP->>EM: embed_texts([query])
    EM-->>CP: вектор запроса (1024d; кэш по sha256 текста)
    CP->>GS: hybrid_search(vec, category, top_k)
    GS->>GS: 1) kNN по vector index (6 кандидатов, порог 0.50)
    GS->>GS: 2) обход RELATED_TO от топ-3 семян (why)
    GS->>GS: 3) слияние: score, provenance, examples
    GS-->>CP: rules + related + examples + backend
    CP-->>RT: observation JSON (compact)
    RT-->>M: observation (guardrail: цитировать только эти rule_id)
```

**Алгоритм слияния** (общий для обоих backend'ов, `graph_store._merge`): правило из векторной выдачи получает score = cosine; сосед по `RELATED_TO`, которого в векторной выдаче нет, получает score = score(семя) × 0.6; правило, найденное обоими каналами, получает буст +0.03 за каждую связь с векторным семенем (не более 2). Порог VECTOR_SIM_FLOOR = 0.50 отсекает нерелевантное: без него векторный поиск всегда возвращает «ближайшее» правило, и сценарий «правило не найдено» невозможен.

**Provenance** попадает в observation (`sources` каждой карточки: vector/graph) и в сводку события `tool_end` (`backend`, `graph_only_rule_ids`) - в отчете видно, какие правила принес вектор, а какие связи графа.

## Что именно попадает в контекст модели

| Элемент | Куда | Объем |
|---|---|---|
| Системный промпт: роль, порядок работы, дисциплина тулов, guardrail | system, каждый шаг | ~900 символов |
| Меню тулов (name, description, JSON Schema) | параметр `tools` запроса | 2 тула |
| Вопрос пользователя | user | как введен |
| Код файла (сценарии 1, 3) | user, блок ```abap``` | до 8000 символов (фикстура 991) |
| Найденные правила | observation search_standards | top_k ≤ 3 карточки + score + sources |
| Связи (related) | observation search_standards | до 4 связей с why |
| Примеры (examples) | observation search_standards | до 6 сниппетов (≤2 на правило) |

Guardrail вердикта прежний: модель обязана ссылаться только на rule_id из результата `search_standards`; правила, найденные через связи, тоже в `rules` - цитировать их разрешено; пустой результат = честное «правило не найдено» (сценарий 3).

## Соответствие критериям принятия

| Критерий ДЗ | Где смотреть |
|---|---|
| Подготовлен небольшой набор данных | `context/standards.json` (12 карточек из ДЗ3) + `context/graph_seed.json` (9 областей, 7 связей с why, 12 good/bad примеров); `seed_graph.py` |
| Работает векторный поиск | `embeddings.py` (bge-m3, кэш) + векторный индекс Neo4j (`graph_store.py: init_schema, hybrid_search`); сценарий 1 находит S-2, S-5 по русскому запросу |
| Хранение связей между объектами | Схема Rule/Area/Example + RELATED_TO{why}, IN_AREA, HAS_EXAMPLE; идемпотентный MERGE в `seed_graph.py`; счетчики узлов в выводе seed |
| Гибридный поиск (смысл + связи) | `graph_store._merge` ( decay 0.6, бонус 0.03, порог 0.50); сценарий 2: вектор находит S-7, связь приносит S-2 (в отчете помечено «графовая стадия») |
| Проверка на примере запроса | `demo.py`: три сценария, таймлайн, метрики; `out/report.md` (мок) и `out/report_real.md` |

## Ключевые решения

- **Один контракт - два механизма** (ДЗ3 → ДЗ4): сигнатура `search_standards` не менялась с ДЗ1; между ДЗ3 и ДЗ4 под ней поменялся только `context_provider.search` (keyword → гибрид). Реагентизация (данные/эмбеддинги/граф) не затронула цикл агента, runtime и веб-клиент.
- **Векторный индекс внутри графовой БД** (урок 11): Neo4j хранит и векторы, и связи - гибрид выполняется в одной базе (kNN-запрос + Cypher-обход), без второго хранилища. Запасной JSON-backend реализует тот же интерфейс без Docker: кэш векторов + adjacency из `graph_seed.json`, общий алгоритм слияния гарантирует идентичную выдачу.
- **Почему bge-m3, а не загруженный nomic v1.5**: проверка 14.12.2026 показала, что nomic плохо ранжирует русский (запрос «проверка полномочий перед обновлением» не нашел правило про AUTHORITY-CHECK; косинусы всех карточек сжаты в полосу 0.7±). bge-m3 (GGUF Q8_0 с Hugging Face, локально) мультиязычная, 1024d.
- **Порог релевантности 0.50**: векторный поиск всегда выдает ближайшего соседа; без порога сценарий «правило не найдено» вырождается. Порог калибровался на запросе «цвет кнопок» (мусорный) против рабочих запросов.
- **Кэш эмбеддингов** (`context/embeddings_cache.json`, ключ sha256(модель+текст), округление 6 знаков): seed обращается к LM Studio один раз; далее мок-режим, JSON-backend и повторные запуски работают офлайн и детерминированно.
- **Идемпотентный seed**: MERGE по ключам узлов и пар связей; повторный запуск не плодит дубли (правило «каждый факт - единственный путь» из лекции 11). Смена модели эмбеддингов детектируется по размерности векторного индекса и метке модели в кэше - с ясной ошибкой, а не молчаливой деградацией.
- **Ошибки инфраструктуры отделены от ошибок модели**: недоступность LM Studio при поиске = `transient_error` (runtime ретраит), недоступность графа = `search_unavailable` (эскалация, не ретраится). Модель не ретраит то, что не может исправить.
- **Guardrail сохранен и усилен**: `related`-правила попадают в `rules`, поэтому цитировать их можно; все остальное по-прежнему запрещено (сценарий 3).
- **Разделение языков по аудитории** (как в ДЗ2/ДЗ3): description тулов и hints на английском (читает модель), карточки, отчеты и README на русском (читает человек).

## Окружение проверки

Windows 10, Python 3.13.5, Docker 29.9 (Neo4j 5 в контейнере hw4-neo4j, порт 7687), LM Studio 0.4.30: `qwen/qwen3.5-9b` Q4_K_M (6.10 GiB GPU) + `text-embedding-bge-m3` Q8_0 (GGUF с Hugging Face, gpustack/bge-m3-GGUF), Node.js 22.16, abaplint 2.120.

## Замер на стенде (14.12.2026, RTX 4060)

- **Поиск**: холодный вызов эмбеддингов ~2.6–3.2 с (новый запрос, JIT-загрузка bge-m3 в LM Studio), повтор по кэшу ~20 мс (виден в мок-отчете, сценарий 1: 356 мс на первый вызов, 20 мс на второй).
- **Мок-режим**: TTFT 0.05–0.75 с, полный ответ 0.5–1.6 с; детерминирован, LM Studio и Docker не нужны (кэш векторов в репозитории).
- **Реальный режим** (qwen3.5-9b, JIT-загрузка модели в первый сценарий): сценарий 1 - TTFT 23 с, полный ответ 50 с (2 поиска: where-конкатенация и AUTHORITY-CHECK, оба по теме); сценарий 2 - TTFT 0.6 с, ответ 41 с (первый английский запрос дал пустую выдачу ниже порога, второй русский нашел S-2 по вектору + S-3 через связь; в ответе цитируются S-7 и S-2); сценарий 3 - TTFT 29 с, ответ 39 с (2 попытки строго по теме вопроса, обе пустые, честное «правило не найдено» - после точечного усиления TOOL DISCIPLINE в системном промпте: до этого модель уходила в чужие темы, чтобы избежать пустой выдачи).
- **Паритет backend'ов**: выдача neo4j и json-стора идентична построчно на контрольном наборе из 5 запросов (включая multi-hop «динамические условия в where» - S-2 по вектору, S-3 и S-7 через связи).
