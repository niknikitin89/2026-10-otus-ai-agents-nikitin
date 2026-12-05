# Отчёт ДЗ 'Инструменты агента': tool run_abaplint

Кейс: агент-рецензент ABAP-кода (финальный проект 'ABAP Code Copilot'), задача SECURITY по классу ZCL_ORDER_CALC.
Модель имитируется MockLLM (детерминированные сценарии), executor вызывает реальный abaplint. Ошибки обрабатываются по классам из лекции 6.

## Как модель видит интерфейс тула (system prompt)

```json
{
 "run_abaplint": {
  "description": "Runs the abaplint static linter on a single ABAP file and returns a compact JSON report of violations. WHEN TO USE: in REVIEW, FIX and SECURITY tasks run it first, before semantic analysis; also use it to validate a generated patch before returning it to the user (a patch is accepted only after a clean run). WHEN NOT TO USE: for EXPLAIN tasks (code explanation needs no lint); do not repeat the call with identical arguments and file content, the result is deterministic. WHAT IT RETURNS: JSON with the violation list (rule_id, severity, line, message), counts and a clean flag; read-only, does not modify the file or any other state. CONSTRAINTS: PATH CONTAINMENT - only files inside the project folder are accepted, absolute paths or '..' traversals outside the project root are rejected (semantic_error); requires abaplint installed (Node.js); the file must follow the abapGit naming convention '<object name>.<object type>.abap' (e.g. zcl_order_calc.clas.abap); a run takes up to 30 seconds.",
  "parameters": {
   "$schema": "https://json-schema.org/draft/2020-12/schema",
   "title": "run_abaplint: arguments schema",
   "description": "Input contract for the 'run_abaplint' tool: one static abaplint run over a single ABAP file. Strict contract: required fields, enum, ranges, additional properties forbidden. Descriptions are in English because the model reads this schema on every call; human-facing documents are kept in Russian.",
   "type": "object",
   "additionalProperties": false,
   "required": [
    "file_path",
    "severity",
    "max_findings"
   ],
   "properties": {
    "file_path": {
     "type": "string",
     "minLength": 1,
     "description": "Path to the ABAP file to check, relative to the homework root. PATH CONTAINMENT: the path must resolve inside the homework folder; absolute paths and '..' traversals outside it are rejected. The file name must follow the abapGit convention '<object name>.<object type>.abap', e.g. zcl_order_calc.clas.abap."
    },
    "severity": {
     "type": "string",
     "enum": [
      "error",
      "warning",
      "all"
     ],
     "description": "Output filter: 'error' returns Error-severity issues only, 'warning' Warning only, 'all' everything. The clean flag in the result reflects the full run and does not depend on this filter."
    },
    "max_findings": {
     "type": "integer",
     "minimum": 1,
     "maximum": 50,
     "description": "Maximum number of findings in the response. If there are more, the response is truncated (truncated = true); the full count is in total."
    }
   }
  }
 }
}
```

## Пример компактного result format

```json
{
 "status": "OK",
 "file": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
 "clean": false,
 "total": 3,
 "returned": 3,
 "truncated": false,
 "total_by_severity": {
  "error": 2,
  "warning": 1
 },
 "findings": [
  {
   "rule_id": "obsolete_statement",
   "severity": "Error",
   "line": 17,
   "message": "Statement \"MOVE\" is obsolete"
  },
  {
   "rule_id": "contains_tab",
   "severity": "Warning",
   "line": 18,
   "message": "Code should not contain tabs"
  },
  {
   "rule_id": "line_length",
   "severity": "Error",
   "line": 19,
   "message": "Reduce line length to max 120, currently 198"
  }
 ]
}
```

## Классы ошибок тула

| класс | правило |
|---|---|
| validation_error | Аргументы не соответствуют схеме (нет required, лишнее поле, enum, тип, диапазон). Отсекается runtime до вызова executor. Не ретраится, модель исправляет аргументы. |
| semantic_error | Аргументы валидны по схеме, но файл не существует, не является .abap, нарушает конвенцию именования abapGit или лежит вне папки проекта (path containment: пути за пределами корня ДЗ, включая абсолютные и с '..', отвергаются). Не ретраится, модель исправляет аргументы. |
| lint_unavailable | abaplint не установлен или не найден по пути ABAPLINT_BIN. Не ретраится, эскалация человеку. |
| transient_error | Превышено время ожидания прогона линтера. Временная ошибка: runtime выполняет retry с backoff, модели ничего исправлять не нужно. |
| lint_output_error | Вывод линтера не разобран как JSON или содержит generic_error. Не ретраится, эскалация человеку. |

---

## Сценарий 1. happy path: SECURITY, чистый цикл Reason-Act-Observe

**Request:**

> Задача SECURITY: проверь класс zcl_order_calc.clas.abap на типовые уязвимости и соответствие стандартам.

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "OK",
 "file": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
 "clean": false,
 "total": 3,
 "returned": 3,
 "truncated": false,
 "total_by_severity": {
  "error": 2,
  "warning": 1
 },
 "findings": [
  {
   "rule_id": "obsolete_statement",
   "severity": "Error",
   "line": 17,
   "message": "Statement \"MOVE\" is obsolete"
  },
  {
   "rule_id": "contains_tab",
   "severity": "Warning",
   "line": 18,
   "message": "Code should not contain tabs"
  },
  {
   "rule_id": "line_length",
   "severity": "Error",
   "line": 19,
   "message": "Reduce line length to max 120, currently 198"
  }
 ]
}
```

**Final Answer:**

Задача SECURITY по классу ZCL_ORDER_CALC.
Статический прогон abaplint: clean=false, всего нарушений 3 (Error: 2, Warning: 1)
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198.
Семантические проверки (вне ответственности линтера, анализ агента): строка 13, WHERE собран конкатенацией строк: нарушение правила S-2; строка 15, UPDATE без AUTHORITY-CHECK: нарушение правила S-5.
Рекомендация: параметризованный WHERE и проверка полномочий перед UPDATE; после правки повторить run_abaplint, патч принимается только при clean=true.
Приоритет правок по линтеру: obsolete_statement (строка 17, Error), contains_tab (строка 18, Warning), line_length (строка 19, Error).


---

## Сценарий 2. validation_error: забыто required поле, модель исправляет

**Request:**

> Проверь файл zcl_order_calc.clas.abap.

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "ERROR",
 "error_class": "validation_error",
 "message": "arguments do not match schema",
 "hint": "missing required field 'severity'"
}
```

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "OK",
 "file": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
 "clean": false,
 "total": 3,
 "returned": 3,
 "truncated": false,
 "total_by_severity": {
  "error": 2,
  "warning": 1
 },
 "findings": [
  {
   "rule_id": "obsolete_statement",
   "severity": "Error",
   "line": 17,
   "message": "Statement \"MOVE\" is obsolete"
  },
  {
   "rule_id": "contains_tab",
   "severity": "Warning",
   "line": 18,
   "message": "Code should not contain tabs"
  },
  {
   "rule_id": "line_length",
   "severity": "Error",
   "line": 19,
   "message": "Reduce line length to max 120, currently 198"
  }
 ]
}
```

**Final Answer:**

Ошибка первого вызова исправлена, повторный прогон выполнен. Результат: clean=false, всего нарушений 3 (Error: 2, Warning: 1)
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198.


---

## Сценарий 3. validation_error: severity вне enum

**Request:**

> Проверь файл zcl_order_calc.clas.abap.

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "urgent", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "ERROR",
 "error_class": "validation_error",
 "message": "arguments do not match schema",
 "hint": "field 'severity' must be one of: error, warning, all, got 'urgent'"
}
```

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "OK",
 "file": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
 "clean": false,
 "total": 3,
 "returned": 3,
 "truncated": false,
 "total_by_severity": {
  "error": 2,
  "warning": 1
 },
 "findings": [
  {
   "rule_id": "obsolete_statement",
   "severity": "Error",
   "line": 17,
   "message": "Statement \"MOVE\" is obsolete"
  },
  {
   "rule_id": "contains_tab",
   "severity": "Warning",
   "line": 18,
   "message": "Code should not contain tabs"
  },
  {
   "rule_id": "line_length",
   "severity": "Error",
   "line": 19,
   "message": "Reduce line length to max 120, currently 198"
  }
 ]
}
```

**Final Answer:**

Ошибка первого вызова исправлена, повторный прогон выполнен. Результат: clean=false, всего нарушений 3 (Error: 2, Warning: 1)
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198.


---

## Сценарий 4. validation_error: лишнее поле (additionalProperties: false)

**Request:**

> Проверь файл zcl_order_calc.clas.abap.

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20, "priority": "high"}}`

**Observation:**

```json
{
 "status": "ERROR",
 "error_class": "validation_error",
 "message": "arguments do not match schema",
 "hint": "unexpected field 'priority' (additionalProperties: false)"
}
```

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "OK",
 "file": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
 "clean": false,
 "total": 3,
 "returned": 3,
 "truncated": false,
 "total_by_severity": {
  "error": 2,
  "warning": 1
 },
 "findings": [
  {
   "rule_id": "obsolete_statement",
   "severity": "Error",
   "line": 17,
   "message": "Statement \"MOVE\" is obsolete"
  },
  {
   "rule_id": "contains_tab",
   "severity": "Warning",
   "line": 18,
   "message": "Code should not contain tabs"
  },
  {
   "rule_id": "line_length",
   "severity": "Error",
   "line": 19,
   "message": "Reduce line length to max 120, currently 198"
  }
 ]
}
```

**Final Answer:**

Ошибка первого вызова исправлена, повторный прогон выполнен. Результат: clean=false, всего нарушений 3 (Error: 2, Warning: 1)
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198.


---

## Сценарий 5. semantic_error: файл не существует

**Request:**

> Проверь файл zcl_order_calc.clas.abap.

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/no_such_class.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "ERROR",
 "error_class": "semantic_error",
 "message": "file not found: abaplint_tool/fixtures/src/no_such_class.clas.abap",
 "hint": "check the file path; sample files live under abaplint_tool/fixtures/src/"
}
```

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "OK",
 "file": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
 "clean": false,
 "total": 3,
 "returned": 3,
 "truncated": false,
 "total_by_severity": {
  "error": 2,
  "warning": 1
 },
 "findings": [
  {
   "rule_id": "obsolete_statement",
   "severity": "Error",
   "line": 17,
   "message": "Statement \"MOVE\" is obsolete"
  },
  {
   "rule_id": "contains_tab",
   "severity": "Warning",
   "line": 18,
   "message": "Code should not contain tabs"
  },
  {
   "rule_id": "line_length",
   "severity": "Error",
   "line": 19,
   "message": "Reduce line length to max 120, currently 198"
  }
 ]
}
```

**Final Answer:**

Ошибка первого вызова исправлена, повторный прогон выполнен. Результат: clean=false, всего нарушений 3 (Error: 2, Warning: 1)
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198.


---

## Сценарий 6. semantic_error: имя файла вне конвенции abapGit

**Request:**

> Проверь файл zcl_order_calc.clas.abap.

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "ERROR",
 "error_class": "semantic_error",
 "message": "file name does not follow abapGit convention: zcl_order_calc.abap",
 "hint": "rename the file to '<object name>.<object type>.abap', e.g. zcl_order_calc.clas.abap"
}
```

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "OK",
 "file": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
 "clean": false,
 "total": 3,
 "returned": 3,
 "truncated": false,
 "total_by_severity": {
  "error": 2,
  "warning": 1
 },
 "findings": [
  {
   "rule_id": "obsolete_statement",
   "severity": "Error",
   "line": 17,
   "message": "Statement \"MOVE\" is obsolete"
  },
  {
   "rule_id": "contains_tab",
   "severity": "Warning",
   "line": 18,
   "message": "Code should not contain tabs"
  },
  {
   "rule_id": "line_length",
   "severity": "Error",
   "line": 19,
   "message": "Reduce line length to max 120, currently 198"
  }
 ]
}
```

**Final Answer:**

Ошибка первого вызова исправлена, повторный прогон выполнен. Результат: clean=false, всего нарушений 3 (Error: 2, Warning: 1)
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198.


---

## Сценарий 7. lint_unavailable: нет бинарника, эскалация человеку

**Request:**

> Проверь файл zcl_order_calc.clas.abap.

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "ERROR",
 "error_class": "lint_unavailable",
 "message": "abaplint binary not found: abaplint-not-installed-anywhere",
 "hint": "install abaplint with 'npm i -g @abaplint/cli' and verify 'abaplint --version' works"
}
```

**Final Answer:**

Прогон линтера недоступен (lint_unavailable: abaplint binary not found: abaplint-not-installed-anywhere). Исправление на моей стороне невозможно, эскалация человеку: требуется установка abaplint (npm i -g @abaplint/cli).


---

## Сценарий 8. transient_error: таймаут, retry на стороне runtime

**Request:**

> Проверь файл zcl_order_calc.clas.abap.

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "ERROR",
 "error_class": "transient_error",
 "message": "abaplint exceeded time limit of 1 ms",
 "hint": "transient failure: the runtime will retry the run with backoff",
 "attempts": 3
}
```

**Final Answer:**

Runtime повторил прогон 3 раз, ошибка осталась (transient_error: abaplint exceeded time limit of 1 ms). Ответ пользователю: проверка временно недоступна, повторите запрос позже; аргументы вызова были корректны.


---

## Сценарий 9. semantic_error: путь вне папки проекта (path containment)

**Request:**

> Проверь файл zcl_order_calc.clas.abap.

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "C:/Windows/System32/drivers/etc/hosts", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "ERROR",
 "error_class": "semantic_error",
 "message": "path escapes the project folder: C:/Windows/System32/drivers/etc/hosts",
 "hint": "the tool accepts files inside the project root only; use a path relative to it, e.g. abaplint_tool/fixtures/src/zcl_order_calc.clas.abap"
}
```

**Action (tool_call):** `{"name": "run_abaplint", "arguments": {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20}}`

**Observation:**

```json
{
 "status": "OK",
 "file": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
 "clean": false,
 "total": 3,
 "returned": 3,
 "truncated": false,
 "total_by_severity": {
  "error": 2,
  "warning": 1
 },
 "findings": [
  {
   "rule_id": "obsolete_statement",
   "severity": "Error",
   "line": 17,
   "message": "Statement \"MOVE\" is obsolete"
  },
  {
   "rule_id": "contains_tab",
   "severity": "Warning",
   "line": 18,
   "message": "Code should not contain tabs"
  },
  {
   "rule_id": "line_length",
   "severity": "Error",
   "line": 19,
   "message": "Reduce line length to max 120, currently 198"
  }
 ]
}
```

**Final Answer:**

Ошибка первого вызова исправлена, повторный прогон выполнен. Результат: clean=false, всего нарушений 3 (Error: 2, Warning: 1)
  - obsolete_statement (строка 17, Error): Statement "MOVE" is obsolete
  - contains_tab (строка 18, Warning): Code should not contain tabs
  - line_length (строка 19, Error): Reduce line length to max 120, currently 198.

---

## Trace всех вызовов (Trace Logger)

| время | тул | этап | деталь | мс |
|---|---|---|---|---|
| 21:00:12 | run_abaplint | executor | {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 275.1 |
| 21:00:12 | run_abaplint | validation_error | missing required field 'severity' | 0.0 |
| 21:00:12 | run_abaplint | executor | {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 256.5 |
| 21:00:12 | run_abaplint | validation_error | field 'severity' must be one of: error, warning, all, got 'urgent' | 0.0 |
| 21:00:12 | run_abaplint | executor | {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 258.3 |
| 21:00:12 | run_abaplint | validation_error | unexpected field 'priority' (additionalProperties: false) | 0.0 |
| 21:00:12 | run_abaplint | executor | {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 262.1 |
| 21:00:12 | run_abaplint | error[semantic_error] | file not found: abaplint_tool/fixtures/src/no_such_class.clas.abap | 0.3 |
| 21:00:13 | run_abaplint | executor | {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 255.6 |
| 21:00:13 | run_abaplint | error[semantic_error] | file name does not follow abapGit convention: zcl_order_calc.abap | 0.3 |
| 21:00:13 | run_abaplint | executor | {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 261.4 |
| 21:00:13 | run_abaplint | error[lint_unavailable] | abaplint binary not found: abaplint-not-installed-anywhere | 3.3 |
| 21:00:13 | run_abaplint | error[transient_error] | abaplint exceeded time limit of 1 ms | 244.5 |
| 21:00:14 | run_abaplint | error[transient_error] (attempt 2) | abaplint exceeded time limit of 1 ms | 1268.9 |
| 21:00:17 | run_abaplint | error[transient_error] (attempt 3) | abaplint exceeded time limit of 1 ms | 4296.7 |
| 21:00:17 | run_abaplint | error[semantic_error] | path escapes the project folder: C:/Windows/System32/drivers/etc/hosts | 0.5 |
| 21:00:18 | run_abaplint | executor | {"file_path": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap", "severity": "all", "max_findings": 20} | 262.5 |