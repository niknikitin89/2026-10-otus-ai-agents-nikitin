# Отчет ДЗ3 'Подключение контекста и streaming'

Кейс: агент-рецензент ABAP-кода (финальный проект 'ABAP Code Copilot').
Контекст: код фикстуры прикреплен к запросу, стандарты агент добывает тулом search_standards (файл context/standards.json, keyword-поиск).
Streaming: события агента в SSE; ниже таймлайн и метрики.
Режим: мок-модель (детерминированный прогон).

---

## Сценарий 1. Happy path: SECURITY, код + стандарты

**Запрос:**

> Задача SECURITY: проверь класс zcl_order_calc.clas.abap на типовые уязвимости и объясни нарушения по нашим стандартам.

**Режим:** mock

**[     0 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (991 символов).
**[     0 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[   296 мс] Observation (run_abaplint, 295 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[   296 мс] Action (search_standards):** `{"query": "динамический where конкатенация; проверка полномочий перед update", "category": "security", "top_k": 3}`
**[   296 мс] Observation (search_standards, 1 мс):** `{"status": "OK", "returned": 2, "rule_ids": ["S-2", "S-5"]}`

**Ответ агента (стрим, порядок сохранен):**

Задача SECURITY по файлу abap_copilot/fixtures/src/zcl_order_calc.clas.abap.
Статический прогон abaplint: clean=false, нарушений 3 
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198
Семантические проверки по своду стандартов (правила из search_standards): строка 13, WHERE собран конкатенацией строк - нарушение S-2; строка 15, UPDATE без AUTHORITY-CHECK - нарушение S-5.
Рекомендация: параметризовать WHERE (диапазон IN itab), добавить AUTHORITY-CHECK перед UPDATE; после правки повторить run_abaplint, патч принимается только при clean=true.

**Метрики:** TTFT 330 мс, полное время 858 мс, шагов ReAct: 3, режим mock.

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 22:13:35 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 292.7 |
| 22:13:35 | search_standards | executor | {"query": "динамический where конкатенация; проверка полномочий перед update", "category": "security", "top_k": 3} | 0.4 |


---

## Сценарий 2. Guardrail: правило не найдено

**Запрос:**

> Проверь файл zcl_order_calc.clas.abap и скажи, какое правило у нас про цвет кнопок на панелях инструментов.

**Режим:** mock

**[     0 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (991 символов).
**[     0 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[   321 мс] Observation (run_abaplint, 321 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[   321 мс] Action (search_standards):** `{"query": "цвет кнопок на панели инструментов", "category": "style", "top_k": 3}`
**[   321 мс] Observation (search_standards, 0 мс):** `{"status": "OK", "returned": 0, "rule_ids": []}`

**Ответ агента (стрим, порядок сохранен):**

Прогон линтера по файлу abap_copilot/fixtures/src/zcl_order_calc.clas.abap: clean=false, нарушений 3.
По запросу 'цвет кнопок на панели инструментов' свод стандартов не вернул ни одного правила: правило не найдено. Выдумывать формулировку не буду - при необходимости пополняйте standards.json.

**Метрики:** TTFT 353 мс, полное время 555 мс, шагов ReAct: 3, режим mock.

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 22:13:36 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 319.3 |
| 22:13:36 | search_standards | executor | {"query": "цвет кнопок на панели инструментов", "category": "style", "top_k": 3} | 0.2 |
