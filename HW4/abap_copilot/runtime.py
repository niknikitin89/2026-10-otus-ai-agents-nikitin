"""Мини-runtime для вызова тулов: registry, validator, policy, retry, trace.

Перенесен из ДЗ2. Новое в ДЗ3: run_tool_async - асинхронная обертка; executor
(run_abaplint = subprocess до 30 с) и sleep в retry блокирующие, поэтому весь
путь вызова уходит в поток через asyncio.to_thread, а event loop агента
остается свободным для стриминга токенов.

Архитектура из лекции 6: Tool Registry -> Schema Validator -> Policy Engine
-> Executor -> Result Formatter, плюс Trace Logger. Retry выполняет runtime,
а не модель, и только для класса transient_error.
"""
import asyncio
import datetime
import json
import time

from tools import EXECUTORS, TOOLS_BY_NAME, ToolError

RETRY_ATTEMPTS = 3          # 1 исходная + 2 повтора
RETRY_BACKOFF_SEC = [1, 3]  # backoff перед вторым и третьим вызовом


# --- Tool Registry ----------------------------------------------------------
def registry() -> dict:
    """Определения тулов, доступных модели (executor в модель не входит)."""
    return TOOLS_BY_NAME


# --- Schema Validator -------------------------------------------------------
def validate_args(tool_def: dict, args) -> list[str]:
    """Проверка аргументов по схеме до вызова executor.

    Возвращает список нарушений; пустой список = можно вызывать executor.
    """
    schema = tool_def["parameters"]
    violations = []
    if not isinstance(args, dict):
        return ["arguments must be a JSON object"]
    for name in schema.get("required", []):
        if name not in args:
            violations.append(f"missing required field '{name}'")
    allowed = set(schema.get("properties", {}))
    if schema.get("additionalProperties") is False:
        for name in args:
            if name not in allowed:
                violations.append(f"unexpected field '{name}' (additionalProperties: false)")
    for name, spec in schema.get("properties", {}).items():
        if name not in args:
            continue
        value = args[name]
        expected = spec.get("type")
        type_ok = {
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
        }.get(expected, lambda v: True)(value)
        if not type_ok:
            violations.append(f"field '{name}' must be {expected}, got {type(value).__name__}")
            continue
        if "enum" in spec and value not in spec["enum"]:
            violations.append(f"field '{name}' must be one of: {', '.join(map(str, spec['enum']))}, got {value!r}")
        if "minimum" in spec and value < spec["minimum"]:
            violations.append(f"field '{name}' must be >= {spec['minimum']}, got {value}")
        if "maximum" in spec and value > spec["maximum"]:
            violations.append(f"field '{name}' must be <= {spec['maximum']}, got {value}")
        if "minLength" in spec and len(value) < spec["minLength"]:
            violations.append(f"field '{name}' must have length >= {spec['minLength']}")
    return violations


# --- Result Formatter ---------------------------------------------------------
def format_error(error_class: str, message: str, hint: str = "") -> dict:
    """Компактный ERROR-результат: что произошло и что исправлять."""
    err = {"status": "ERROR", "error_class": error_class, "message": message}
    if hint:
        err["hint"] = hint
    return err


# --- Trace Logger -------------------------------------------------------------
class TraceLogger:
    def __init__(self):
        self.events: list[dict] = []

    def log(self, tool: str, phase: str, detail: str, duration_ms=None):
        self.events.append({
            "ts": datetime.datetime.now().strftime("%H:%M:%S"),
            "tool": tool,
            "phase": phase,
            "detail": detail,
            "duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
        })

    def render(self) -> str:
        lines = ["| время | тул | этап | деталь | мс |", "|---|---|---|---|---|"]
        for e in self.events:
            lines.append(
                f"| {e['ts']} | {e['tool']} | {e['phase']} | {e['detail']} | "
                f"{e['duration_ms'] if e['duration_ms'] is not None else ''} |"
            )
        return "\n".join(lines)


# --- Policy Engine ------------------------------------------------------------
def check_policy(tool_def: dict, confirm_callback) -> str | None:
    """allow -> None; ask -> callback (None-ответ = отказ); block -> причина отказа."""
    policy = tool_def.get("policy", "block")
    if policy == "allow":
        return None
    if policy == "block":
        return "policy blocked: this operation is not allowed"
    if policy == "ask":
        if confirm_callback is None or not confirm_callback(tool_def["name"]):
            return "policy ask: operation requires human confirmation"
    return None


# --- Основная точка входа (блокирующая, из ДЗ2) --------------------------------
def run_tool(name: str, args, trace: TraceLogger | None = None,
             confirm_callback=None) -> dict:
    """Полный путь вызова: unknown -> policy -> validation -> executor (+retry).

    Возвращает компактный OK/ERROR-JSON, который runtime кладет модели
    в контекст как observation. Блокирующий: subprocess и sleep.
    """
    t0 = time.perf_counter()

    # 1. Registry
    tool_def = registry().get(name)
    if tool_def is None:
        result = format_error(
            "unknown_tool", f"tool '{name}' is not registered",
            f"available tools: {', '.join(registry())}",
        )
        _trace(trace, name, "unknown_tool", result["message"], t0)
        return result

    # 2. Policy Engine
    denial = check_policy(tool_def, confirm_callback)
    if denial is not None:
        result = format_error("policy_blocked", denial)
        _trace(trace, name, "policy_blocked", denial, t0)
        return result

    # 3. Schema Validator
    violations = validate_args(tool_def, args)
    if violations:
        result = format_error(
            "validation_error",
            "arguments do not match schema",
            "; ".join(violations),
        )
        _trace(trace, name, "validation_error", "; ".join(violations), t0)
        return result

    # 4. Executor (+ retry только для transient_error, на стороне runtime)
    executor = EXECUTORS[name]
    args_summary = json.dumps(args, ensure_ascii=False)
    last_error: ToolError | None = None
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            result = executor(args)
            _trace(trace, name,
                   "executor" if attempt == 1 else f"executor retry {attempt - 1}",
                   args_summary, t0)
            return result
        except ToolError as exc:
            last_error = exc
            _trace(trace, name,
                   f"error[{exc.error_class}]" + (f" (attempt {attempt})" if attempt > 1 else ""),
                   exc.message, t0)
            if exc.error_class == "transient_error" and attempt < RETRY_ATTEMPTS:
                time.sleep(RETRY_BACKOFF_SEC[attempt - 1])
                continue
            break
        except Exception as exc:  # неожиданная ошибка кода executor
            _trace(trace, name, "error[tool_internal_error]", str(exc), t0)
            return format_error(
                "tool_internal_error",
                f"unexpected executor failure: {exc}",
                "не ретраится и не исправляется моделью: это дефект кода executor",
            )

    assert last_error is not None
    result = format_error(last_error.error_class, last_error.message, last_error.hint)
    if last_error.error_class == "transient_error":
        result["attempts"] = RETRY_ATTEMPTS
    return result


async def run_tool_async(name: str, args, trace: TraceLogger | None = None,
                         confirm_callback=None) -> dict:
    """Асинхронная обертка: блокирующий путь целиком в рабочем потоке.

    Event loop агента не замирает на время прогона линтера и retry-пауз,
    стриминг токенов продолжается параллельно с исполнением тулов.
    """
    return await asyncio.to_thread(run_tool, name, args, trace, confirm_callback)


def _trace(trace: TraceLogger | None, name: str, phase: str, detail: str, t0: float):
    if trace is not None:
        trace.log(name, phase, detail, (time.perf_counter() - t0) * 1000)
