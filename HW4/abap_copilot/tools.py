"""Тулы агента: run_abaplint (из ДЗ2) + search_standards (контракт из ДЗ1,
механизм с ДЗ урока 11 - гибридный векторно-графовый поиск).

Каждый тул несет полный контракт из лекции 6: name, description (на
английском, модель читает при каждом вызове), JSON Schema, executor
(черный ящик для модели), result format, классы ошибок, policy.
Runtime-механика (registry/validator/policy/retry/trace/бюджет вызовов) -
в runtime.py.
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from context_provider import (execute_search_standards, TOOL_DESCRIPTION as SEARCH_DESCRIPTION,
                              TOOL_NAME as SEARCH_NAME, TOOL_POLICY as SEARCH_POLICY,
                              TOOL_RESULT_EXAMPLE as SEARCH_RESULT_EXAMPLE,
                              TOOL_SCHEMA as SEARCH_SCHEMA, TOOL_MUTATING as SEARCH_MUTATING,
                              TOOL_MAX_CALLS_PER_RUN as SEARCH_MAX_CALLS)

TOOL_DIR = Path(__file__).resolve().parent
HW4_ROOT = TOOL_DIR.parent  # корень ДЗ: относительно него резолвятся пути

# =========================================================================
# Тул 1: run_abaplint (перенесен из HW2 без изменений логики executor)
# =========================================================================
# Конфиг линтера, который executor кладет во временную папку прогона.
LINT_CONFIG = {
    "global": {"files": "/src/**/*.*"},
    "syntax": {
        "version": "v750",
        "errorNamespace": "^(Z|Y)",
    },
    "rules": {
        "obsolete_statement": True,
        "line_length": {"length": 120},
        "contains_tab": {"spaces": 1, "severity": "Warning"},
    },
}

LINT_NAME = "run_abaplint"

LINT_DESCRIPTION = (
    "Runs the abaplint static linter on a single ABAP file and returns a "
    "compact JSON report of violations. WHEN TO USE: in REVIEW, FIX and "
    "SECURITY tasks run it first, before semantic analysis; also use it to "
    "validate a generated patch before returning it to the user (a patch is "
    "accepted only after a clean run). WHEN NOT TO USE: for EXPLAIN tasks "
    "(code explanation needs no lint); do not repeat the call with identical "
    "arguments and file content, the result is deterministic. WHAT IT "
    "RETURNS: JSON with the violation list (rule_id, severity, line, "
    "message), counts and a clean flag; read-only, does not modify the file "
    "or any other state. CONSTRAINTS: PATH CONTAINMENT - only files inside "
    "the project folder are accepted, absolute paths or '..' traversals "
    "outside the project root are rejected (semantic_error); requires "
    "abaplint installed (Node.js); the file must follow the abapGit naming "
    "convention '<object name>.<object type>.abap' (e.g. "
    "zcl_order_calc.clas.abap); a run takes up to 30 seconds."
)

LINT_SCHEMA = {
    "type": "object",
    "properties": {
        "file_path": {
            "type": "string",
            "minLength": 5,
            "description": "Path to the .abap file, relative to the HW4 root; "
                           "must resolve inside the project folder (paths outside "
                           "it, including absolute ones, are rejected)",
        },
        "severity": {
            "type": "string",
            "enum": ["error", "warning", "all"],
            "description": "Severity filter: 'all' is the default choice",
        },
        "max_findings": {
            "type": "integer",
            "minimum": 1,
            "maximum": 50,
            "description": "Cap on returned findings, default 20",
        },
    },
    "required": ["file_path", "severity", "max_findings"],
    "additionalProperties": False,
}

LINT_RESULT_EXAMPLE = {
    "status": "OK",
    "file": "abap_copilot/fixtures/src/zcl_order_calc.clas.abap",
    "clean": False,
    "total": 3,
    "returned": 3,
    "truncated": False,
    "total_by_severity": {"error": 2, "warning": 1},
    "findings": [
        {"rule_id": "obsolete_statement", "severity": "Error", "line": 17,
         "message": "Statement \"MOVE\" is obsolete"},
        {"rule_id": "contains_tab", "severity": "Warning", "line": 18,
         "message": "Code should not contain tabs"},
        {"rule_id": "line_length", "severity": "Error", "line": 19,
         "message": "Reduce line length to max 120, currently 198"},
    ],
}

LINT_ERROR_CLASSES = {
    "validation_error": "Аргументы не соответствуют схеме (нет required, лишнее поле, enum, тип, диапазон). Отсекается runtime до вызова executor. Не ретраится, модель исправляет аргументы.",
    "semantic_error": "Аргументы валидны по схеме, но файл не существует, не является .abap, нарушает конвенцию именования abapGit или лежит вне папки проекта (path containment: пути за пределами корня ДЗ, включая абсолютные и с '..', отвергаются). Не ретраится, модель исправляет аргументы.",
    "lint_unavailable": "abaplint не установлен или не найден по пути ABAPLINT_BIN. Не ретраится, эскалация человеку.",
    "transient_error": "Превышено время ожидания прогона линтера. Временная ошибка: runtime выполняет retry с backoff, модели ничего исправлять не нужно.",
    "lint_output_error": "Вывод линтера не разобран как JSON или содержит generic_error. Не ретраится, эскалация человеку.",
}

LINT_POLICY = "allow"      # read-only, изменений мира нет
LINT_MUTATING = False      # поэтому идемпотентность не требуется


class ToolError(Exception):
    """Ошибка executor, доносящая до runtime класс и ориентир для модели."""

    def __init__(self, error_class: str, message: str, hint: str = ""):
        super().__init__(message)
        self.error_class = error_class
        self.message = message
        self.hint = hint


class PathValidationError(ValueError):
    """Недопустимый путь к файлу проекта: изоляция пути, существование, тип,
    конвенция именования. Проверка общая для run_abaplint и подключения
    контекста (замечание ревью ДЗ3): executor оборачивает её в
    ToolError('semantic_error'), сервер и агент отдают её клиенту как
    ошибку запроса."""

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint


SEVERITY_FILTER = {
    "error": {"Error"},
    "warning": {"Warning"},
    "all": {"Error", "Warning"},
}
DEFAULT_TIMEOUT_MS = 30_000


def resolve_project_file(file_path: str) -> Path:
    """Проверки, которые схема выразить не может: изоляция пути в папке проекта,
    существование файла, тип .abap и конвенция именования abapGit.

    Одна функция на оба потребителя пути к коду - executor'а run_abaplint и
    подключения контекста в agent.build_messages (замечание ревью ДЗ3): у
    обоих одна граница доверия, файлы внутри корня ДЗ. Сообщения и hints на
    английском: их читает модель в ReAct-цикле.
    """
    p = Path(file_path)
    if not p.is_absolute():
        # Детерминированная семантика: относительный путь всегда от корня ДЗ,
        # независимо от cwd запустившего процесса (как и обещает схема).
        p = HW4_ROOT / p
    # Path containment (замечание к ДЗ2): работа ТОЛЬКО с файлами внутри папки
    # проекта. resolve() разворачивает "../", normcase убирает различия
    # регистра и слэшей (Windows); граница - корень плюс разделитель, чтобы
    # путь "hw3_сосед" не притворился вложенным. Проверка fail-closed:
    # несовпадение регистронаписания каталога отвергается вместе с атакой.
    p = p.resolve()
    root_norm = os.path.normcase(str(HW4_ROOT.resolve())) + os.sep
    if not os.path.normcase(str(p)).startswith(root_norm):
        raise PathValidationError(
            f"path escapes the project folder: {file_path}",
            "accepts files inside the project root only; use a path relative "
            "to it, e.g. abap_copilot/fixtures/src/zcl_order_calc.clas.abap",
        )
    if not p.is_file():
        raise PathValidationError(
            f"file not found: {file_path}",
            "check the file path; sample files live under abap_copilot/fixtures/src/",
        )
    if p.suffix.lower() != ".abap":
        raise PathValidationError(
            f"not an ABAP file: {file_path}",
            "only .abap files are accepted",
        )
    # Конвенция abapGit: <имя объекта>.<тип объекта>.abap (минимум 3 сегмента).
    # abaplint молча игнорирует файлы с меньшим числом сегментов, поэтому
    # перехватываем ошибку до вызова линтера.
    if len(p.name.split(".")) < 3:
        raise PathValidationError(
            f"file name does not follow abapGit convention: {p.name}",
            "rename the file to '<object name>.<object type>.abap', e.g. zcl_order_calc.clas.abap",
        )
    return p


def _validate_semantics(file_path: str) -> Path:
    """Адаптер executor'а: PathValidationError -> ToolError('semantic_error') -
    класс ошибки, который модель умеет исправлять (исправляет аргументы)."""
    try:
        return resolve_project_file(file_path)
    except PathValidationError as exc:
        raise ToolError("semantic_error", exc.message, exc.hint) from exc


def _run_abaplint(target: Path) -> list[dict]:
    """Прогон линтера во временной папке на единственном целевом файле."""
    bin_path = os.environ.get("ABAPLINT_BIN") or shutil.which("abaplint") or "abaplint"
    timeout_ms = float(os.environ.get("ABAPLINT_TIMEOUT_MS", DEFAULT_TIMEOUT_MS))
    workdir = Path(tempfile.mkdtemp(prefix="run_abaplint_"))
    try:
        (workdir / "src").mkdir()
        shutil.copyfile(target, workdir / "src" / target.name)
        (workdir / "abaplint.json").write_text(
            json.dumps(LINT_CONFIG, indent=2), encoding="utf-8"
        )
        try:
            proc = subprocess.run(
                [bin_path, "-f", "json"],
                cwd=workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_ms / 1000.0,
            )
        except FileNotFoundError:
            raise ToolError(
                "lint_unavailable",
                f"abaplint binary not found: {bin_path}",
                "install abaplint with 'npm i -g @abaplint/cli' and verify 'abaplint --version' works",
            )
        except subprocess.TimeoutExpired:
            raise ToolError(
                "transient_error",
                f"abaplint exceeded time limit of {int(timeout_ms)} ms",
                "transient failure: the runtime will retry the run with backoff",
            )
        return _parse_report(proc.stdout)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _parse_report(stdout: str) -> list[dict]:
    """Разбор JSON-отчета abaplint; ошибки разбора не являются временными."""
    raw = stdout.strip()
    try:
        issues = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("["), raw.rfind("]")
        if start < 0 or end <= start:
            raise ToolError(
                "lint_output_error",
                "abaplint output is not parseable as JSON",
                "check the abaplint installation ('abaplint --version') and that stdout has no extra output",
            )
        try:
            issues = json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            raise ToolError(
                "lint_output_error",
                "abaplint output is not parseable as JSON",
                "check the abaplint installation ('abaplint --version') and that stdout has no extra output",
            )
    if not isinstance(issues, list):
        raise ToolError(
            "lint_output_error",
            "abaplint output is not a list of issues",
            "expected a JSON array of issues ('abaplint -f json')",
        )
    generic = [i for i in issues if i.get("key") == "generic_error"]
    if generic:
        raise ToolError(
            "lint_output_error",
            f"abaplint generic error: {generic[0].get('description', 'unknown')}",
            "check the linter configuration correctness",
        )
    return issues


def execute_run_abaplint(args: dict) -> dict:
    """Executor тулa: аргументы уже валидированы runtime по схеме."""
    target = _validate_semantics(args["file_path"])
    issues = _run_abaplint(target)

    allowed = SEVERITY_FILTER[args["severity"]]
    matched = [i for i in issues if i.get("severity") in allowed]
    matched.sort(key=lambda i: (i.get("start", {}).get("row", 0),
                                i.get("start", {}).get("col", 0)))

    total_all = len(issues)
    limit = args["max_findings"]
    truncated = len(matched) > limit
    findings = [
        {
            "rule_id": i.get("key", "unknown"),
            "severity": i.get("severity", "Error"),
            "line": i.get("start", {}).get("row", 0),
            "message": i.get("description", ""),
        }
        for i in matched[:limit]
    ]
    counts = {
        "error": sum(1 for i in issues if i.get("severity") == "Error"),
        "warning": sum(1 for i in issues if i.get("severity") == "Warning"),
    }
    return {
        "status": "OK",
        "file": str(args["file_path"]),
        # clean считается по ПОЛНОМУ прогону (все severity): guardrail проекта.
        "clean": total_all == 0,
        "total": len(matched),
        "returned": len(findings),
        "truncated": truncated,
        "total_by_severity": counts,
        "findings": findings,
    }


# =========================================================================
# Единый реестр тулов: определения для модели + executor-карта для runtime
# =========================================================================
def _definition(name: str, description: str, schema: dict, result_example: dict,
                error_classes: dict, policy: str, mutating: bool,
                max_calls_per_run: int | None = None) -> dict:
    return {
        "name": name,
        "description": description,
        "parameters": schema,
        "result_format": result_example,
        "error_classes": error_classes,
        "policy": policy,
        "mutating": mutating,
        # лимит успешных вызовов на один запуск агента (None - без лимита);
        # далее runtime отвечает budget_exceeded. Действует и на мутабельные тулы.
        "max_calls_per_run": max_calls_per_run,
    }


TOOL_RUN_ABPACLINT = _definition(LINT_NAME, LINT_DESCRIPTION, LINT_SCHEMA,
                                 LINT_RESULT_EXAMPLE, LINT_ERROR_CLASSES,
                                 LINT_POLICY, LINT_MUTATING)

TOOL_SEARCH_STANDARDS = _definition(SEARCH_NAME, SEARCH_DESCRIPTION, SEARCH_SCHEMA,
                                    SEARCH_RESULT_EXAMPLE,
                                    {"semantic_error": "Пустой результат поиска не является ошибкой executor (returned=0); модель обязана честно сообщить, что правило не найдено.",
                                     "transient_error": "Временный сбой провайдера эмбеддингов (LM Studio не отвечает, таймаут, 5xx). Runtime ретраит с backoff; модели ничего исправлять не нужно.",
                                     "search_unavailable": "Поиск недоступен по причине, которую модель исправить не может: граф не засеян или недоступен, модель эмбеддингов не загружена, постоянный кэш векторов отсутствует. Не ретраится, эскалация оператору.",
                                     "budget_exceeded": "Лимит вызовов тула на один запуск исчерпан (не более 2 поисков). Не ретраится: модель отвечает по уже полученным observation."},
                                    SEARCH_POLICY, SEARCH_MUTATING,
                                    max_calls_per_run=SEARCH_MAX_CALLS)

# Порядок в меню модели: сначала линт (детерминированный прогон), потом стандарты.
TOOLS = [TOOL_RUN_ABPACLINT, TOOL_SEARCH_STANDARDS]
TOOLS_BY_NAME = {t["name"]: t for t in TOOLS}

EXECUTORS = {
    LINT_NAME: execute_run_abaplint,
    SEARCH_NAME: execute_search_standards,
}

# OpenAI-совместимое меню тулов для запроса к модели (executor не входит).
TOOLS_OPENAI = [
    {"type": "function", "function": {"name": t["name"],
                                      "description": t["description"],
                                      "parameters": t["parameters"]}}
    for t in TOOLS
]
