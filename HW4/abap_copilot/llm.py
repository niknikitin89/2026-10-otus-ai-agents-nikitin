"""Провайдеры LLM за единым стриминговым интерфейсом.

Оба провайдера реализуют stream_chat(messages, tools) -> AsyncIterator событий:
  {"type": "content_delta", "text": str}   кусок текста ответа
  {"type": "response", "message": dict, "finish_reason": str}
                                           полное сообщение ассистента для истории
                                           (content и/или tool_calls в OpenAI-формате)

LMStudioLLM - реальная модель: локальный сервер LM Studio (OpenAI-совместимый
/v1/chat/completions), stream=True, reasoning_effort="none" (Qwen3.5 думает по
умолчанию; проверено 05.12.2026: из способов отключения thinking работает
только этот параметр LM Studio). Транспорт - httpx.AsyncClient: в окружении
нет пакета openai, httpx есть, и это заодно показывает устройство SSE-потока.

MockLLM - детерминированный прогон для отчета и тестов: сценарий из demo.py,
текст финального ответа стримится кусочками по 4-6 слов с паузой ~30 мс,
чтобы поток токенов был видимым, как у реальной модели.

Выбор режима: LLM_MODE=real|mock (см. make_llm).
"""
import asyncio
import json
import os
from typing import AsyncIterator

import httpx

DEFAULT_BASE_URL = os.environ.get("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1")
DEFAULT_MODEL = os.environ.get("LLM_MODEL", "qwen/qwen3.5-9b")

MOCK_CHUNK_DELAY_SEC = 0.03  # пауза между кусочками финального ответа мок-модели


class LMStudioLLM:
    """Реальная модель на локальном сервере LM Studio."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL, model: str = DEFAULT_MODEL):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.name = f"real:{model}"

    async def stream_chat(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[dict]:
        """SSE-поток /chat/completions: delta.content -> content_delta,
        delta.tool_calls копятся по index до конца шага (кусок аргументов
        - не JSON, собирать можно только целиком)."""
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "stream": True,
            "temperature": 0.2,
            "reasoning_effort": "none",  # без этого Qwen3.5 думает 9+ с до ответа
        }
        accumulated_calls: dict[int, dict] = {}
        finish_reason = None
        text_parts: list[str] = []

        async with httpx.AsyncClient(timeout=120) as client:
            async with client.stream(
                "POST", f"{self.base_url}/chat/completions", json=payload
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line.startswith("data: "):
                        continue  # keep-alive комментарии и пустые строки
                    chunk_raw = line[len("data: "):]
                    if chunk_raw.strip() == "[DONE]":
                        break
                    chunk = json.loads(chunk_raw)
                    if not chunk.get("choices"):
                        continue
                    choice = chunk["choices"][0]
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        text_parts.append(delta["content"])
                        yield {"type": "content_delta", "text": delta["content"]}
                    for tc in delta.get("tool_calls") or []:
                        c = accumulated_calls.setdefault(
                            tc.get("index", 0), {"id": "", "name": "", "arguments": ""}
                        )
                        if tc.get("id"):
                            c["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            c["name"] = fn["name"]
                        if fn.get("arguments"):
                            c["arguments"] += fn["arguments"]
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]

        message: dict = {"role": "assistant",
                         "content": "".join(text_parts) or None}
        if accumulated_calls:
            message["tool_calls"] = [
                {"id": c["id"] or f"call_{i}", "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                for i, c in sorted(accumulated_calls.items())
            ]
        yield {"type": "response", "message": message,
               "finish_reason": finish_reason or "stop"}


class MockLLM:
    """Детерминированный имитатор: заранее написанная последовательность шагов.

    Элементы сценария (из demo.py):
      tool_call("имя", **args)           -> шаг с вызовом тула
      final_answer(text | fn(messages))  -> финальный текст; функция получает
                                            историю и собирает ответ из
                                            реальных observations
      fn(messages) как шаг сценария      -> условный шаг: вернул dict - это
                                            вызов тула, строку - финальный
                                            ответ (в demo поиск вызывается
                                            только после успешного линтера)
    """

    def __init__(self, name: str, script: list):
        self.name = f"mock:{name}"
        self._script = script
        self._step = 0

    async def stream_chat(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[dict]:
        if self._step >= len(self._script):
            raise RuntimeError(f"MockLLM '{self.name}': script exhausted")
        item = self._script[self._step]
        self._step += 1

        text = item(messages) if callable(item) else item
        if isinstance(text, dict):  # шаг tool_call
            yield {"type": "response",
                   "message": {"role": "assistant", "content": None,
                               "tool_calls": [dict(text, type="function")]},
                   "finish_reason": "tool_calls"}
            return

        # финальный ответ: стримим кусками по 4-6 слов
        words = text.split(" ")
        for i in range(0, len(words), 5):
            piece = " ".join(words[i:i + 5]) + (" " if i + 5 < len(words) else "")
            await asyncio.sleep(MOCK_CHUNK_DELAY_SEC)
            yield {"type": "content_delta", "text": piece}
        yield {"type": "response",
               "message": {"role": "assistant", "content": text},
               "finish_reason": "stop"}


def tool_call(name: str, **arguments) -> dict:
    """Шаг сценария мока: вызов тула в OpenAI-формате."""
    return {"id": f"mock_{name}", "function": {"name": name,
                                               "arguments": json.dumps(arguments, ensure_ascii=False)}}


def final_answer(text) -> dict:
    """Шаг сценария мока: финальный ответ (строка или функция от истории)."""
    return text


def make_llm(mode: str | None = None):
    """Фабрика провайдера: LLM_MODE=real|mock, по умолчанию real."""
    resolved = (mode or os.environ.get("LLM_MODE", "real")).lower()
    if resolved == "mock":
        return None  # мок создается в demo.py вместе со сценарием
    return LMStudioLLM()
