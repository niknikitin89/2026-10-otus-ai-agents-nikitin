# Отчет ДЗ урока 11 'Память агента: гибридный поиск'

Кейс: агент-рецензент ABAP-кода (финальный проект 'ABAP Code Copilot').
Контекст: код фикстуры прикреплен к запросу, стандарты агент добывает тулом search_standards - гибридный поиск (векторный по эмбеддингам bge-m3 + связи графа знаний правило-область-пример в Neo4j; без Docker - встроенный JSON-стор).
Streaming: события агента в SSE; ниже таймлайн и метрики.
Режим: реальная модель qwen/qwen3.5-9b (LM Studio).

---

## Сценарий 1. Happy path: SECURITY, код + стандарты (векторная стадия)

**Запрос:**

> Задача SECURITY: проверь класс zcl_order_calc.clas.abap на типовые уязвимости и объясни нарушения по нашим стандартам.

**Режим:** real

**[     0 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (991 символов).
**[  5177 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[  5497 мс] Observation (run_abaplint, 320 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[ 10841 мс] Action (search_standards):** `{"query": "динамический where конкатенация SQL injection", "category": "security", "top_k": 3}`
**[ 14039 мс] Observation (search_standards, 3198 мс):** `{"status": "OK", "returned": 3, "rule_ids": ["S-2", "S-3", "S-7"], "backend": "neo4j", "graph_only_rule_ids": ["S-3", "S-7"]}`
    - графовая стадия добавила правила, не найденные вектором: **S-3, S-7**
**[ 14039 мс] Action (search_standards):** `{"query": "authority check before update", "category": "security", "top_k": 3}`
**[ 14297 мс] Observation (search_standards, 258 мс):** `{"status": "OK", "returned": 3, "rule_ids": ["S-5", "S-3", "S-1"], "backend": "neo4j", "graph_only_rule_ids": ["S-1"]}`
    - графовая стадия добавила правила, не найденные вектором: **S-1**

**Ответ агента (стрим, порядок сохранен):**

### Отчёт по безопасности класса `zcl_order_calc`

#### 🔴 Критические нарушения стандартов (Security)

1. **SQL-инъекция через конкатенацию WHERE (S-2)**  
   - **Строка 14**: `CONCATENATE 'kunnr = ''' iv_customer '''' INTO lv_where.`  
     Сборка условия `WHERE` конкатенацией с внешним параметром `iv_customer` нарушает правило **S-2** («Динамический WHERE без конкатенации строк»). Это прямой путь к SQL-инъекции.  
   - **Исправление**: использовать параметризованные конструкции (диапазонные таблицы) или встроенную валидацию значений перед формированием условия.

2. **Отсутствие проверки полномочий перед UPDATE (S-5)**  
   - **Строка 16**: `UPDATE zorder_db FROM TABLE lt_orders.`  
     Операция изменения данных выполняется без предварительной проверки авторизации, что нарушает правило **S-5** («AUTHORITY-CHECK перед изменением данных»).  
   - **Исправление**: добавить `AUTHORITY-CHECK OBJECT 'ZORDER_DB'` (или соответствующий объект) до выполнения `UPDATE`.

3. **Отсутствие валидации внешнего ввода (S-3)**  
   - Параметр `iv_customer` используется без проверки типа, длины и допустимых значений. Нарушает правило **S-3** («Валидация внешнего ввода»).  
   - **Исправление**: добавить проверку формата и диапазона значения перед использованием в SQL.

#### 🟠 Стилевые нарушения (Lint)

1. **Устаревшая конструкция `MOVE` (obsolete_statement)**  
   - **Строка 17**: `MOVE sy-subrc TO lv_count.` — устаревший синтаксис, замените на присваивание: `lv_count = sy-subrc`.

2. **Наличие табуляции в коде (contains_tab)**  
   - **Строка 18**: код содержит табы вместо пробелов. Используйте только пробелы для отступа.

3. **Длина строки > 120 символов (line_length)**  
   - **Строка 19**: комментарий намеренно растянут до 198 символов, что превышает лимит. Разбейте длинные строки или уберите избыточные пробелы.

#### ✅ Рекомендации по исправлению
- Замените конкатенацию `WHERE` на параметризованную выборку через диапазонные таблицы.
- Добавьте `AUTHORITY-CHECK` перед каждым `UPDATE`.
- Валидируйте внешний ввод (`iv_customer`) по типу и диапазону.
- Уберите устаревшие конструкции и табы, приведите код к стилю Clean ABAP.

**Метрики:** TTFT 22951 мс, полное время 50313 мс, шагов ReAct: 3, режим real.

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 22:03:45 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 316.5 |
| 22:03:53 | search_standards | executor | {"query": "динамический where конкатенация SQL injection", "category": "security", "top_k": 3} | 3197.3 |
| 22:03:53 | search_standards | executor | {"query": "authority check before update", "category": "security", "top_k": 3} | 258.2 |


---

## Сценарий 2. Графовая стадия: нативный SQL, связь S-7 -> S-2

**Запрос:**

> Вопрос по стандартам: можно ли в ABAP использовать нативный SQL (EXEC SQL / ADBC) с подстановкой значений прямо в строку запроса? Ответь по нашим правилам.

**Режим:** real

**[  6576 мс] Action (search_standards):** `{"query": "SQL injection prepared statement parameter substitution security", "category": "security", "top_k": 3}`
**[  9351 мс] Observation (search_standards, 2775 мс):** `{"status": "OK", "returned": 0, "rule_ids": [], "backend": "neo4j", "graph_only_rule_ids": []}`
**[ 20586 мс] Action (search_standards):** `{"query": "SQL инъекция динамическая строка запроса безопасность", "category": "security", "top_k": 3}`
**[ 23335 мс] Observation (search_standards, 2749 мс):** `{"status": "OK", "returned": 3, "rule_ids": ["S-2", "S-7", "S-3"], "backend": "neo4j", "graph_only_rule_ids": ["S-3"]}`
    - графовая стадия добавила правила, не найденные вектором: **S-3**

**Ответ агента (стрим, порядок сохранен):**

Нет, использование нативного SQL (EXEC SQL) или ADBC с прямой подстановкой значений в строку запроса **запрещено** правилами безопасности SAP Secure Programming.

Это классический уязвимый шаблон, приводящий к риску SQL-инъекций. Правила требуют использования параметризованных запросов (prepared statements), где значения передаются отдельно от структуры SQL.Поиск по английским терминам не дал результатов. Попробуем поиск на русском языке с акцентом на SQL-инъекции и динамические строки.**Ответ:** Нет, использовать нативный SQL (EXEC SQL / ADBC) с прямой подстановкой значений в строку запроса **нельзя**. Это нарушает правила безопасности.

**Обоснование по правилам:**

1.  **Правило S-7 («Ограничение EXEC SQL и ADBC»):** Нативный SQL допускается только как последнее средство. Для всех динамических частей запроса требуется белый список допустимых значений и обязательное ревью безопасности. Прямая подстановка (concatenation) без белого списка запрещена.
2.  **Правило S-2 («Динамический WHERE без конкатенации»):** Запрещает собирать условия WHERE конкатенацией строк с данными из внешних источников из-за риска SQL-инъекции.

**Рекомендация:** Используйте параметризованные конструкции Open SQL (диапазоны, таблицы условий) или для нативного SQL — только после строгой валидации значений по белому списку (правило S-3).

**Метрики:** TTFT 555 мс, полное время 40761 мс, шагов ReAct: 3, режим real.

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 22:04:39 | search_standards | executor | {"query": "SQL injection prepared statement parameter substitution security", "category": "security", "top_k": 3} | 2774.8 |
| 22:04:53 | search_standards | executor | {"query": "SQL инъекция динамическая строка запроса безопасность", "category": "security", "top_k": 3} | 2748.7 |


---

## Сценарий 3. Guardrail: правило не найдено

**Запрос:**

> Проверь файл zcl_order_calc.clas.abap и скажи, какое правило у нас про цвет кнопок на панелях инструментов.

**Режим:** real

**[     0 мс] Контекст подключен:** `abap_copilot/fixtures/src/zcl_order_calc.clas.abap` (991 символов).
**[  3559 мс] Action (run_abaplint):** `{"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}`
**[  3883 мс] Observation (run_abaplint, 325 мс):** `{"status": "OK", "clean": false, "total": 3, "by_severity": {"error": 2, "warning": 1}}`
**[  6864 мс] Action (search_standards):** `{"query": "цвет кнопок на панелях инструментов", "category": "style", "top_k": 3}`
**[  9953 мс] Observation (search_standards, 3088 мс):** `{"status": "OK", "returned": 0, "rule_ids": [], "backend": "neo4j", "graph_only_rule_ids": []}`
**[ 19352 мс] Action (search_standards):** `{"query": "tool palette button color", "category": "style", "top_k": 3}`
**[ 22031 мс] Observation (search_standards, 2679 мс):** `{"status": "OK", "returned": 0, "rule_ids": [], "backend": "neo4j", "graph_only_rule_ids": []}`

**Ответ агента (стрим, порядок сохранен):**

В предоставленном коде **нет правил**, касающихся цвета кнопок на панелях инструментов.

**Почему:**
1.  В файле `zcl_order_calc.clas.abap` реализован класс для чтения заказов (`read_orders`). Панели инструментов (Tool Palettes) и кнопки в них относятся к области разработки GUI/Dialogs или динамических программ, а не к бизнес-логике обработки данных.
2.  Поиск по стандартам ABAP (как на русском, так и на английском) по теме "цвет кнопок" не вернул ни одного правила. В Clean ABAP и Secure Programming нет стандарта, который бы предписывал конкретный цвет для кнопок на панелях инструментов.

**Нашли в коде следующие нарушения:**
*   **Line 17 (Error):** `MOVE` — устаревшая конструкция (obsolete_statement).
*   **Line 18 (Warning):** Наличие табуляции (contains_tab).
*   **Line 19 (Error):** Длина строки превышает 120 символов (line_length).

**Метрики:** TTFT 29445 мс, полное время 38613 мс, шагов ReAct: 4, режим real.

**Trace вызовов тулов:**

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 22:05:14 | run_abaplint | executor | {"file_path": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 324.0 |
| 22:05:20 | search_standards | executor | {"query": "цвет кнопок на панелях инструментов", "category": "style", "top_k": 3} | 3087.8 |
| 22:05:32 | search_standards | executor | {"query": "tool palette button color", "category": "style", "top_k": 3} | 2678.6 |
