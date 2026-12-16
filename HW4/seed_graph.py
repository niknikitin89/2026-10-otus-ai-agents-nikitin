"""Загрузка данных в графовую память: шаг 1-3 ДЗ (данные + векторизация + запись).

Что делает:
  1. читает карточки context/standards.json и графовую надстройку
     context/graph_seed.json (области, RELATED_TO, примеры good/bad);
  2. векторизует карточки (title + text) и фиксированные запросы демо через
     LM Studio bge-m3 и записывает постоянный кэш
     context/embeddings_cache.json - ровно этот набор и ничего сверх того
     (после seed мок-режим и JSON-backend работают без LM Studio, а поиск
     этот файл уже не меняет);
  3. записывает граф: MERGE-запросы идемпотентны - повторный запуск не создает
     дублей узлов и связей; векторный индекс rule_vec создается/проверяется
     по фактической размерности эмбеддингов; у правил сохраняется имя модели
     эмбеддингов (embed_model), чтобы поиск заметил смену модели.

Backend графа: по умолчанию neo4j (нужен запущенный Docker с контейнером
hw4-neo4j). Если база недоступна, кэш все равно сохраняется, но скрипт честно
сообщает [WARN] и возвращает код 1: молча «успешно» засеять граф встроенным
JSON-стором нельзя - у того нет данных, кроме кэша. Явный HW4_GRAPH=json
только записывает кэш, граф не трогает.

В stdout только ASCII-статус (консоль Windows в cp1251); детали - в README.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "abap_copilot"))

from demo import MOCK_SEARCH_QUERIES  # noqa: E402
from embeddings import EmbeddingError, embed_permanent  # noqa: E402
from graph_store import (GraphStoreError, load_rules, load_seed,  # noqa: E402
                         make_store, rule_embed_text)


def main() -> int:
    rules = load_rules()
    seed = load_seed()

    # 1. векторизация: карточки правил + фиксированные запросы демо -> постоянный кэш
    rule_ids = sorted(rules)
    texts = [rule_embed_text(rules[rid]) for rid in rule_ids] + list(MOCK_SEARCH_QUERIES)
    try:
        vectors = embed_permanent(texts)
    except (EmbeddingError, ValueError) as exc:
        kind = f" ({'transient' if exc.transient else 'configuration'})" \
            if isinstance(exc, EmbeddingError) else ""
        print(f"[FAIL] embeddings{kind}: {exc}")
        return 1
    rule_vectors = dict(zip(rule_ids, vectors[:len(rule_ids)]))
    print(f"[OK] embeddings cache: {len(rule_vectors)} rules + "
          f"{len(MOCK_SEARCH_QUERIES)} demo queries, dim={len(vectors[0])}")

    # 2. запись графа (кэш уже сохранен - мок и JSON-backend работают офлайн)
    if os.environ.get("HW4_GRAPH", "").lower() == "json":
        print("[OK] cache only (HW4_GRAPH=json): the graph store is not seeded")
        return 0
    try:
        store = make_store("neo4j", check_seed=False)
    except GraphStoreError as exc:
        print(f"[WARN] graph store unavailable: {exc}")
        print("[INFO] embeddings cache is saved; start the Neo4j container and "
              "re-run, or run the demo with HW4_GRAPH=json")
        return 1
    try:
        store.init_schema(len(vectors[0]))
        store.seed(rule_vectors)
        counts = store.counts()
        store.check_seeded()  # сверка базы с кэшем и моделью сразу после записи
    except GraphStoreError as exc:
        print(f"[FAIL] seed: {exc}")
        return 1
    finally:
        store.close()

    expected = {"rules": len(rules), "areas": len(seed["areas"]),
                "examples": len(seed["examples"]), "related": len(seed["related"])}
    ok = counts == expected
    print(f"[{'OK' if ok else 'FAIL'}] seed (neo4j): "
          f"Rule={counts.get('rules')}/{expected['rules']}, "
          f"Area={counts.get('areas')}/{expected['areas']}, "
          f"Example={counts.get('examples')}/{expected['examples']}, "
          f"RELATED_TO={counts.get('related')}/{expected['related']}")
    if not ok:
        print(f"[INFO] expected {expected}, got {counts}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
