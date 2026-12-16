"""FastAPI: три транспорта ответа агента (шаг 3 ДЗ).

  GET  /              веб-клиент (web/index.html)
  POST /chat          блокирующий JSON: весь ответ целиком (для сравнения)
  POST /chat/stream   SSE: события агента потоком (основной режим)

SSE-формат: id + event + data + пустая строка (лекция 8). Разрыв соединения
останавливает генерацию: is_disconnected прекращает выдачу, GeneratorExit
закрывает генератор агента.

Запуск из корня HW4:  python -m uvicorn abap_copilot.server:app --port 8000
Режим модели: LLM_MODE=real|mock, либо поле mode в теле запроса (override).
"""
import json
import sys
from pathlib import Path

# Пакет импортируется и как abap_copilot.server (uvicorn), и по отдельным
# модулям (demo.py); чтобы sibling-импорты работали в обоих случаях,
# папка пакета добавляется в sys.path до импорта соседей.
_PKG_DIR = Path(__file__).resolve().parent
if str(_PKG_DIR) not in sys.path:
    sys.path.insert(0, str(_PKG_DIR))

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from agent import run_agent
from llm import make_llm
from runtime import TraceLogger
from tools import PathValidationError, resolve_project_file

app = FastAPI(title="ABAP Code Copilot - ДЗ урока 11: память агента (гибридный поиск)")
WEB = Path(__file__).resolve().parent.parent / "web" / "index.html"


def _check_context_path(file_path: str | None) -> None:
    """Ранняя валидация пути прикрепляемого кода (замечание ревью ДЗ3):
    недопустимый путь -> HTTP 400 с подсказкой еще до старта ответа. Для
    /chat/stream это важно: после начала SSE-потока статус уже не изменить.
    build_messages проверит путь еще раз - проверка дешевая (stat)."""
    if not file_path:
        return
    try:
        resolve_project_file(file_path)
    except PathValidationError as exc:
        raise HTTPException(status_code=400,
                            detail=f"{exc.message} ({exc.hint})") from exc


class Ask(BaseModel):
    question: str
    file_path: str | None = None
    mode: str | None = None  # real | mock; override переменной LLM_MODE


def _llm_for(ask: Ask):
    llm = make_llm(ask.mode)
    if llm is None:  # mock: создается в demo.py вместе со сценарием; здесь -
        # дефолтный мок-сценарий из demo для ручных запросов из браузера
        from demo import build_mock
        return build_mock(ask.question, ask.file_path)
    return llm


@app.get("/")
async def index():
    return FileResponse(WEB)


@app.post("/chat")
async def chat(ask: Ask):
    """Блокирующий вызов: собирает весь ответ (для сравнения задержек).
    Текст шагов, закончившихся вызовом тула, в ответ не входит (tokens_retracted).
    Недопустимый file_path -> HTTP 400 с подсказкой."""
    _check_context_path(ask.file_path)
    trace = TraceLogger()
    text, meta = "", {}
    async for e in run_agent(ask.question, ask.file_path, llm=_llm_for(ask),
                             trace=trace, mode_label=ask.mode or "real"):
        if e["type"] == "token":
            text += e["text"]
        elif e["type"] == "tokens_retracted" and e["chars"] > 0:
            text = text[:-e["chars"]]
        elif e["type"] == "done":
            meta = {k: v for k, v in e.items() if k not in ("type", "t_ms")}
    return {"answer": text, **meta}


@app.post("/chat/stream")
async def chat_stream(ask: Ask, request: Request):
    """SSE: события агента в поток; уход клиента останавливает генерацию.
    Недопустимый file_path -> HTTP 400 до старта потока (после начала
    SSE статус ответа уже не изменить)."""
    _check_context_path(ask.file_path)

    async def events():
        trace = TraceLogger()
        n = 0
        gen = run_agent(ask.question, ask.file_path, llm=_llm_for(ask),
                        trace=trace, mode_label=ask.mode or "real")
        try:
            async for e in gen:
                if await request.is_disconnected():
                    break
                n += 1
                yield (f"id: {n}\n"
                       f"event: {e['type']}\n"
                       f"data: {json.dumps(e, ensure_ascii=False)}\n\n")
        finally:
            await gen.aclose()  # остановить шаги агента при разрыве

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})
