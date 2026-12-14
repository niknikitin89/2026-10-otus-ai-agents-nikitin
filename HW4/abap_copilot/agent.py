"""Агент-рецензент ABAP-кода: ReAct-цикл как поток событий (шаг 2-3 ДЗ).

run_agent() - асинхронный генератор. Модель предлагает вызовы тулов,
runtime исполняет, observation возвращается модели (лекции 4/6); токены
финального ответа выходят в поток по мере генерации (лекция 8). Каждый
ответ мок-модели собирается из реальных observations, ничего не выдумывается.

События (t_ms - мс с начала запуска):
  {"type": "context_attached", "file", "chars", "t_ms"}  код прикреплен к запросу
  {"type": "token", "text", "t_ms"}                      кусок ответа модели
  {"type": "tool_start", "name", "args", "t_ms"}         агент вызвал тул
  {"type": "tool_end", "name", "ms", "summary", "t_ms"}  тул ответил (компактная сводка)
  {"type": "done", "ttft_ms", "total_ms", "mode", "steps", "t_ms"}

Подключение контекста (шаг 2 ДЗ) - два пути:
  1. Код проверяемого файла прикрепляется к сообщению пользователя
     (context_attached) и видим модели в каждом шаге ReAct.
  2. Стандарты агент добывает сам тулом search_standards (RAG-as-tool,
     как в ДЗ1), вердикт обязан ссылаться только на найденные rule_id.

Отмена: генератор останавливается, когда клиент закрывает поток
(server.py проверяет is_disconnected); незавершенный async-генератор
закрывается aclose, тул в рабочем потоке не прерывается посреди шага,
но новые шаги не начинаются.
"""
import asyncio
import json
import time
from pathlib import Path
from typing import AsyncIterator

from tools import HW4_ROOT, TOOLS_OPENAI
from runtime import TraceLogger, run_tool_async

MAX_STEPS = 6            # защита от dead loop
CODE_CONTEXT_LIMIT = 8000  # обрезка прикрепляемого кода, чтобы не раздувать промпт

SYSTEM_PROMPT = (
    "You are an ABAP code review agent (case: ABAP Code Copilot). "
    "Workflow for a review request: (1) run the run_abaplint tool on the file; "
    "(2) use search_standards to ground semantic findings in concrete rules; "
    "(3) answer in Russian, compactly. "
    "TOOL DISCIPLINE: for run_abaplint use the exact file_path from the "
    "attached code file line in the user message; for search_standards make "
    "at most 2 attempts total, both about the user's actual question - if "
    "the rules list is empty, do not invent more query phrasings and do not "
    "switch to unrelated topics, state plainly in the final answer that no "
    "matching standard was found. Do not volunteer findings for topics the "
    "user did not ask about. "
    "SECURITY GUARDRAIL: cite only rule ids returned by search_standards; "
    "never invent rule ids. Combine linter findings (rule_id, line, severity) "
    "with semantic analysis of the attached code."
)


def build_messages(question: str, file_path: str | None) -> tuple[list[dict], dict | None]:
    """Собирает стартовый контекст: system + вопрос + прикрепленный код.

    Возвращает (messages, информация о прикрепленном файле | None).
    Относительные пути резолвятся от корня ДЗ, как в тулах.
    """
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT
         + "\nAvailable tools are provided in the request."},
        {"role": "user", "content": question},
    ]
    if not file_path:
        return messages, None

    p = Path(file_path)
    if not p.is_absolute():
        p = HW4_ROOT / p
    info = {"file": file_path, "chars": 0, "truncated": False}
    if p.is_file():
        code = p.read_text(encoding="utf-8", errors="replace")
        if len(code) > CODE_CONTEXT_LIMIT:
            code = code[:CODE_CONTEXT_LIMIT]
            info["truncated"] = True
        info["chars"] = len(code)
        messages[-1]["content"] = (
            f"{question}\n\nAttached code file `{file_path}`:\n"
            f"```abap\n{code}\n```"
        )
    return messages, info


async def run_agent(question: str, file_path: str | None = None,
                    llm=None, trace: TraceLogger | None = None,
                    mode_label: str = "real") -> AsyncIterator[dict]:
    """Запуск агента; каждое событие - dict (см. модульную шапку)."""
    t0 = time.perf_counter()
    ttft_ms = None
    steps = 0

    def ev(**fields) -> dict:
        return {"t_ms": round((time.perf_counter() - t0) * 1000), **fields}

    messages, ctx_info = build_messages(question, file_path)
    if ctx_info is not None:
        yield ev(type="context_attached", **ctx_info)

    for _ in range(MAX_STEPS):
        steps += 1
        content_text = ""
        response = None
        async for piece in llm.stream_chat(messages, TOOLS_OPENAI):
            if piece["type"] == "content_delta":
                if ttft_ms is None:
                    ttft_ms = round((time.perf_counter() - t0) * 1000)
                content_text += piece["text"]
                yield ev(type="token", text=piece["text"])
            elif piece["type"] == "response":
                response = piece
        assert response is not None
        message = response["message"]

        tool_calls = message.get("tool_calls")
        if not tool_calls:
            break  # финальный текстовый ответ

        # Action: runtime исполняет предложенные моделью вызовы
        messages.append(message)
        for call in tool_calls:
            name = call["function"]["name"]
            try:
                args = json.loads(call["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            yield ev(type="tool_start", name=name, args=args)
            ts = time.perf_counter()
            observation = await run_tool_async(name, args, trace=trace)
            tool_ms = round((time.perf_counter() - ts) * 1000)
            yield ev(type="tool_end", name=name, ms=tool_ms,
                     summary=_summarize(observation))
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                             "content": json.dumps(observation, ensure_ascii=False)})
    else:
        yield ev(type="token",
                 text="\n\n[Достигнут лимит шагов агента, ответ неполный.]")

    yield ev(type="done", ttft_ms=ttft_ms or 0,
             total_ms=round((time.perf_counter() - t0) * 1000),
             mode=mode_label, steps=steps)


def _summarize(observation: dict) -> dict:
    """Компактная сводка observation для события tool_end (в таймлайн UI)."""
    if observation.get("status") != "OK":
        return {"status": "ERROR", "error_class": observation.get("error_class"),
                "message": observation.get("message")}
    if "clean" in observation:  # run_abaplint
        return {"status": "OK", "clean": observation["clean"],
                "total": observation["total"],
                "by_severity": observation.get("total_by_severity")}
    # search_standards: provenance гибридного поиска (вектор / связи графа)
    rules = observation.get("rules", [])
    return {"status": "OK", "returned": observation.get("returned"),
            "rule_ids": [r["id"] for r in rules],
            "backend": observation.get("backend"),
            "graph_only_rule_ids": [r["id"] for r in rules
                                    if r.get("sources") == ["graph"]]}
