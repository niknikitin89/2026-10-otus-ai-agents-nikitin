"""Контекст-провайдер: гибридный поиск по своду стандартов (ДЗ урока 11).

Источник данных не изменился - файл context/standards.json (личный свод
стандартов ABAP, переформулированный из публичных Clean ABAP / SAP Secure
Programming). Изменился механизм: keyword-поиск ДЗ3 заменен гибридом
(векторный поиск по эмбеддингам + обход связей графа знаний
«правило - область - пример»). Механика поиска - в graph_store.py (Neo4j
или встроенный JSON-стор за одним интерфейсом), эмбеддинги - в embeddings.py.

Контракт тула search_standards (query, category, top_k) не изменился -
меню тулов не затронуто. Выдача обогатилась полями related (связи между
найденными правилами, с обоснованием why), examples (пары good/bad сниппетов)
и sources (provenance каждого правила: vector, graph или оба) - это
надмножество старой выдачи, guardrail «цитировать только rule_id из
результата» сохранен: в related нет правил, которых нет в rules.

Дисциплина вызовов обеспечена runtime, а не только промптом: не более
MAX_CALLS_PER_RUN поисков на запуск (третий вызов получает budget_exceeded),
повторный вызов с теми же аргументами не исполняется, а возвращает прежний
результат (replay).

Тексты правил - на русском (их видит пользователь в ответе агента);
запросы к поиску - на любом языке (эмбеддинги bge-m3 мультиязычные).
Сообщения об ошибках тула - на английском (их читает модель).
"""
import json
from pathlib import Path

from embeddings import EmbeddingError, embed_texts
from graph_store import GraphStoreError, make_store

TOOL_DIR = Path(__file__).resolve().parent
HW4_ROOT = TOOL_DIR.parent
STANDARDS_PATH = HW4_ROOT / "context" / "standards.json"

_store = None


def _get_store():
    """Ленивая инициализация backend'а: импорт пакета не требует Neo4j."""
    global _store
    if _store is None:
        _store = make_store()
    return _store


def _load_rules() -> list[dict]:
    """Читает карточки правил из standards.json."""
    with open(STANDARDS_PATH, encoding="utf-8") as f:
        return json.load(f)["rules"]


def search(query: str, category: str | None = None, top_k: int = 3) -> dict:
    """Гибридный поиск: эмбеддинг запроса -> векторная стадия -> обход
    RELATED_TO от семян -> слияние с provenance. Возвращает словарь
    rules/related/examples; пустой rules = ничего не релевантно.
    Ошибки инфраструктуры пробрасываются как ToolError: временные (LM Studio
    недоступен) - классом transient_error, runtime ретраит; остальные -
    search_unavailable, модель ретраить не должна."""
    vec = embed_texts([query])[0]
    result = _get_store().hybrid_search(vec, category=category, top_k=top_k)
    result["query"] = query
    result["category"] = category
    result["returned"] = len(result["rules"])
    return result


# --- Контракт тула search_standards (то, что видит модель) -------------------

TOOL_NAME = "search_standards"

TOOL_DESCRIPTION = (
    "Hybrid search in the ABAP standards knowledge base (personal rule book "
    "based on public Clean ABAP style guide and SAP Secure Programming): "
    "vector similarity over rule embeddings combined with a one-hop traversal "
    "of the knowledge graph (RELATED_TO links between rules; each rule also "
    "carries its area and good/bad examples), so a query may also surface "
    "rules connected to the best semantic matches. WHEN TO USE: in REVIEW, "
    "FIX and SECURITY tasks, after the lint run, to ground your verdict in "
    "concrete rule ids; query in Russian or English, mention the topic (e.g. "
    "'dynamic where concatenation', 'authority check before update'). WHEN "
    "NOT TO USE: the runtime allows at most 2 search_standards calls per run "
    "- a third one is rejected with budget_exceeded - and an identical "
    "repeated call is answered from the cache instead of searching again; do "
    "not use for pure lint findings that need no rule reference. WHAT IT "
    "RETURNS: JSON with matched rules (id, category, area, title, text, "
    "source, score, sources), related links between the returned rules (from, "
    "to, why) and good/bad code examples; each rule carries 'sources' "
    "provenance (vector = semantic match, graph = found through a link from a "
    "better match, both = found by both channels). 'related' never mentions a "
    "rule that is absent from 'rules'. An empty rules list means nothing "
    "relevant was found. CONSTRAINTS: cite only rule ids present in the "
    "result; if the list is empty, state that no standard was found instead "
    "of inventing one or switching to another topic. Read-only."
)

TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "minLength": 3,
            "description": "Search phrase, Russian or English, e.g. 'динамический where конкатенация'",
        },
        "category": {
            "type": "string",
            "enum": ["security", "style"],
            "description": "Optional filter: rule category",
        },
        "top_k": {
            "type": "integer",
            "minimum": 1,
            "maximum": 5,
            "description": "Max rules to return, default 3",
        },
    },
    "required": ["query"],
    "additionalProperties": False,
}

TOOL_POLICY = "allow"  # read-only
TOOL_MUTATING = False
TOOL_MAX_CALLS_PER_RUN = 2  # дальше - budget_exceeded (см. runtime.CallLedger)

# Пример выдачи: значения из реального прогона запроса сценария 2 демо.
TOOL_RESULT_EXAMPLE = {
    "status": "OK",
    "query": "нативный SQL EXEC SQL ADBC подстановка значений",
    "category": "security",
    "backend": "neo4j",
    "returned": 2,
    "rules": [
        {"id": "S-7", "category": "security", "area": "Динамический SQL",
         "title": "Ограничение EXEC SQL и ADBC", "text": "...", "source": "...",
         "score": 0.699, "sources": ["vector"]},
        {"id": "S-2", "category": "security", "area": "Динамический SQL",
         "title": "Динамический WHERE без конкатенации строк", "text": "...",
         "source": "...", "score": 0.42, "sources": ["graph"]},
    ],
    "related": [
        {"from": "S-2", "to": "S-7",
         "why": "оба правила ограничивают динамический SQL: параметризованный WHERE "
                 "для Open SQL и белый список для нативного EXEC SQL/ADBC"},
    ],
    "examples": [
        {"rule": "S-2", "label": "bad",
         "description": "WHERE собран конкатенацией строк с внешним вводом",
         "code": "..."},
        {"rule": "S-2", "label": "good",
         "description": "Параметризованное условие через диапазонную таблицу",
         "code": "..."},
    ],
}


def execute_search_standards(args: dict) -> dict:
    """Executor тула: аргументы уже валидированы runtime по схеме."""
    try:
        result = search(
            args["query"],
            category=args.get("category"),
            top_k=args.get("top_k", 3),
        )
    except EmbeddingError as exc:
        from tools import ToolError
        if exc.transient:
            # временный сбой: runtime ретраит с backoff, модель не виновата
            raise ToolError("transient_error",
                            f"embedding provider unavailable: {exc}",
                            "transient failure: the runtime will retry the call") from exc
        # конфигурация (модель не загружена, другая размерность): ретраи бессмысленны
        raise ToolError("search_unavailable",
                        f"embedding provider is misconfigured: {exc}",
                        "load the embedding model in LM Studio or re-run "
                        "seed_graph.py; do not retry the call yourself, "
                        "escalate to the operator") from exc
    except GraphStoreError as exc:
        from tools import ToolError
        raise ToolError("search_unavailable",
                        f"graph store unavailable: {exc}",
                        "start the Neo4j container, run seed_graph.py or set "
                        "HW4_GRAPH=json; escalate to the operator if it persists",
                        ) from exc
    result["status"] = "OK"
    result["backend"] = _get_store().BACKEND_NAME
    return result
