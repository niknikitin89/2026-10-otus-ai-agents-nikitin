"""Tool 'run_abaplint': контракт + executor.

Слой тула из лекции 6: name, description, JSON Schema, executor, result format,
классы ошибок, policy. Runtime (registry, validator, policy engine, retry,
trace) живёт в runtime.py и ничего не знает про предметную область.
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
HW2_ROOT = TOOL_DIR.parent  # корень ДЗ: относительно него резолвятся пути

# Конфиг линтера, который executor кладёт во временную папку прогона.
# В учебном туле набор правил встроен; в проекте он будет подключаться
# из базы знаний (категория style) вместе с документацией правил.
LINT_CONFIG = {
    "global": {"files": "/src/**/*.*"},
    "syntax": {
        "version": "v750",
        "errorNamespace": "^(Z|Y)",
    },
    "rules": {
        "obsolete_statement": True,
        "line_length": {"length": 120},
        # Стилевое нарушение понижено до Warning: показывает, что результат
        # тула различает Error и Warning и умеет фильтровать по severity.
        "contains_tab": {"spaces": 1, "severity": "Warning"},
    },
}

# --- Составляющая 1: name -------------------------------------------------
TOOL_NAME = "run_abaplint"

# --- Составляющая 2: description (окно модели в тул) ----------------------
# На английском: это поле модель читает при каждом вызове, англоязычные
# формулировки компактнее по токенам и точнее для малых моделей.
# Человекочитаемые документы (SOP, README) ведутся на русском.
TOOL_DESCRIPTION = (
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

# --- Составляющая 3: JSON Schema (единый источник: schema.json) -----------
with open(TOOL_DIR / "schema.json", encoding="utf-8") as _f:
    TOOL_SCHEMA = json.load(_f)

# --- Составляющая 5: result format (пример компактного OK) ----------------
TOOL_RESULT_EXAMPLE = {
    "status": "OK",
    "file": "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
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

# --- Составляющая 6: классы ошибок ----------------------------------------
TOOL_ERROR_CLASSES = {
    "validation_error": "Аргументы не соответствуют схеме (нет required, лишнее поле, enum, тип, диапазон). Отсекается runtime до вызова executor. Не ретраится, модель исправляет аргументы.",
    "semantic_error": "Аргументы валидны по схеме, но файл не существует, не является .abap, нарушает конвенцию именования abapGit или лежит вне папки проекта (path containment: пути за пределами корня ДЗ, включая абсолютные и с '..', отвергаются). Не ретраится, модель исправляет аргументы.",
    "lint_unavailable": "abaplint не установлен или не найден по пути ABAPLINT_BIN. Не ретраится, эскалация человеку.",
    "transient_error": "Превышено время ожидания прогона линтера. Временная ошибка: runtime выполняет retry с backoff, модели ничего исправлять не нужно.",
    "lint_output_error": "Вывод линтера не разобран как JSON или содержит generic_error. Не ретраится, эскалация человеку.",
}

# --- Составляющая 4b: policy ----------------------------------------------
TOOL_POLICY = "allow"      # read-only, изменений мира нет
TOOL_MUTATING = False      # поэтому идемпотентность не требуется


class ToolError(Exception):
    """Ошибка executor, доносящая до runtime класс и ориентир для модели."""

    def __init__(self, error_class: str, message: str, hint: str = ""):
        super().__init__(message)
        self.error_class = error_class
        self.message = message
        self.hint = hint


# =========================================================================
# Executor: реальный код тула (для модели чёрный ящик)
# =========================================================================
SEVERITY_FILTER = {
    "error": {"Error"},
    "warning": {"Warning"},
    "all": {"Error", "Warning"},
}
DEFAULT_TIMEOUT_MS = 30_000


def _validate_semantics(file_path: str) -> Path:
    """Проверки, которые схема выразить не может: файл реален и именован по конвенции.

    Сообщения и hints на английском: их читает модель в ReAct-цикле.
    """
    p = Path(file_path)
    if not p.is_absolute():
        # Детерминированная семантика: относительный путь всегда от корня ДЗ,
        # независимо от cwd запустившего процесса (как и обещает schema.json).
        p = HW2_ROOT / p
    # Path containment (замечание из ревью ДЗ2): тул работает только с файлами
    # внутри папки проекта. resolve() разворачивает "../", normcase убирает
    # различия регистра и слэшей (Windows); граница - корень плюс разделитель.
    # Проверка fail-closed: нестандартное регистронаписание каталога тоже
    # отвергается. Абсолютные пути вне корня ДЗ сюда не проходят.
    p = p.resolve()
    root_norm = os.path.normcase(str(HW2_ROOT.resolve())) + os.sep
    if not os.path.normcase(str(p)).startswith(root_norm):
        raise ToolError(
            "semantic_error",
            f"path escapes the project folder: {file_path}",
            "the tool accepts files inside the project root only; use a path "
            "relative to it, e.g. abaplint_tool/fixtures/src/zcl_order_calc.clas.abap",
        )
    if not p.is_file():
        raise ToolError(
            "semantic_error",
            f"file not found: {file_path}",
            "check the file path; sample files live under abaplint_tool/fixtures/src/",
        )
    if p.suffix.lower() != ".abap":
        raise ToolError(
            "semantic_error",
            f"not an ABAP file: {file_path}",
            "the tool accepts .abap files only",
        )
    # Конвенция abapGit: <имя объекта>.<тип объекта>.abap (минимум 3 сегмента).
    # abaplint молча игнорирует файлы с меньшим числом сегментов, поэтому
    # перехватываем ошибку до вызова линтера.
    if len(p.name.split(".")) < 3:
        raise ToolError(
            "semantic_error",
            f"file name does not follow abapGit convention: {p.name}",
            "rename the file to '<object name>.<object type>.abap', e.g. zcl_order_calc.clas.abap",
        )
    return p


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
    """Разбор JSON-отчёта abaplint; ошибки разбора не являются временными."""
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
    """Executor тула: аргументы уже валидированы runtime по схеме."""
    target = _validate_semantics(args["file_path"])
    issues = _run_abaplint(target)

    allowed = SEVERITY_FILTER[args["severity"]]
    matched = [
        i for i in issues if i.get("severity") in allowed
    ]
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


# Реестр executor'ов: runtime находит код по имени тула.
EXECUTORS = {
    TOOL_NAME: execute_run_abaplint,
}

# Определение тула: ровно то, что видит модель (executor не входит).
TOOL = {
    "name": TOOL_NAME,
    "description": TOOL_DESCRIPTION,
    "parameters": TOOL_SCHEMA,
    "result_format": TOOL_RESULT_EXAMPLE,
    "error_classes": TOOL_ERROR_CLASSES,
    "policy": TOOL_POLICY,
    "mutating": TOOL_MUTATING,
}
