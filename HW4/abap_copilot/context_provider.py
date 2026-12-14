"""Контекст-провайдер: гибридный поиск по своду стандартов (ДЗ урока 11).

Источник данных не изменился - файл context/standards.json (личный свод
стандартов ABAP, переформулированный из публичных Clean ABAP / SAP Secure
Programming). Изменился механизм: keyword-поиск ДЗ3 заменен гибридом
(векторный поиск по эмбеддингам + обход связей графа знаний
«правило - область - пример»). Механика поиска - в graph_store.py (Neo4j
или встроенный JSON-стор за одним интерфейсом), эмбеддинги - в embeddings.py.

Контракт тула search_standards (query, category, top_k) не изменился -
как и обещано в ДЗ3, цикл агента и меню тулов не затронуты. Выдача
обогатилась полями related (связи, по которым найдены правила, с
обоснованием why), examples (пары good/bad сниппетов) и sources
(provenance каждого правила: vector|graph) - это надмножество старой
выдачи, guardrail «цитировать только rule_id из результата» сохранен.

Тексты правил - на русском (их видит пользователь в ответе агента);
запросы к поиску - на любом языке (эмбеддинги bge-m3 мультиязычные).
Сообщения об ошибках тула - на английском (их читает модель).
"""
import json
from pathlib import Path

from embeddings import EmbeddingError, embed_texts
from graph_store import GraphStoreError, make_store, rule_embed_text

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
    """Читает карточки правил из standards.json (кэшируется на процесс)."""
    with open(STANDARDS_PATH, encoding="utf-8") as f:
        return json.load(f)["rules"]


def search(query: str, category: str | None = None, top_k: int = 3) -> dict:
    """Гибридный поиск: эмбеддинг запроса -> векторная стадия -> обход
    RELATED_TO от топ-семян -> слияние с provenance. Возвращает словарь
    rules/related/examples; пустой rules = ничего не релевантно.
    Ошибки инфраструктуры (LM Studio, Neo4j) пробрасываются как ToolError
    классом transient_error - runtime ретраит сам, модель не виновата."""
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
    "vector similarity over rule embeddings combined with graph traversal of "
    "rule relations (rule -> area -> example, RELATED_TO links), so a query "
    "may also surface rules connected to the best semantic matches. WHEN TO "
    "USE: in REVIEW, FIX and SECURITY tasks, after the lint run, to ground "
    "your verdict in concrete rule ids; query in Russian or English, mention "
    "the topic (e.g. 'dynamic where concatenation', 'authority check before "
    "update'). WHEN NOT TO USE: do not call again with identical arguments; "
    "do not use for pure lint findings that need no rule reference. WHAT IT "
    "RETURNS: JSON with matched rules (id, category, title, text, source, "
    "score, sources), related links used by the expansion (from, to, why) "
    "and good/bad code examples; each rule carries 'sources' provenance "
    "(vector = semantic match, graph = found via a related rule). An empty "
    "rules list means nothing relevant was found. CONSTRAINTS: cite only "
    "rule ids present in the result; you may also cite rules reachable only "
    "through 'related' if they are listed in rules; if the list is empty, "
    "state that no standard was found instead of inventing one. Read-only."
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

TOOL_RESULT_EXAMPLE = {
    "status": "OK",
    "query": "нативный sql, подстановка значений",
    "category": "security",
    "backend": "neo4j",
    "returned": 2,
    "rules": [
        {"id": "S-7", "category": "security", "title": "Ограничение EXEC SQL и ADBC",
         "text": "...", "source": "...", "score": 0.71, "sources": ["vector"]},
        {"id": "S-2", "category": "security", "title": "Динамический WHERE без конкатенации строк",
         "text": "...", "source": "...", "score": 0.46, "sources": ["graph"]},
    ],
    "related": [
        {"from": "S-2", "to": "S-7", "why": "оба правила ограничивают динамический SQL"},
    ],
    "examples": [
        {"rule": "S-7", "label": "bad", "description": "ADBC: значение подставлено в строку запроса",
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
        # инфраструктура недоступна: временная ошибка, runtime ретраит с backoff
        from tools import ToolError
        raise ToolError("transient_error",
                        f"embedding provider unavailable: {exc}",
                        "transient failure: the runtime will retry the call") from exc
    except GraphStoreError as exc:
        from tools import ToolError
        raise ToolError("search_unavailable",
                        f"graph store unavailable: {exc}",
                        "start the Neo4j container or set HW4_GRAPH=json; "
                        "escalate to the operator if it persists") from exc
    result["status"] = "OK"
    result["backend"] = _get_store().BACKEND_NAME
    return result
