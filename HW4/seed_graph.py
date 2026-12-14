"""Загрузка данных в графовую память: шаг 1-3 ДЗ (данные + векторизация + запись).

Что делает:
  1. читает карточки context/standards.json и графовую надстройку
     context/graph_seed.json (области, RELATED_TO, примеры good/bad);
  2. векторизует каждую карточку (title + text) через LM Studio bge-m3,
     кэш - context/embeddings_cache.json (после seed мок-режим и JSON-backend
     работают без LM Studio);
  3. записывает граф: MERGE-запросы идемпотентны - повторный запуск не создает
     дублей узлов и связей; векторный индекс rule_vec создается/проверяется
     по фактической размерности эмбеддингов.

Backend: HW4_GRAPH=neo4j (по умолчанию; нужен запущенный Docker с контейнером
hw4-neo4j). Если Neo4j недоступен, кэш векторов все равно заполняется и
печатается подсказка про HW4_GRAPH=json.

В stdout только ASCII-статус (консоль Windows в cp1251); детали - в README.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "abap_copilot"))

from embeddings import EmbeddingError, embed_texts, dim  # noqa: E402
from graph_store import (GraphStoreError, load_rules, load_seed,  # noqa: E402
                         make_store, rule_embed_text)


def main() -> int:
    rules = load_rules()
    seed = load_seed()

    # 1. векторизация карточек (заполняет и кэш)
    rule_ids = sorted(rules)
    try:
        vectors = embed_texts([rule_embed_text(rules[rid]) for rid in rule_ids])
    except EmbeddingError as exc:
        print(f"[FAIL] embeddings: {exc}")
        return 1
    rule_vectors = dict(zip(rule_ids, vectors))
    print(f"[OK] embeddings: {len(rule_vectors)} rules, dim={dim()}")

    # 2. запись графа (кэш уже сохранен - JSON-backend теперь работает офлайн)
    try:
        store = make_store()
    except GraphStoreError as exc:
        print(f"[WARN] graph store unavailable: {exc}")
        print("[INFO] embeddings cache is saved; use HW4_GRAPH=json to run "
              "without Neo4j")
        return 1
    try:
        store.init_schema(dim())
        store.seed(rule_vectors)
        counts = store.counts()
    finally:
        store.close()

    backend = store.BACKEND_NAME
    expected = {"rules": len(rules), "areas": len(seed["areas"]),
                "examples": len(seed["examples"]), "related": len(seed["related"])}
    ok = (backend == "json" or counts == expected)
    print(f"[{'OK' if ok else 'FAIL'}] seed ({backend}): "
          f"Rule={counts.get('rules')}/{expected['rules']}, "
          f"Area={counts.get('areas')}/{expected['areas']}, "
          f"Example={counts.get('examples')}/{expected['examples']}, "
          f"RELATED_TO={counts.get('related')}/{expected['related']}")
    if backend == "json":
        print("[INFO] JSON backend: counts are derived from context/graph_seed.json")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
