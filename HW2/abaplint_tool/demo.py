"""Демо ДЗ 'Инструменты агента': вызов тула run_abaplint через мок-LLM.

Сценарий растёт из кейса финального проекта 'ABAP Code Copilot' (ДЗ1):
задача SECURITY на классе ZCL_ORDER_CALC. Мок-LLM вызывает тул, runtime
валидирует и исполняет abaplint, observation возвращается модели.

Каждый сценарий пишет свои шаги в отчёт out/report.md (UTF-8); в stdout
выводится только краткий ASCII-статус (консоль Windows в cp1251).
"""
import json
import os
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
HW2_DIR = TOOL_DIR.parent
OUT_DIR = TOOL_DIR / "out"

from mock_llm import MockLLM, final_answer, tool_call
from runtime import TraceLogger, run_tool
from tool import TOOL, TOOL_ERROR_CLASSES, TOOL_RESULT_EXAMPLE

# Пути в аргументах тула резолвятся от корня ДЗ (HW2), как заявлено в schema.json:
# демо работает одинаково из любой рабочей директории.
FIXTURE = "abaplint_tool/fixtures/src/zcl_order_calc.clas.abap"
MAX_STEPS = 6


# --- Финальные ответы мок-модели (цитируют observation) -----------------------

def answer_happy(messages):
    obs = _last_observation(messages)
    findings = obs.get("findings", [])
    lines = [
        "Задача SECURITY по классу ZCL_ORDER_CALC.",
        "Статический прогон abaplint: "
        + _findings_summary(obs) + ".",
        "Семантические проверки (вне ответственности линтера, анализ агента): "
        "строка 13, WHERE собран конкатенацией строк: нарушение правила S-2; "
        "строка 15, UPDATE без AUTHORITY-CHECK: нарушение правила S-5.",
        "Рекомендация: параметризованный WHERE и проверка полномочий перед UPDATE; "
        "после правки повторить run_abaplint, патч принимается только при clean=true.",
    ]
    if findings:
        lines.append("Приоритет правок по линтеру: "
                     + ", ".join(f"{f['rule_id']} (строка {f['line']}, {f['severity']})"
                                 for f in findings) + ".")
    return "\n".join(lines)


def answer_after_correction(messages):
    return (
        "Ошибка первого вызова исправлена, повторный прогон выполнен. "
        + _observation_line(messages)
    )


def answer_escalate(messages):
    obs = _last_observation(messages)
    return (
        "Прогон линтера недоступен (" + obs.get("error_class", "?") + ": "
        + obs.get("message", "") + "). Исправление на моей стороне невозможно, "
        "эскалация человеку: требуется установка abaplint (npm i -g @abaplint/cli)."
    )


def answer_transient(messages):
    obs = _last_observation(messages)
    return (
        "Runtime повторил прогон " + str(obs.get("attempts", "?"))
        + " раз, ошибка осталась (" + obs.get("error_class", "?") + ": "
        + obs.get("message", "") + "). Ответ пользователю: проверка временно "
        "недоступна, повторите запрос позже; аргументы вызова были корректны."
    )


# --- Сценарии ------------------------------------------------------------------

def scenario_happy(trace):
    """Шаги 1-5 ДЗ: модель видит интерфейс тула, кейс SECURITY, вызов, observation."""
    return MockLLM("security-review", [
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20),
        final_answer(answer_happy),
    ]), None


def scenario_validation_missing(trace):
    """Базовая обработка ошибки: модель забыла required поле, runtime вернул
    validation_error с указанием места ошибки, модель исправила аргументы."""
    return MockLLM("forgot-required", [
        tool_call("run_abaplint", file_path=FIXTURE, max_findings=20),
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20),
        final_answer(answer_after_correction),
    ]), None


def scenario_validation_enum(trace):
    """enum ограничивает значения: severity='urgent' вне списка."""
    return MockLLM("enum-mistake", [
        tool_call("run_abaplint", file_path=FIXTURE, severity="urgent", max_findings=20),
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20),
        final_answer(answer_after_correction),
    ]), None


def scenario_validation_extra(trace):
    """additionalProperties: false отсекает выдуманное моделью поле."""
    return MockLLM("extra-field", [
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20,
                  priority="high"),
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20),
        final_answer(answer_after_correction),
    ]), None


def scenario_semantic_not_found(trace):
    """Semantic error: JSON валиден, но файла по пути нет."""
    return MockLLM("wrong-path", [
        tool_call("run_abaplint", file_path="abaplint_tool/fixtures/src/no_such_class.clas.abap",
                  severity="all", max_findings=20),
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20),
        final_answer(answer_after_correction),
    ]), None


def scenario_semantic_naming(trace):
    """Semantic error: имя файла нарушает конвенцию abapGit, abaplint
    молча пропустил бы файл, тул перехватывает ошибку до прогона."""
    return MockLLM("naming-mistake", [
        tool_call("run_abaplint", file_path="abaplint_tool/fixtures/src/zcl_order_calc.abap",
                  severity="all", max_findings=20),
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20),
        final_answer(answer_after_correction),
    ]), None


def scenario_path_outside(trace):
    """Path containment (замечание из ревью): абсолютный путь вне папки ДЗ
    отвергается до вызова линтера, модель исправляет путь на относительный."""
    return MockLLM("path-escape", [
        tool_call("run_abaplint", file_path="C:/Windows/System32/drivers/etc/hosts",
                  severity="all", max_findings=20),
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20),
        final_answer(answer_after_correction),
    ]), None


def scenario_lint_unavailable(trace):
    """lint_unavailable: не ретраится, эскалация человеку.
    ABAPLINT_BIN подменяется на время прогона агента (env в run_agent)."""
    return MockLLM("no-linter", [
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20),
        final_answer(answer_escalate),
    ]), {"ABAPLINT_BIN": "abaplint-not-installed-anywhere"}


def scenario_transient_timeout(trace):
    """transient_error: runtime сам ретраит с backoff (3 попытки), модель
    получает итог ошибки после исчерпания попыток."""
    return MockLLM("slow-linter", [
        tool_call("run_abaplint", file_path=FIXTURE, severity="all", max_findings=20),
        final_answer(answer_transient),
    ]), {"ABAPLINT_TIMEOUT_MS": "1"}


SCENARIOS = [
    ("1. happy path: SECURITY, чистый цикл Reason-Act-Observe", scenario_happy),
    ("2. validation_error: забыто required поле, модель исправляет", scenario_validation_missing),
    ("3. validation_error: severity вне enum", scenario_validation_enum),
    ("4. validation_error: лишнее поле (additionalProperties: false)", scenario_validation_extra),
    ("5. semantic_error: файл не существует", scenario_semantic_not_found),
    ("6. semantic_error: имя файла вне конвенции abapGit", scenario_semantic_naming),
    ("7. lint_unavailable: нет бинарника, эскалация человеку", scenario_lint_unavailable),
    ("8. transient_error: таймаут, retry на стороне runtime", scenario_transient_timeout),
    ("9. semantic_error: путь вне папки проекта (path containment)", scenario_path_outside),
]


# --- Цикл ReAct: модель предлагает вызов, runtime исполняет ---------------------

def run_agent(mock: MockLLM, user_request: str, trace: TraceLogger,
              env: dict | None = None) -> dict:
    """Цикл ReAct; env временно подменяет переменные окружения executor
    (используется сценариями 7 и 8 для симуляции отказов)."""
    saved = {k: os.environ.get(k) for k in (env or {})}
    for k, v in (env or {}).items():
        os.environ[k] = v
    try:
        return _agent_loop(mock, user_request, trace)
    finally:
        for k, old in saved.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old


def _agent_loop(mock: MockLLM, user_request: str, trace: TraceLogger) -> dict:
    messages = [
        {"role": "system",
         "content": "Ты агент-рецензент ABAP-кода. Доступные tools: "
                    + json.dumps({TOOL["name"]: {
                        "description": TOOL["description"],
                        "parameters": TOOL["parameters"]}},
                        ensure_ascii=False, indent=1)},
        {"role": "user", "content": user_request},
    ]
    steps = []
    for _ in range(MAX_STEPS):
        response = mock.respond(messages)
        if response["type"] == "tool_call":
            name = response["name"]
            args = response["arguments"]
            observation = run_tool(name, args, trace=trace)
            steps.append({"step": "tool_call", "name": name,
                          "arguments": args, "observation": observation})
            messages.append({"role": "tool_result", "content": observation})
        elif response["type"] == "final_answer":
            text = response["text_fn"](messages)
            steps.append({"step": "final_answer", "text": text})
            return {"steps": steps}
    steps.append({"step": "max_steps_exceeded"})
    return {"steps": steps}


# --- Утилиты отчёта --------------------------------------------------------------

def _last_observation(messages):
    for m in reversed(messages):
        if m.get("role") == "tool_result":
            return m["content"]
    return {}


def _observation_line(messages):
    obs = _last_observation(messages)
    if obs.get("status") == "OK":
        return "Результат: " + _findings_summary(obs) + "."
    return "Результат: " + obs.get("error_class", "?") + " - " + obs.get("message", "")


def _findings_summary(obs):
    if obs.get("clean"):
        return "нарушений нет, clean=true"
    summary = (f"clean=false, всего нарушений {obs.get('total')} "
               f"(Error: {obs.get('total_by_severity', {}).get('error')}, "
               f"Warning: {obs.get('total_by_severity', {}).get('warning')})")
    for f in obs.get("findings", []):
        summary += f"\n  - {f['rule_id']} (строка {f['line']}, {f['severity']}): {f['message']}"
    return summary


def _render_step(s: dict) -> str:
    if s["step"] == "tool_call":
        return ("**Action (tool_call):** `"
                + json.dumps({"name": s["name"], "arguments": s["arguments"]},
                             ensure_ascii=False) + "`\n\n"
                "**Observation:**\n\n```json\n"
                + json.dumps(s["observation"], ensure_ascii=False, indent=1)
                + "\n```")
    if s["step"] == "final_answer":
        return "**Final Answer:**\n\n" + s["text"]
    return "**Максимум шагов исчерпан** (защита от dead loop)."


def main() -> int:
    OUT_DIR.mkdir(exist_ok=True)
    report = [
        "# Отчёт ДЗ 'Инструменты агента': tool run_abaplint",
        "",
        "Кейс: агент-рецензент ABAP-кода (финальный проект 'ABAP Code Copilot'), "
        "задача SECURITY по классу ZCL_ORDER_CALC.",
        "Модель имитируется MockLLM (детерминированные сценарии), executor "
        "вызывает реальный abaplint. Ошибки обрабатываются по классам из лекции 6.",
        "",
        "## Как модель видит интерфейс тула (system prompt)",
        "",
        "```json",
        json.dumps({TOOL["name"]: {"description": TOOL["description"],
                                   "parameters": TOOL["parameters"]}},
                   ensure_ascii=False, indent=1),
        "```",
        "",
        "## Пример компактного result format",
        "",
        "```json",
        json.dumps(TOOL_RESULT_EXAMPLE, ensure_ascii=False, indent=1),
        "```",
        "",
        "## Классы ошибок тула",
        "",
        "| класс | правило |",
        "|---|---|",
    ]
    report += [f"| {k} | {v} |" for k, v in TOOL_ERROR_CLASSES.items()]

    trace = TraceLogger()
    statuses = []
    for title, factory in SCENARIOS:
        report += ["", "---", "", f"## Сценарий {title}", "", "**Request:**"]
        mock, env = factory(trace)
        request = (
            "Задача SECURITY: проверь класс zcl_order_calc.clas.abap на "
            "типовые уязвимости и соответствие стандартам." if "SECURITY" in title
            else "Проверь файл zcl_order_calc.clas.abap."
        )
        report.append("")
        report.append("> " + request)
        result = run_agent(mock, request, trace, env=env)
        report.append("")
        for s in result["steps"]:
            report.append(_render_step(s))
            report.append("")
        ok = any(s["step"] == "final_answer" for s in result["steps"])
        statuses.append((title, "DONE" if ok else "NO-FINAL-ANSWER"))

    report += ["---", "", "## Trace всех вызовов (Trace Logger)", "",
               trace.render()]

    (OUT_DIR / "report.md").write_text("\n".join(report), encoding="utf-8")
    for title, status in statuses:
        print(f"[{status}] {title}")
    print(f"Report: {(OUT_DIR / 'report.md').resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
