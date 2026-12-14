# Отчет ДЗ урока 11 'Память агента: гибридный поиск'

Кейс: агент-рецензент ABAP-кода (финальный проект 'ABAP Code Copilot').
Контекст: код фикстуры прикреплен к запросу, стандарты агент добывает тулом search_standards - гибридный поиск (векторный по эмбеддингам bge-m3 + связи графа знаний правило-область-пример в Neo4j; без Docker - встроенный JSON-стор).
Streaming: события агента в SSE; ниже таймлайн и метрики.
Режим: мок-модель (детерминированный прогон).

---

## Сценарий 1. Happy path: SECURITY, код + стандарты (векторная стадия)

**Запрос:**

> Задача SECURITY: проверь класс zcl_order_calc.clas.abap на типовые уязвимости и объясни нарушения по нашим стандартам.

**Режим:** mock

**[     0 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (991 символов).
**[     0 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[   295 мс] Observation (run_abaplint, 295 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[   295 мс] Action (search_standards):** `{"query": "динамический where конкатенация; проверка полномочий перед update", "category": "security", "top_k": 3}`
**[   620 мс] Observation (search_standards, 324 мс):** `{"status": "OK", "returned": 3, "rule_ids": ["S-5", "S-2", "S-3"], "backend": "neo4j", "graph_only_rule_ids": ["S-3"]}`
    - графовая стадия добавила правила, не найденные вектором: **S-3**

**Ответ агента (стрим, порядок сохранен):**

Задача SECURITY по файлу abap_copilot/fixtures/src/zcl_order_calc.clas.abap.
Статический прогон abaplint: clean=false, нарушений 3 
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198
Семантические проверки по своду стандартов (гибридный поиск, правила S-5, S-2, S-3): строка 13, WHERE собран конкатенацией строк - нарушение S-2; строка 15, UPDATE без AUTHORITY-CHECK - нарушение S-5.
Связи графа учтены: S-2 - S-7 (оба правила ограничивают динамический SQL: параметризованный WHERE для Open SQL и белый список для нативного EXEC SQL/ADBC); S-3 - S-2 (динамическое условие WHERE собирается только из проверенного внешнего ввода).
Рекомендация: параметризовать WHERE (диапазон IN itab), добавить AUTHORITY-CHECK перед UPDATE; после правки повторить run_abaplint, патч принимается только при clean=true.

**Метрики:** TTFT 651 мс, полное время 1556 мс, шагов ReAct: 3, режим mock.

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 22:06:21 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 290.7 |
| 22:06:21 | search_standards | executor | {"query": "динамический where конкатенация; проверка полномочий перед update", "category": "security", "top_k": 3} | 323.9 |


---

## Сценарий 2. Графовая стадия: нативный SQL, связь S-7 -> S-2

**Запрос:**

> Вопрос по стандартам: можно ли в ABAP использовать нативный SQL (EXEC SQL / ADBC) с подстановкой значений прямо в строку запроса? Ответь по нашим правилам.

**Режим:** mock

**[     0 мс] Action (search_standards):** `{"query": "нативный SQL EXEC SQL ADBC подстановка значений", "category": "security", "top_k": 3}`
**[    17 мс] Observation (search_standards, 17 мс):** `{"status": "OK", "returned": 2, "rule_ids": ["S-7", "S-2"], "backend": "neo4j", "graph_only_rule_ids": ["S-2"]}`
    - графовая стадия добавила правила, не найденные вектором: **S-2**

**Ответ агента (стрим, порядок сохранен):**

Нативный SQL (EXEC SQL / ADBC) по правилу S-7 допускается только как последнее средство: белый список допустимых значений для всех динамических частей и ревью безопасности.
Через связь графа найдено S-2 (оба правила ограничивают динамический SQL: параметризованный WHERE для Open SQL и белый список для нативного EXEC SQL/ADBC): Динамический WHERE без конкатенации строк.
Подстановка значений прямо в строку запроса запрещена - используйте параметризованные конструкции.

**Метрики:** TTFT 57 мс, полное время 516 мс, шагов ReAct: 2, режим mock.

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 22:06:22 | search_standards | executor | {"query": "нативный SQL EXEC SQL ADBC подстановка значений", "category": "security", "top_k": 3} | 17.0 |


---

## Сценарий 3. Guardrail: правило не найдено

**Запрос:**

> Проверь файл zcl_order_calc.clas.abap и скажи, какое правило у нас про цвет кнопок на панелях инструментов.

**Режим:** mock

**[     0 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (991 символов).
**[     0 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[   302 мс] Observation (run_abaplint, 302 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[   302 мс] Action (search_standards):** `{"query": "цвет кнопок на панели инструментов", "category": "style", "top_k": 3}`
**[   309 мс] Observation (search_standards, 7 мс):** `{"status": "OK", "returned": 0, "rule_ids": [], "backend": "neo4j", "graph_only_rule_ids": []}`

**Ответ агента (стрим, порядок сохранен):**

Прогон линтера по файлу abap_copilot/fixtures/src/zcl_order_calc.clas.abap: clean=false, нарушений 3.
По запросу 'цвет кнопок на панели инструментов' свод стандартов не вернул ни одного правила: правило не найдено. Выдумывать формулировку не буду - при необходимости пополняйте standards.json.

**Метрики:** TTFT 344 мс, полное время 569 мс, шагов ReAct: 3, режим mock.

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 22:06:23 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 301.1 |
| 22:06:23 | search_standards | executor | {"query": "цвет кнопок на панели инструментов", "category": "style", "top_k": 3} | 7.1 |
