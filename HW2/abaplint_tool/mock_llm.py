"""Мок-LLM: детерминированный имитатор модели для проверки тула.

Из Q&A лекции 6: для этого ДЗ лучше работать без реальной LLM — модель должна
увидеть интерфейс функции, получить сценарий-кейс и вернуть вызов; с моком
точно известно, какой вызов придёт. Скрипт каждой реакции описан в demo.py;
финальные ответы могут быть функциями от последнего observation.
"""


class MockLLM:
    """Разыгрывает заранее написанную последовательность ответов модели."""

    def __init__(self, name: str, script: list):
        self.name = name
        self.script = script
        self.step = 0

    def respond(self, messages: list[dict]):
        """Возвращает следующий шаг сценария: tool_call | final_answer.

        Элемент скрипта может быть функцией от истории сообщений
        (используется для финальных ответов, цитирующих observation).
        """
        if self.step >= len(self.script):
            raise RuntimeError(f"MockLLM '{self.name}': script exhausted")
        item = self.script[self.step]
        self.step += 1
        return item(messages) if callable(item) else item


def tool_call(name: str, **arguments) -> dict:
    """Ответ модели в формате вызова функции (как в protocol function calling)."""
    return {"type": "tool_call", "name": name, "arguments": arguments}


def final_answer(text_fn) -> dict:
    """Финальный ответ модели; text_fn получает список сообщений истории."""
    return {"type": "final_answer", "text_fn": text_fn}
