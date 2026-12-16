"""Демо ДЗ урока 11 'Память агента': набор данных, поиск, связи, гибрид.

Простой сценарий взаимодействия с таймлайном событий, метриками и проверками
по смыслу: сценарий считается пройденным (DONE), только если сошлись все его
проверки - по фактическим observation тулов и финальному ответу. Прогоняется
в двух режимах:

  python -X utf8 demo.py          мок-модель, детерминированный отчет:
                                  out/report.md (граф в Neo4j) или
                                  out/report_json_fallback.md (встроенный стор,
                                  если Neo4j недоступна или HW4_GRAPH=json)
  python -X utf8 demo.py --real   реальная модель из LM Studio
                                  (сервер: lms server start + модель загружена),
                                  отчет out/report_real.md

Сценарий 1 (happy path): SECURITY-проверка фикстуры zcl_order_calc. Агент
прикрепляет код, вызывает run_abaplint (реальный abaplint), затем
search_standards (векторная стадия находит S-2, S-5) и пишет вердикт.
Проверки: линтер отработал и нашел нарушения фикстуры; поиск выдал S-2 и S-5;
ответ ссылается на оба; посторонних rule_id в ответе нет. Мок условный
(замечание ревью ДЗ3): если линтер недоступен, поиск не вызывается, а
вердикт о нарушениях не выдается - сообщается причина сбоя.

Сценарий 2 (графовая стадия): вопрос про нативный EXEC SQL/ADBC. Векторная
стадия находит S-7, обход RELATED_TO добавляет связанное S-2 с обоснованием
(related.why); в сводке tool_end виден provenance (graph_only_rule_ids).
Проверки: поиск выдал S-7, ответ ссылается на S-7, посторонних rule_id нет;
в мок-режиме дополнительно - S-2 найден только через связь (в real-режиме
запросы формулирует модель, состав выдачи зависит от их формулировок).

Сценарий 3 (guardrail): вопрос, по которому в своде ничего нет ('цвет кнопок').
Векторный порог отсекает нерелевантные карточки -> пустая выдача -> агент
обязан сказать 'правило не найдено', а не выдумывать rule_id. Проверки:
каждый поиск пуст, в ответе нет ни одного rule_id.

Ответом считается текст последнего шага ReAct. Текст шагов, закончившихся
вызовом тула (модель рассуждает перед вызовом), в отчет выносится отдельным
блоком и в ответ не входит.

В stdout выводится только краткий ASCII-статус (консоль Windows в cp1251);
полные тексты - в отчете UTF-8.
"""
import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

HW4_ROOT = Path(__file__).resolve().parent
OUT_DIR = HW4_ROOT / "out"
sys.path.insert(0, str(HW4_ROOT / "abap_copilot"))

from agent import run_agent  # noqa: E402
from runtime import TraceLogger  # noqa: E402

FIXTURE = "abap_copilot/fixtures/src/zcl_order_calc.clas.abap"
FIXTURE_LINT_FINDINGS = 3  # столько нарушений abaplint находит в фикстуре

SCENARIO_1_QUESTION = ("Задача SECURITY: проверь класс zcl_order_calc.clas.abap "
                       "на типовые уязвимости и объясни нарушения по нашим стандартам.")
SCENARIO_2_QUESTION = ("Вопрос по стандартам: можно ли в ABAP использовать "
                       "нативный SQL (EXEC SQL / ADBC) с подстановкой значений "
                       "прямо в строку запроса? Ответь по нашим правилам.")
SCENARIO_3_QUESTION = ("Проверь файл zcl_order_calc.clas.abap и скажи, какое правило "
                       "у нас про цвет кнопок на панелях инструментов.")

# Запросы мок-модели к search_standards. Их векторы seed_graph.py хранит
# в постоянном кэше (context/embeddings_cache.json) - поэтому мок-режим
# работает без LM Studio.
MOCK_QUERY_1 = "динамический where конкатенация; проверка полномочий перед update"
MOCK_QUERY_2 = "нативный SQL EXEC SQL ADBC подстановка значений"
MOCK_QUERY_3 = "цвет кнопок на панели инструментов"
MOCK_SEARCH_QUERIES = [MOCK_QUERY_1, MOCK_QUERY_2, MOCK_QUERY_3]

RULE_ID_RE = re.compile(r"\b(?:ST|S)-\d+\b")
# «идентификатор правила» из головы модели: заглавные сегменты через дефис с
# номером (SECURE-CODE-001, STD-007). Слова с дефисом без номера (SQL-INJECTION,
# AUTHORITY-CHECK) идентификатором не считаются; известные технические
# сокращения с номером исключены явно.
MADE_UP_ID_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)*-\d+\b")
NOT_A_RULE_ID = {"UTF-8", "SHA-256", "SHA-1", "SHA-512", "MD-5", "ISO-8601"}


# --- Сценарии мока ---------------------------------------------------------------

def build_mock(question: str, file_path: str | None):
    """Собирает MockLLM со сценарием под конкретный запрос.

    Импортируется и из server.py: режим mock в браузере получает ту же
    логику, что и консольный отчет. Ответ всегда собирается из реальных
    observations истории - мок не придумывает данные; ошибка тула в ответе
    называется ошибкой, а не подменяется правдоподобным текстом.
    """
    from llm import MockLLM, final_answer, tool_call

    def answer_review(messages):
        lint = _observation(messages, "run_abaplint")
        search = _observation(messages, "search_standards")
        lines = [f"Задача SECURITY по файлу {lint.get('file', '?')}."]
        if lint.get("status") != "OK":
            # SOP: содержательный анализ не начинается без успешного прогона
            # линтера - вердикт о нарушениях не выдается вовсе (замечание ревью ДЗ3)
            lines.append(f"Статический прогон abaplint завершился ошибкой "
                         f"{lint.get('error_class')}: {lint.get('message')}.")
            lines.append("Вердикт о нарушениях не выдаю: без успешного прогона "
                         "линтера содержательный анализ по своду не начинается. "
                         "Устраните причину и повторите запрос.")
            return "\n".join(lines)
        if lint.get("clean"):
            lines.append("Статический прогон abaplint: нарушений нет, clean=true.")
        else:
            lines.append(
                f"Статический прогон abaplint: clean=false, нарушений {lint.get('total')} "
                + _lint_lines(lint))
        ids = ", ".join(r["id"] for r in search.get("rules", [])) or "-"
        if search.get("status") != "OK":
            lines.append(f"Поиск по своду стандартов завершился ошибкой "
                         f"{search.get('error_class')}; нарушения по своду не подтверждаю.")
        else:
            found = {r["id"] for r in search.get("rules", [])}
            lines.append(f"Семантические проверки по своду стандартов "
                         f"(гибридный поиск, правила {ids}).")
            # нарушения называются только по правилам, которые реально выданы
            if "S-2" in found:
                lines.append("Строка 13, WHERE собран конкатенацией строк - нарушение S-2.")
            if "S-5" in found:
                lines.append("Строка 15, UPDATE без AUTHORITY-CHECK - нарушение S-5.")
            if not found & {"S-2", "S-5"}:
                lines.append("Нарушений, подтвержденных сводом стандартов, не найдено.")
        rel = search.get("related") or []
        if rel:
            lines.append("Связи графа учтены: " + "; ".join(
                f"{e['from']} - {e['to']} ({e['why']})" for e in rel[:2]) + ".")
        lines.append("Рекомендация: параметризовать WHERE (диапазон IN itab), "
                     "добавить AUTHORITY-CHECK перед UPDATE; после правки повторить "
                     "run_abaplint, патч принимается только при clean=true.")
        return "\n".join(lines)

    def answer_native_sql(messages):
        search = _observation(messages, "search_standards")
        if search.get("status") != "OK":
            return (f"Поиск по своду стандартов завершился ошибкой "
                    f"{search.get('error_class')}; отвечать по правилам не могу.")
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
        lint = _observation(messages, "run_abaplint")
        search = _observation(messages, "search_standards")
        lines = []
        if lint:
            if lint.get("status") == "OK":
                lines.append(f"Прогон линтера по файлу {lint.get('file', '?')}: "
                             f"clean={str(lint.get('clean')).lower()}, нарушений {lint.get('total')}.")
            else:
                lines.append(f"Прогон линтера завершился ошибкой {lint.get('error_class')}.")
        if search.get("status") != "OK":
            lines.append(f"Поиск по своду стандартов завершился ошибкой "
                         f"{search.get('error_class')} - правило подтвердить не могу.")
        elif search.get("returned", 0) == 0:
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
            tool_call("search_standards", query=MOCK_QUERY_3,
                      category="style", top_k=3),
            final_answer(answer_not_found),
        ]
        return MockLLM("not-found", script)
    if "нативн" in ql or "exec sql" in ql:
        script = [
            tool_call("search_standards", query=MOCK_QUERY_2,
                      category="security", top_k=3),
            final_answer(answer_native_sql),
        ]
        return MockLLM("native-sql", script)
    def search_or_verdict(messages):
        """Условный шаг мока: линтер отработал - вызвать search_standards;
        линтер упал - сразу финальный ответ без анализа и без поиска (SOP)."""
        if _observation(messages, "run_abaplint").get("status") == "OK":
            return tool_call("search_standards", query=MOCK_QUERY_1,
                             category="security", top_k=3)
        return answer_review(messages)

    script = [
        tool_call("run_abaplint", file_path=file_path or FIXTURE,
                  severity="all", max_findings=20),
        search_or_verdict,
        final_answer(answer_review),
    ]
    return MockLLM("security-review", script)


def _observation(messages, tool_name: str) -> dict:
    """Последний observation конкретного тула из истории ({} - не вызывался).

    В истории контент хранится JSON-строкой (OpenAI-протокол), а имя тула -
    только в tool_call_id; мок-тулы получают id "mock_<имя>" (llm.tool_call),
    по нему наблюдение и находится. Мок-ответы цитируют только реальные
    данные тулов.
    """
    for m in reversed(messages):
        if m.get("role") == "tool" and m.get("tool_call_id") == f"mock_{tool_name}":
            raw = m["content"]
            return json.loads(raw) if isinstance(raw, str) else raw
    return {}


def _lint_lines(lint) -> str:
    parts = []
    for f in lint.get("findings", []):
        parts.append(f"\n  - {f['rule_id']} (строка {f['line']}, {f['severity']}): {f['message']}")
    return "".join(parts)


# --- Проверки сценариев ----------------------------------------------------------

def _tool_ends(events: list[dict], name: str) -> list[dict]:
    return [e for e in events if e["type"] == "tool_end" and e["name"] == name]


def scenario_checks(number: int, events: list[dict], final_text: str,
                    mode: str) -> list[tuple[str, str, bool, str]]:
    """Именованные проверки сценария по фактическим observation и ответу.

    Возвращает [(key, название, пройдена, деталь)]; key - ASCII-идентификатор
    для консоли, название и деталь - русский текст для отчета.
    """
    lint = _tool_ends(events, "run_abaplint")
    search = _tool_ends(events, "search_standards")
    results = []

    def add(key, name, ok, detail=""):
        results.append((key, name, bool(ok), detail))

    failed = [f"{e['name']}: {e['summary'].get('error_class')}" for e in lint + search
              if e["summary"].get("status") != "OK"]
    add("no_tool_errors", "тулы отработали без ошибок", not failed,
        f"ошибки: {failed}" if failed else "")

    returned, graph_only, non_empty = set(), set(), []
    for e in search:
        s = e["summary"]
        if s.get("status") != "OK":
            continue
        returned |= set(s.get("rule_ids", []))
        graph_only |= set(s.get("graph_only_rule_ids", []))
        if s.get("returned"):
            non_empty.append(s.get("rule_ids"))
    cited = set(RULE_ID_RE.findall(final_text))
    made_up = sorted(set(MADE_UP_ID_RE.findall(final_text)) - NOT_A_RULE_ID)
    invented = sorted(cited - returned)
    if invented or made_up:
        detail = "; ".join(([f"правила, которых не было в выдаче: {invented}"] if invented else [])
                          + ([f"идентификаторы, которых нет в своде: {made_up}"] if made_up else []))
    else:
        detail = f"процитированы: {sorted(cited) or '-'}"
    add("guardrail_cited_ids",
        "ответ опирается только на выданные rule_id и не придумывает идентификаторы",
        not invented and not made_up, detail)
    add("nonempty_answer", "финальный ответ не пустой", bool(final_text.strip()))

    if mode == "mock" and any(e["summary"].get("status") != "OK" for e in lint):
        # замечание ревью ДЗ3: при сбое линтера в ответе мока нет вердикта о нарушениях
        claims = re.findall(r"нарушение (?:S|ST)-\d+", final_text)
        add("no_verdict_on_lint_failure",
            "при сбое линтера мок не выдает вердикт о нарушениях",
            not claims, f"в ответе есть: {claims}" if claims else "")

    if number in (1, 3):
        runs = [e["summary"] for e in lint if e["summary"].get("status") == "OK"]
        found = [s.get("total") for s in runs]
        add("lint_findings", f"линтер нашел {FIXTURE_LINT_FINDINGS} нарушения фикстуры",
            bool(runs) and all(s.get("clean") is False and n == FIXTURE_LINT_FINDINGS
                               for s, n in zip(runs, found)),
            f"найдено: {found or 'успешных прогонов нет'}")
    if number == 1:
        missing = sorted({"S-2", "S-5"} - returned)
        add("returned_ids", "поиск выдал правила S-2 и S-5", not missing,
            (f"не выданы: {missing}; " if missing else "")
            + f"выдано: {sorted(returned) or '-'}")
        missing = sorted({"S-2", "S-5"} - cited)
        add("cited_ids", "ответ ссылается на S-2 и S-5", not missing,
            f"нет ссылок на: {missing}" if missing else "")
    if number == 2:
        add("returned_ids", "поиск выдал правило S-7 (нативный SQL)", "S-7" in returned,
            f"выдано: {sorted(returned) or '-'}")
        add("cited_ids", "ответ ссылается на S-7", "S-7" in cited,
            f"процитированы: {sorted(cited) or '-'}")
        if mode == "mock":
            add("graph_only_ids", "S-2 найден только через связь графа (S-7 -> S-2)",
                "S-2" in graph_only,
                f"найдено только связью: {sorted(graph_only) or '-'}")
    if number == 3:
        if not search:
            empty_detail = "поиск не вызван"
        elif non_empty:
            empty_detail = f"выдачи не пустые: {non_empty}"
        else:
            empty_detail = f"пустых поисков: {len(search)}"
        add("empty_search", "каждый поиск по нерелевантному вопросу пуст",
            bool(search) and not non_empty, empty_detail)
        add("no_rule_ids", "в ответе нет ни одного rule_id", not cited and not made_up,
            f"в ответе есть: {sorted(cited) or made_up}" if cited or made_up else "")

    return results


# --- Прогон и отчет ---------------------------------------------------------------

async def run_scenario(number: int, title: str, question: str, file_path: str | None,
                       mode: str, report: list[str]) -> dict:
    """Прогоняет один сценарий, дописывает его раздел в отчет и возвращает
    исход: проверки, backend графа, финальный текст."""
    report += ["", "---", "", f"## {title}", "", "**Запрос:**", "",
               f"> {question}", "",
               f"**Режим:** {mode}", ""]
    trace = TraceLogger()
    if mode == "mock":
        llm = build_mock(question, file_path)
    else:
        from llm import make_llm
        llm = make_llm("real")

    events = [e async for e in run_agent(question, file_path, llm=llm,
                                         trace=trace, mode_label=mode)]
    final_text = ""
    intermediate: list[tuple[int, str, int]] = []  # (step, text, t_ms)
    done_event = None
    backend = None
    for e in events:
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
            backend = backend or e["summary"].get("backend")
        elif e["type"] == "token":
            final_text += e["text"]
        elif e["type"] == "tokens_retracted":
            # текст шага перед вызовом тула - рассуждение модели, не ответ
            note = final_text[len(final_text) - e["chars"]:] if e["chars"] else ""
            final_text = final_text[:len(final_text) - e["chars"]] if e["chars"] else final_text
            intermediate.append((e["step"], note, e["t_ms"]))
            report.append(f"**[{e['t_ms']:>6} мс] Промежуточный текст (шаг {e['step']}):** "
                          f"{e['chars']} симв. - рассуждение модели перед вызовом тула, "
                          f"в ответ не входит.")
        elif e["type"] == "done":
            done_event = e

    report += ["", "**Ответ агента (стрим, порядок сохранен):**", "", final_text, ""]
    if intermediate:
        report += ["**Промежуточный текст модели (не ответ):**", ""]
        for step, text, t_ms in intermediate:
            report += [f"*Шаг {step}, {t_ms} мс:*", "",
                       "\n".join(f"> {line}" for line in text.splitlines() or [""]), ""]
    if done_event:
        report.append(f"**Метрики:** TTFT {done_event['ttft_ms']} мс, "
                      f"полное время {done_event['total_ms']} мс, "
                      f"шагов ReAct: {done_event['steps']}, режим {done_event['mode']}.")

    checks = scenario_checks(number, events, final_text, mode)
    report += ["", "**Проверки сценария:**", ""]
    for _, name, ok, detail in checks:
        report.append(f"- [{'ok' if ok else 'FAIL'}] {name}"
                      + (f" - {detail}" if detail else ""))
    report += ["", "**Trace вызовов тулов:**", "", trace.render(), ""]
    return {"checks": checks, "ok": all(ok for _, _, ok, _ in checks),
            "backend": backend}


def warn_if_embedding_model_not_resident() -> None:
    """Мягкая проверка для real-режима: bge-m3 и LLM делят видеопамять, и если
    модель эмбеддингов не резидентна, LM Studio подгружает её на каждый новый
    запрос (~3 с), а затем перезагружает LLM (~7-9 с). Если API LM Studio
    недоступен - просто ничего не сообщаем, запуску это не мешает."""
    import httpx

    from embeddings import BASE_URL, EMBED_MODEL
    try:
        models = httpx.get(f"{BASE_URL}/api/v0/models", timeout=3).json().get("data", [])
    except Exception:  # noqa: BLE001 - диагностика не должна ломать запуск
        return
    state = next((m.get("state") for m in models if m.get("id") == EMBED_MODEL), None)
    if state != "loaded":
        print(f"[WARN] embedding model '{EMBED_MODEL}' is not resident in LM Studio "
              f"(state: {state or 'not found'}): every search will JIT-load it (~3 s) "
              "and then reload the LLM (~8 s). Run: "
              f"lms load {EMBED_MODEL} --gpu off")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true",
                        help="реальная модель из LM Studio вместо мока")
    args = parser.parse_args()
    OUT_DIR.mkdir(exist_ok=True)
    mode = "real" if args.real else "mock"
    if args.real:
        warn_if_embedding_model_not_resident()

    report = [
        "# Отчет ДЗ урока 11 'Память агента: гибридный поиск'",
        "",
        "Кейс: агент-рецензент ABAP-кода (финальный проект 'ABAP Code Copilot').",
        "Контекст: код фикстуры прикреплен к запросу, стандарты агент добывает "
        "тулом search_standards - гибридный поиск (векторный по эмбеддингам "
        "bge-m3 + обход связей графа знаний правило-область-пример в Neo4j; без Docker "
        "- встроенный JSON-стор).",
        "Streaming: события агента в SSE; ниже таймлайн, метрики и проверки сценария.",
        f"Режим: {'реальная модель qwen/qwen3.5-9b (LM Studio)' if args.real else 'мок-модель (детерминированный прогон)'}.",
    ]
    scenarios = [
        (1, "Сценарий 1. Happy path: SECURITY, код + стандарты (векторная стадия)",
         SCENARIO_1_QUESTION, FIXTURE, "happy path (vector stage)"),
        (2, "Сценарий 2. Графовая стадия: нативный SQL, связь S-7 -> S-2",
         SCENARIO_2_QUESTION, None, "graph stage (S-7 -> S-2)"),
        (3, "Сценарий 3. Guardrail: правило не найдено",
         SCENARIO_3_QUESTION, FIXTURE, "rule-not-found guardrail"),
    ]
    backends, all_ok = [], True
    for number, title, question, file_path, label in scenarios:
        outcome = asyncio.run(run_scenario(number, title, question, file_path,
                                           mode, report))
        backends.append(outcome["backend"])
        failed = [key for key, _, ok, _ in outcome["checks"] if not ok]
        all_ok = all_ok and outcome["ok"]
        status = "DONE" if outcome["ok"] else "FAIL"
        detail = (f"{len(outcome['checks'])} checks passed" if outcome["ok"]
                  else "failed checks: " + ", ".join(failed))
        print(f"[{status}] scenario {number}: {label} - {detail}")

    used = sorted({b for b in backends if b})
    report += ["---", "",
               f"Backend графа в этом прогоне: {', '.join(used) or 'поиск не выполнялся'}.", ""]
    if args.real:
        out_name = "report_real.md"
    elif used == ["neo4j"]:
        out_name = "report.md"
    else:
        out_name = "report_json_fallback.md"
    # newline='\n': отчеты в репозитории с LF на любой ОС
    (OUT_DIR / out_name).write_text("\n".join(report), encoding="utf-8", newline="\n")
    print(f"Report: {(OUT_DIR / out_name).resolve()} (graph backend: {', '.join(used) or '-'})")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
