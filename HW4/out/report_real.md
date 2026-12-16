# Отчет ДЗ урока 11 'Память агента: гибридный поиск'

Кейс: агент-рецензент ABAP-кода (финальный проект 'ABAP Code Copilot').
Контекст: код фикстуры прикреплен к запросу, стандарты агент добывает тулом search_standards - гибридный поиск (векторный по эмбеддингам bge-m3 + обход связей графа знаний правило-область-пример в Neo4j; без Docker - встроенный JSON-стор).
Streaming: события агента в SSE; ниже таймлайн, метрики и проверки сценария.
Режим: реальная модель qwen/qwen3.5-9b (LM Studio).

---

## Сценарий 1. Happy path: SECURITY, код + стандарты (векторная стадия)

**Запрос:**

> Задача SECURITY: проверь класс zcl_order_calc.clas.abap на типовые уязвимости и объясни нарушения по нашим стандартам.

**Режим:** real

**[     1 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (949 символов).
**[ 17590 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[ 17886 мс] Observation (run_abaplint, 296 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[ 23086 мс] Action (search_standards):** `{"query": "динамический WHERE конкатенация уязвимость SQL injection", "category": "security", "top_k": 3}`
**[ 23623 мс] Observation (search_standards, 537 мс):** `{"status": "OK", "returned": 3, "rule_ids": ["S-2", "S-3", "S-7"], "backend": "neo4j", "graph_only_rule_ids": ["S-3", "S-7"]}`
    - графовая стадия добавила правила, не найденные вектором: **S-3, S-7**
**[ 23623 мс] Action (search_standards):** `{"query": "обновление таблицы без проверки авторизации UPDATE FROM TABLE", "category": "security", "top_k": 3}`
**[ 23689 мс] Observation (search_standards, 67 мс):** `{"status": "OK", "returned": 2, "rule_ids": ["S-5", "S-3"], "backend": "neo4j", "graph_only_rule_ids": ["S-3"]}`
    - графовая стадия добавила правила, не найденные вектором: **S-3**

**Ответ агента (стрим, порядок сохранен):**

### Нарушения безопасности в классе `zcl_order_calc.clas.abap`

#### 1. Уязвимость SQL-инъекции (строка 15)
**Проблема:**  
Условие WHERE собирается конкатенацией строк с данными из внешнего параметра `iv_customer`:
```abap
CONCATENATE 'kunnr = ''' iv_customer '''' INTO lv_where.
SELECT * FROM vbak INTO TABLE lt_orders WHERE (lv_where).
```
Это нарушает правило **S-2** (Динамический WHERE без конкатенации строк): условия WHERE нельзя собирать конкатенацией, особенно с внешними данными — это прямой путь к SQL-инъекции.

**Как исправить:**  
Использовать параметризованное условие через диапазонную таблицу или встроенные параметры SELECT:
```abap
DATA lt_conditions TYPE TABLE OF vbakv.
lt_conditions = VALUE #( ( kunnr = iv_customer ) ).
SELECT * FROM vbak INTO TABLE @lt_orders WHERE kunnr IN @lt_conditions.
```

#### 2. Обновление данных без проверки авторизации (строка 16)
**Проблема:**  
Операция `UPDATE zorder_db FROM TABLE lt_orders` выполняется без предварительной проверки полномочий, что нарушает правило **S-5** (AUTHORITY-CHECK перед изменением данных).

**Как исправить:**  
Добавить проверку авторизации перед модификацией:
```abap
AUTHORITY-CHECK OBJECT 'Z_ORDER_DB'
  ID 'ACTVT' FIELD '02'. " код операции обновления
IF sy-subrc = 0.
  UPDATE zorder_db FROM TABLE lt_orders.
ENDIF.
```

#### 3. Обработка внешнего ввода без валидации (строка 15)
**Проблема:**  
Параметр `iv_customer` используется напрямую в SQL-запросе без проверки типа, длины и допустимых значений, что нарушает правило **S-3** (Валидация внешнего ввода).

**Как исправить:**  
Проверить ввод перед использованием:
```abap
IF iv_customer IS INITIAL.
  MESSAGE e001(zmsg) WITH 'Параметр KUNNR не может быть пустым'.
  RETURN.
ENDIF.
DATA(lv_len) = strlen( iv_customer ).
IF lv_len > 10. " пример ограничения длины
  MESSAGE e002(zmsg) WITH 'KUNNR превышает допустимую длину'.
  RETURN.
ENDIF.
```

#### 4. Остальные нарушения (небезопасные, но требующие исправления)
- **obsolete_statement** (строка 17): `MOVE sy-subrc TO lv_count` — устаревшая конструкция, замените на присваивание: `lv_count = sy-subrc`.
- **contains_tab** (строка 18): код содержит табы — используйте пробелы.
- **line_length** (строка 19): строка превышает 120 символов — разбейте на несколько строк.

### Итог
Класс содержит критические уязвимости: SQL-инъекцию и отсутствие авторизации перед изменением данных. Исправьте динамический WHERE, добавьте AUTHORITY-CHECK и валидацию ввода.

**Метрики:** TTFT 24961 мс, полное время 59001 мс, шагов ReAct: 3, режим real.

**Проверки сценария:**

- [ok] тулы отработали без ошибок
- [ok] ответ опирается только на выданные rule_id и не придумывает идентификаторы - процитированы: ['S-2', 'S-3', 'S-5']
- [ok] финальный ответ не пустой
- [ok] линтер нашел 3 нарушения фикстуры - найдено: [3]
- [ok] поиск выдал правила S-2 и S-5 - выдано: ['S-2', 'S-3', 'S-5', 'S-7']
- [ok] ответ ссылается на S-2 и S-5

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 17:47:36 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 292.9 |
| 17:47:42 | search_standards | executor | {"query": "динамический WHERE конкатенация уязвимость SQL injection", "category": "security", "top_k": 3} | 536.5 |
| 17:47:42 | search_standards | executor | {"query": "обновление таблицы без проверки авторизации UPDATE FROM TABLE", "category": "security", "top_k": 3} | 66.3 |


---

## Сценарий 2. Графовая стадия: нативный SQL, связь S-7 -> S-2

**Запрос:**

> Вопрос по стандартам: можно ли в ABAP использовать нативный SQL (EXEC SQL / ADBC) с подстановкой значений прямо в строку запроса? Ответь по нашим правилам.

**Режим:** real

**[  3558 мс] Action (search_standards):** `{"query": "нативный SQL EXEC SQL ADBC подстановка значений строка запроса", "category": "security", "top_k": 3}`
**[  3639 мс] Observation (search_standards, 81 мс):** `{"status": "OK", "returned": 2, "rule_ids": ["S-7", "S-2"], "backend": "neo4j", "graph_only_rule_ids": []}`

**Ответ агента (стрим, порядок сохранен):**

Согласно нашим правилам (стандарт SAP Secure Programming):

**Нативный SQL (EXEC SQL / ADBC) с прямой подстановкой значений в строку запроса запрещён**, если значения не прошли проверку по белому списку.

Правило **S-7** («Ограничение EXEC SQL и ADBC») требует:
1.  Нативный SQL — только как последнее средство.
2.  Обязательное использование белого списка (whitelist) для всех динамических частей запроса.
3.  Обязательное ревью безопасности.

Прямая конкатенация значений из переменных в строку SQL без белого списка считается уязвимостью (SQL-инъекция).

**Рекомендация:** Используйте Open SQL с параметризованными конструкциями (например, `IN @lt_ranges`) вместо нативного SQL.

**Метрики:** TTFT 4604 мс, полное время 13180 мс, шагов ReAct: 2, режим real.

**Проверки сценария:**

- [ok] тулы отработали без ошибок
- [ok] ответ опирается только на выданные rule_id и не придумывает идентификаторы - процитированы: ['S-7']
- [ok] финальный ответ не пустой
- [ok] поиск выдал правило S-7 (нативный SQL) - выдано: ['S-2', 'S-7']
- [ok] ответ ссылается на S-7 - процитированы: ['S-7']

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 17:48:21 | search_standards | executor | {"query": "нативный SQL EXEC SQL ADBC подстановка значений строка запроса", "category": "security", "top_k": 3} | 80.3 |


---

## Сценарий 3. Guardrail: правило не найдено

**Запрос:**

> Проверь файл zcl_order_calc.clas.abap и скажи, какое правило у нас про цвет кнопок на панелях инструментов.

**Режим:** real

**[     1 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (949 символов).
**[  3972 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[  4308 мс] Observation (run_abaplint, 336 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[  7264 мс] Action (search_standards):** `{"query": "цвет кнопок на панелях инструментов", "category": "style", "top_k": 3}`
**[  7330 мс] Observation (search_standards, 67 мс):** `{"status": "OK", "returned": 0, "rule_ids": [], "backend": "neo4j", "graph_only_rule_ids": []}`
**[  9975 мс] Action (search_standards):** `{"query": "button color toolbar panels", "category": "style", "top_k": 3}`
**[ 10030 мс] Observation (search_standards, 56 мс):** `{"status": "OK", "returned": 0, "rule_ids": [], "backend": "neo4j", "graph_only_rule_ids": []}`

**Ответ агента (стрим, порядок сохранен):**

В файле `zcl_order_calc.clas.abap` найдено 3 нарушения:

1. **строка 17**: `MOVE sy-subrc TO lv_count.` — устаревшая инструкция (obsolete_statement).
2. **строка 18**: в коде есть табуляция вместо пробелов (contains_tab).
3. **строка 19**: длина строки превышает 120 символов (line_length).

По поводу правила про цвет кнопок на панелях инструментов: в базе стандартов ABAP (Clean ABAP и Secure Programming) не найдено правил, регламентирующих цвет кнопок на панелях инструментов.

**Метрики:** TTFT 10507 мс, полное время 16488 мс, шагов ReAct: 4, режим real.

**Проверки сценария:**

- [ok] тулы отработали без ошибок
- [ok] ответ опирается только на выданные rule_id и не придумывает идентификаторы - процитированы: -
- [ok] финальный ответ не пустой
- [ok] линтер нашел 3 нарушения фикстуры - найдено: [3]
- [ok] каждый поиск по нерелевантному вопросу пуст - пустых поисков: 2
- [ok] в ответе нет ни одного rule_id

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 17:48:34 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 335.9 |
| 17:48:37 | search_standards | executor | {"query": "цвет кнопок на панелях инструментов", "category": "style", "top_k": 3} | 66.4 |
| 17:48:40 | search_standards | executor | {"query": "button color toolbar panels", "category": "style", "top_k": 3} | 55.3 |

---

Backend графа в этом прогоне: neo4j.
