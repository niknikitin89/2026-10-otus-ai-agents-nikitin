"""Контекст-провайдер: простой источник контекста для агента (шаг 1-2 ДЗ).

Источник - файл context/standards.json (личный свод стандартов ABAP,
переформулированный из публичных Clean ABAP / SAP Secure Programming).
Поиск keyword-based: пересечение ключевых слов карточки с запросом плюс
подстрочные совпадения в заголовке и тексте. Контракт тула search_standards
(query, category, top_k) сознательно совпадает с сигнатурой из ДЗ1: на ДЗ
урока 11 keyword-поиск заменяется векторным (Chroma + bge-m3) без изменения
контракта и цикла агента.

Тексты правил - на русском (их видит пользователь в ответе агента);
ключевые слова двуязычные (RU+EN), чтобы поиск работал от запросов на обоих
языках. Сообщения об ошибках тула - на английском (их читает модель).
"""
import json
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
HW3_ROOT = TOOL_DIR.parent
STANDARDS_PATH = HW3_ROOT / "context" / "standards.json"

_cache: list[dict] | None = None


def _load_rules() -> list[dict]:
    """Читает карточки правил из standards.json (кэшируется на процесс)."""
    global _cache
    if _cache is None:
        with open(STANDARDS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        _cache = data["rules"]
    return _cache


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _score(rule: dict, query_norm: str) -> int:
    """Оценка релевантности карточки запросу: keyword-попадания важнее
    подстрочных совпадений в тексте."""
    score = 0
    for kw in rule.get("keywords", []):
        if _norm(kw) in query_norm:
            score += 3
    if _norm(rule["title"]) in query_norm:
        score += 2
    # каждое слово запроса длиной 4+, найденное в тексте правила
    for word in query_norm.split():
        if len(word) >= 4 and word in _norm(rule["text"]):
            score += 1
    return score


def search(query: str, category: str | None = None, top_k: int = 3) -> list[dict]:
    """Keyword-поиск по своду стандартов. Возвращает топ-k карточек
    (id, category, title, text, source); пустой список = ничего не найдено."""
    query_norm = _norm(query)
    scored = []
    for rule in _load_rules():
        if category is not None and rule["category"] != category:
            continue
        s = _score(rule, query_norm)
        if s > 0:
            scored.append((s, rule))
    scored.sort(key=lambda pair: -pair[0])
    return [
        {"id": r["id"], "category": r["category"], "title": r["title"],
         "text": r["text"], "source": r["source"]}
        for _, r in scored[:top_k]
    ]


# --- Контракт тула search_standards (то, что видит модель) -------------------

TOOL_NAME = "search_standards"

TOOL_DESCRIPTION = (
    "Searches the ABAP standards knowledge base (personal rule book based on "
    "public Clean ABAP style guide and SAP Secure Programming) and returns "
    "the most relevant rule cards. WHEN TO USE: in REVIEW, FIX and SECURITY "
    "tasks, after the lint run, to ground your verdict in concrete rule ids; "
    "query in Russian or English, mention the topic (e.g. 'dynamic where "
    "concatenation', 'authority check before update'). WHEN NOT TO USE: do "
    "not call again with identical arguments, the result is deterministic; "
    "do not use for pure lint findings that need no rule reference. WHAT IT "
    "RETURNS: JSON with matched rules (id, category, title, text, source) "
    "and returned count; an empty rules list means nothing matched. "
    "CONSTRAINTS: cite only rule ids present in the result; if the list is "
    "empty, state that no standard was found instead of inventing one. "
    "Read-only, does not modify anything."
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
    "query": "динамический where, проверка полномочий",
    "category": "security",
    "returned": 2,
    "rules": [
        {"id": "S-2", "category": "security", "title": "Динамический WHERE без конкатенации строк",
         "text": "...", "source": "..."},
        {"id": "S-5", "category": "security", "title": "AUTHORITY-CHECK перед изменением данных",
         "text": "...", "source": "..."},
    ],
}


def execute_search_standards(args: dict) -> dict:
    """Executor тула: аргументы уже валидированы runtime по схеме."""
    rules = search(
        args["query"],
        category=args.get("category"),
        top_k=args.get("top_k", 3),
    )
    return {
        "status": "OK",
        "query": args["query"],
        "category": args.get("category"),
        "returned": len(rules),
        "rules": rules,
    }
