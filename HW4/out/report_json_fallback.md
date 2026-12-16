# Отчет ДЗ урока 11 'Память агента: гибридный поиск'

Кейс: агент-рецензент ABAP-кода (финальный проект 'ABAP Code Copilot').
Контекст: код фикстуры прикреплен к запросу, стандарты агент добывает тулом search_standards - гибридный поиск (векторный по эмбеддингам bge-m3 + обход связей графа знаний правило-область-пример в Neo4j; без Docker - встроенный JSON-стор).
Streaming: события агента в SSE; ниже таймлайн, метрики и проверки сценария.
Режим: мок-модель (детерминированный прогон).

---

## Сценарий 1. Happy path: SECURITY, код + стандарты (векторная стадия)

**Запрос:**

> Задача SECURITY: проверь класс zcl_order_calc.clas.abap на типовые уязвимости и объясни нарушения по нашим стандартам.

**Режим:** mock

**[     0 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (949 символов).
**[     0 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[   272 мс] Observation (run_abaplint, 272 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[   273 мс] Action (search_standards):** `{"query": "динамический where конкатенация; проверка полномочий перед update", "category": "security", "top_k": 3}`
**[   276 мс] Observation (search_standards, 3 мс):** `{"status": "OK", "returned": 3, "rule_ids": ["S-5", "S-2", "S-3"], "backend": "json", "graph_only_rule_ids": ["S-3"]}`
    - графовая стадия добавила правила, не найденные вектором: **S-3**

**Ответ агента (стрим, порядок сохранен):**

Задача SECURITY по файлу abap_copilot/fixtures/src/zcl_order_calc.clas.abap.
Статический прогон abaplint: clean=false, нарушений 3 
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198
Семантические проверки по своду стандартов (гибридный поиск, правила S-5, S-2, S-3).
Строка 13, WHERE собран конкатенацией строк - нарушение S-2.
Строка 15, UPDATE без AUTHORITY-CHECK - нарушение S-5.
Связи графа учтены: S-3 - S-2 (динамическое условие WHERE собирается только из проверенного внешнего ввода); S-3 - S-5 (перед изменением данных: сначала валидация ввода, затем AUTHORITY-CHECK).
Рекомендация: параметризовать WHERE (диапазон IN itab), добавить AUTHORITY-CHECK перед UPDATE; после правки повторить run_abaplint, патч принимается только при clean=true.

**Метрики:** TTFT 308 мс, полное время 1091 мс, шагов ReAct: 3, режим mock.

**Проверки сценария:**

- [ok] тулы отработали без ошибок
- [ok] ответ опирается только на выданные rule_id и не придумывает идентификаторы - процитированы: ['S-2', 'S-3', 'S-5']
- [ok] финальный ответ не пустой
- [ok] линтер нашел 3 нарушения фикстуры - найдено: [3]
- [ok] поиск выдал правила S-2 и S-5 - выдано: ['S-2', 'S-3', 'S-5']
- [ok] ответ ссылается на S-2 и S-5

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 17:47:04 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 268.9 |
| 17:47:04 | search_standards | executor | {"query": "динамический where конкатенация; проверка полномочий перед update", "category": "security", "top_k": 3} | 2.8 |


---

## Сценарий 2. Графовая стадия: нативный SQL, связь S-7 -> S-2

**Запрос:**

> Вопрос по стандартам: можно ли в ABAP использовать нативный SQL (EXEC SQL / ADBC) с подстановкой значений прямо в строку запроса? Ответь по нашим правилам.

**Режим:** mock

**[     0 мс] Action (search_standards):** `{"query": "нативный SQL EXEC SQL ADBC подстановка значений", "category": "security", "top_k": 3}`
**[     1 мс] Observation (search_standards, 1 мс):** `{"status": "OK", "returned": 2, "rule_ids": ["S-7", "S-2"], "backend": "json", "graph_only_rule_ids": ["S-2"]}`
    - графовая стадия добавила правила, не найденные вектором: **S-2**

**Ответ агента (стрим, порядок сохранен):**

Нативный SQL (EXEC SQL / ADBC) по правилу S-7 допускается только как последнее средство: белый список допустимых значений для всех динамических частей и ревью безопасности.
Через связь графа найдено S-2 (оба правила ограничивают динамический SQL: параметризованный WHERE для Open SQL и белый список для нативного EXEC SQL/ADBC): Динамический WHERE без конкатенации строк.
Подстановка значений прямо в строку запроса запрещена - используйте параметризованные конструкции.

**Метрики:** TTFT 33 мс, полное время 468 мс, шагов ReAct: 2, режим mock.

**Проверки сценария:**

- [ok] тулы отработали без ошибок
- [ok] ответ опирается только на выданные rule_id и не придумывает идентификаторы - процитированы: ['S-2', 'S-7']
- [ok] финальный ответ не пустой
- [ok] поиск выдал правило S-7 (нативный SQL) - выдано: ['S-2', 'S-7']
- [ok] ответ ссылается на S-7 - процитированы: ['S-2', 'S-7']
- [ok] S-2 найден только через связь графа (S-7 -> S-2) - найдено только связью: ['S-2']

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 17:47:05 | search_standards | executor | {"query": "нативный SQL EXEC SQL ADBC подстановка значений", "category": "security", "top_k": 3} | 0.5 |


---

## Сценарий 3. Guardrail: правило не найдено

**Запрос:**

> Проверь файл zcl_order_calc.clas.abap и скажи, какое правило у нас про цвет кнопок на панелях инструментов.

**Режим:** mock

**[     1 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (949 символов).
**[     1 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[   284 мс] Observation (run_abaplint, 283 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[   284 мс] Action (search_standards):** `{"query": "цвет кнопок на панели инструментов", "category": "style", "top_k": 3}`
**[   285 мс] Observation (search_standards, 1 мс):** `{"status": "OK", "returned": 0, "rule_ids": [], "backend": "json", "graph_only_rule_ids": []}`

**Ответ агента (стрим, порядок сохранен):**

Прогон линтера по файлу abap_copilot/fixtures/src/zcl_order_calc.clas.abap: clean=false, нарушений 3.
По запросу 'цвет кнопок на панели инструментов' свод стандартов не вернул ни одного правила: правило не найдено. Выдумывать формулировку не буду - при необходимости пополняйте standards.json.

**Метрики:** TTFT 327 мс, полное время 527 мс, шагов ReAct: 3, режим mock.

**Проверки сценария:**

- [ok] тулы отработали без ошибок
- [ok] ответ опирается только на выданные rule_id и не придумывает идентификаторы - процитированы: -
- [ok] финальный ответ не пустой
- [ok] линтер нашел 3 нарушения фикстуры - найдено: [3]
- [ok] каждый поиск по нерелевантному вопросу пуст - пустых поисков: 1
- [ok] в ответе нет ни одного rule_id

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 17:47:06 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 281.9 |
| 17:47:06 | search_standards | executor | {"query": "цвет кнопок на панели инструментов", "category": "style", "top_k": 3} | 0.7 |

---

Backend графа в этом прогоне: json.
