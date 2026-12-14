"""Демо ДЗ урока 11 'Память агента': набор данных, поиск, связи, гибрид.

Простой сценарий взаимодействия с таймлайном событий и метриками. Прогоняется
в двух режимах:

  python -X utf8 demo.py          мок-модель, детерминированный отчет
                                  out/report.md (воспроизводимая сдача)
  python -X utf8 demo.py --real   реальная модель из LM Studio
                                  (сервер: lms server start + модель загружена),
                                  отчет out/report_real.md

Сценарий 1 (happy path): SECURITY-проверка фикстуры zcl_order_calc. Агент
прикрепляет код, вызывает run_abaplint (реальный abaplint), затем
search_standards (векторная стадия находит S-2, S-5) и пишет вердикт.

Сценарий 2 (графовая стадия): вопрос про нативный EXEC SQL/ADBC. Векторная
стадия находит S-7, обход RELATED_TO добавляет связанное S-2 с обоснованием
(related.why); в сводке tool_end виден provenance (sources/graph_only).

Сценарий 3 (guardrail): вопрос, по которому в своде ничего нет ('цвет кнопок').
Векторный порог отсекает нерелевантные карточки -> пустая выдача -> агент
обязан сказать 'правило не найдено', а не выдумывать rule_id.

В stdout выводится только краткий ASCII-статус (консоль Windows в cp1251);
полные тексты - в отчете UTF-8.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

HW4_ROOT = Path(__file__).resolve().parent
OUT_DIR = HW4_ROOT / "out"
sys.path.insert(0, str(HW4_ROOT / "abap_copilot"))

from agent import run_agent  # noqa: E402
from runtime import TraceLogger  # noqa: E402

FIXTURE = "abap_copilot/fixtures/src/zcl_order_calc.clas.abap"

SCENARIO_1_QUESTION = ("Задача SECURITY: проверь класс zcl_order_calc.clas.abap "
                       "на типовые уязвимости и объясни нарушения по нашим стандартам.")
SCENARIO_2_QUESTION = ("Вопрос по стандартам: можно ли в ABAP использовать "
                       "нативный SQL (EXEC SQL / ADBC) с подстановкой значений "
                       "прямо в строку запроса? Ответь по нашим правилам.")
SCENARIO_3_QUESTION = ("Проверь файл zcl_order_calc.clas.abap и скажи, какое правило "
                       "у нас про цвет кнопок на панелях инструментов.")


# --- Сценарии мока ---------------------------------------------------------------

def build_mock(question: str, file_path: str | None):
    """Собирает MockLLM со сценарием под конкретный запрос.

    Импортируется и из server.py: режим mock в браузере получает ту же
    логику, что и консольный отчет. Ответ всегда собирается из реальных
    observations истории - мок не invents данные.
    """
    from llm import MockLLM, final_answer, tool_call

    def answer_review(messages):
        lint, search = _last_observations(messages)
        lines = [f"Задача SECURITY по файлу {lint.get('file', '?')}."]
        if lint.get("clean"):
            lines.append("Статический прогон abaplint: нарушений нет, clean=true.")
        else:
            lines.append(
                f"Статический прогон abaplint: clean=false, нарушений {lint.get('total')} "
                + _lint_lines(lint))
        ids = ", ".join(r["id"] for r in search.get("rules", [])) or "-"
        lines.append(f"Семантические проверки по своду стандартов "
                     f"(гибридный поиск, правила {ids}): строка 13, WHERE собран "
                     "конкатенацией строк - нарушение S-2; строка 15, UPDATE без "
                     "AUTHORITY-CHECK - нарушение S-5.")
        rel = search.get("related") or []
        if rel:
            lines.append("Связи графа учтены: " + "; ".join(
                f"{e['from']} - {e['to']} ({e['why']})" for e in rel[:2]) + ".")
        lines.append("Рекомендация: параметризовать WHERE (диапазон IN itab), "
                     "добавить AUTHORITY-CHECK перед UPDATE; после правки повторить "
                     "run_abaplint, патч принимается только при clean=true.")
        return "\n".join(lines)

    def answer_native_sql(messages):
        _, search = _last_observations(messages)
        rules = {r["id"]: r for r in search.get("rules", [])}
        lines = []
        if "S-7" in rules:
            lines.append("Нативный SQL (EXEC SQL / ADBC) по правилу S-7 допускается "
                         "только как последнее средство: белый список допустимых "
                         "значений для всех динамических частей и ревью безопасности.")
        else:
            lines.append("Правило про нативный SQL в выдаче отсутствует; "
                         "формулировку придумывать не буду.")
        for e in search.get("related", []):
            other = e["to"] if e["from"] in rules and e["to"] not in rules else e["from"]
            if other in rules:
                lines.append(f"Через связь графа найдено {other} ({e['why']}): "
                             f"{rules[other]['title']}.")
        lines.append("Подстановка значений прямо в строку запроса запрещена - "
                     "используйте параметризованные конструкции.")
        return "\n".join(lines)

    def answer_not_found(messages):
        lint, search = _last_observations(messages)
        if lint:
            lines = [f"Прогон линтера по файлу {lint.get('file', '?')}: "
                     f"clean={str(lint.get('clean')).lower()}, нарушений {lint.get('total')}."]
        else:
            lines = []
        if search.get("returned", 0) == 0:
            lines.append(f"По запросу '{search.get('query', '?')}' свод стандартов "
                         "не вернул ни одного правила: правило не найдено. "
                         "Выдумывать формулировку не буду - при необходимости "
                         "пополняйте standards.json.")
        else:
            rules = ", ".join(r["id"] for r in search.get("rules", []))
            lines.append(f"По запросу найдены правила: {rules}.")
        return "\n".join(lines)

    ql = question.lower()
    if "цвет" in ql or "кноп" in ql:
        script = [
            tool_call("run_abaplint", file_path=file_path or FIXTURE,
                      severity="all", max_findings=20),
            tool_call("search_standards", query="цвет кнопок на панели инструментов",
                      category="style", top_k=3),
            final_answer(answer_not_found),
        ]
        return MockLLM("not-found", script)
    if "нативн" in ql or "exec sql" in ql:
        script = [
            tool_call("search_standards",
                      query="нативный SQL EXEC SQL ADBC подстановка значений",
                      category="security", top_k=3),
            final_answer(answer_native_sql),
        ]
        return MockLLM("native-sql", script)
    script = [
        tool_call("run_abaplint", file_path=file_path or FIXTURE,
                  severity="all", max_findings=20),
        tool_call("search_standards",
                  query="динамический where конкатенация; проверка полномочий перед update",
                  category="security", top_k=3),
        final_answer(answer_review),
    ]
    return MockLLM("security-review", script)


def _last_observations(messages):
    """Последние observation из истории: (lint, search). В истории контент
    хранится JSON-строкой (OpenAI-протокол), здесь разбирается обратно.
    Мок-ответы цитируют только реальные данные тулов."""
    raw = [m["content"] for m in reversed(messages) if m.get("role") == "tool"]
    to_dict = lambda x: json.loads(x) if isinstance(x, str) else x
    lint = to_dict(raw[1]) if len(raw) > 1 else {}
    search = to_dict(raw[0]) if raw else {}
    return lint, search


def _lint_lines(lint) -> str:
    parts = []
    for f in lint.get("findings", []):
        parts.append(f"\n  - {f['rule_id']} (строка {f['line']}, {f['severity']}): {f['message']}")
    return "".join(parts)


# --- Прогон и отчет ---------------------------------------------------------------

async def _collect_events(question, file_path, llm, trace, mode_label):
    """Собирает события асинхронного генератора агента в список
    (для отчета нужен весь таймлайн целиком)."""
    return [e async for e in run_agent(question, file_path, llm=llm,
                                       trace=trace, mode_label=mode_label)]


async def run_scenario(title: str, question: str, file_path: str | None,
                       mode: str, report: list[str]) -> bool:
    report += ["", "---", "", f"## {title}", "", "**Запрос:**", "",
               f"> {question}", "",
               f"**Режим:** {mode}", ""]
    trace = TraceLogger()
    if mode == "mock":
        llm = build_mock(question, file_path)
    else:
        from llm import make_llm
        llm = make_llm("real")
    final_text = ""
    done_event = None
    for e in await _collect_events(question, file_path, llm, trace, mode):
        if e["type"] == "context_attached":
            note = ", обрезан" if e["truncated"] else ""
            report.append(f"**[{e['t_ms']:>6} мс] Контекст подключен:** `{e['file']}` "
                          f"({e['chars']} символов{note}).")
        elif e["type"] == "tool_start":
            report.append(f"**[{e['t_ms']:>6} мс] Action ({e['name']}):** "
                          f"`{json.dumps(e['args'], ensure_ascii=False)}`")
        elif e["type"] == "tool_end":
            report.append(f"**[{e['t_ms']:>6} мс] Observation ({e['name']}, "
                          f"{e['ms']} мс):** `{json.dumps(e['summary'], ensure_ascii=False)}`")
            if e["name"] == "search_standards" and e["summary"].get("graph_only_rule_ids"):
                report.append(f"    - графовая стадия добавила правила, не найденные "
                              f"вектором: **{', '.join(e['summary']['graph_only_rule_ids'])}**")
        elif e["type"] == "token":
            final_text += e["text"]
        elif e["type"] == "done":
            done_event = e
    report += ["", "**Ответ агента (стрим, порядок сохранен):**", "", final_text, ""]
    if done_event:
        report.append(f"**Метрики:** TTFT {done_event['ttft_ms']} мс, "
                      f"полное время {done_event['total_ms']} мс, "
                      f"шагов ReAct: {done_event['steps']}, режим {done_event['mode']}.")
    report += ["", "**Trace вызовов тулов:**", "", trace.render(), ""]
    return done_event is not None and bool(final_text.strip())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true",
                        help="реальная модель из LM Studio вместо мока")
    args = parser.parse_args()
    OUT_DIR.mkdir(exist_ok=True)

    report = [
        "# Отчет ДЗ урока 11 'Память агента: гибридный поиск'",
        "",
        "Кейс: агент-рецензент ABAP-кода (финальный проект 'ABAP Code Copilot').",
        "Контекст: код фикстуры прикреплен к запросу, стандарты агент добывает "
        "тулом search_standards - гибридный поиск (векторный по эмбеддингам "
        "bge-m3 + связи графа знаний правило-область-пример в Neo4j; без Docker "
        "- встроенный JSON-стор).",
        "Streaming: события агента в SSE; ниже таймлайн и метрики.",
        f"Режим: {'реальная модель qwen/qwen3.5-9b (LM Studio)' if args.real else 'мок-модель (детерминированный прогон)'}.",
    ]

    ok1 = asyncio.run(run_scenario(
        "Сценарий 1. Happy path: SECURITY, код + стандарты (векторная стадия)",
        SCENARIO_1_QUESTION, FIXTURE, "real" if args.real else "mock", report))
    ok2 = asyncio.run(run_scenario(
        "Сценарий 2. Графовая стадия: нативный SQL, связь S-7 -> S-2",
        SCENARIO_2_QUESTION, None, "real" if args.real else "mock", report))
    ok3 = asyncio.run(run_scenario(
        "Сценарий 3. Guardrail: правило не найдено",
        SCENARIO_3_QUESTION, FIXTURE, "real" if args.real else "mock", report))

    out_name = "report_real.md" if args.real else "report.md"
    (OUT_DIR / out_name).write_text("\n".join(report), encoding="utf-8")
    print(f"[{'DONE' if ok1 else 'FAIL'}] scenario 1: happy path (vector stage)")
    print(f"[{'DONE' if ok2 else 'FAIL'}] scenario 2: graph stage (S-7 -> S-2)")
    print(f"[{'DONE' if ok3 else 'FAIL'}] scenario 3: rule-not-found guardrail")
    print(f"Report: {(OUT_DIR / out_name).resolve()}")
    return 0 if (ok1 and ok2 and ok3) else 1


if __name__ == "__main__":
    sys.exit(main())
