"""Гибридная память: векторный поиск + обход связей в графе знаний (ДЗ урока 11).

Схема графа (каждый факт - единственный путь):
  (:Rule  {id, category, title, text, source, embedding, embed_model}) - карточки
  (:Area  {name})                                - область знаний
  (:Example {rule, label: 'good'|'bad', description, code}) - пары сниппетов ABAP
  (Rule)-[:IN_AREA]->(Area)
  (Rule)-[:HAS_EXAMPLE]->(Example)
  (Rule)-[:RELATED_TO {why}]->(Rule)  - связь с обоснованием, обходится в обе стороны

Два backend'а за одним интерфейсом (паттерн «реальный/мок» из llm.py):
  Neo4jStore     - Neo4j 5 в Docker: векторный индекс + Cypher-обход. В этом
                   режиме база - единственный источник данных поиска: карточки,
                   векторы, области и связи (направление и why) читаются из графа
  JsonGraphStore - встроенный стор: векторы из постоянного кэша, связи, области
                   и примеры из graph_seed.json (fallback без Docker, HW4_GRAPH=json)

Оба backend'а только снабжают данными общий конвейер (один и тот же для обоих):
  1. векторная стадия: косинус запроса с каждым правилом выбранной категории;
     ниже VECTOR_SIM_FLOOR - нерелевантно (честное «не найдено»); лучшие
     VECTOR_SEEDS попаданий идут дальше;
  2. графовая стадия: один хоп RELATED_TO от топ-EXPAND_SEEDS попаданий (семян).
     Сосед, которого вектор не нашёл, попадает в выдачу только если сам похож
     на запрос (косинус >= GRAPH_SIM_FLOOR); его score = score(семя) * GRAPH_DECAY;
  3. слияние: правило, найденное обоими каналами, получает буст GRAPH_BONUS за
     каждую связь с семенем (не более MAX_BONUS_EDGES); сортировка, top_k,
     provenance (sources: vector, graph или оба). related[] содержит только
     связи между правилами итоговой выдачи.

Обход ровно один хоп: на графе из 12 правил второй хоп от трёх семян накрывает
почти всю связную компоненту и приносит шум вместо пользы.

Паритет backend'ов - по построению: отбор, обход и слияние общие, косинус
считается одной функцией, а Neo4jStore запрашивает у индекса все правила
(их 12), поэтому фильтр категории применяется там же, где в JsonGraphStore.

Выбор backend: HW4_GRAPH=auto|neo4j|json (auto = Neo4j, при недоступности -
json с предупреждением в stderr).
"""
import json
import os
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
HW4_ROOT = TOOL_DIR.parent
STANDARDS_PATH = HW4_ROOT / "context" / "standards.json"
SEED_PATH = HW4_ROOT / "context" / "graph_seed.json"

# --- Параметры гибридного алгоритма ------------------------------------------
VECTOR_SEEDS = 6         # сколько лучших векторных попаданий участвует в слиянии
EXPAND_SEEDS = 3         # от скольких лучших попаданий обходятся связи RELATED_TO
VECTOR_SIM_FLOOR = 0.50  # косинус правила ниже порога - векторно нерелевантно
GRAPH_SIM_FLOOR = 0.40   # сосед по связи тоже должен быть похож на запрос (слабее основного порога)
GRAPH_DECAY = 0.6        # score правила, найденного только связью
GRAPH_BONUS = 0.03       # буст за каждую связь с семенем (найдено обоими каналами)
MAX_BONUS_EDGES = 2
MAX_RELATED_OUT = 4      # ограничение размера related[] в выдаче
MAX_EXAMPLES_OUT = 6     # ограничение размера examples[] в выдаче
EXAMPLES_PER_RULE = 2


class GraphStoreError(RuntimeError):
    """Графовое хранилище недоступно, не засеяно или рассинхронизировано с данными."""


# --- Общие загрузчики данных ---------------------------------------------------
def load_rules() -> dict[str, dict]:
    """Карточки свода standards.json: id -> {id, category, title, text, source}."""
    with open(STANDARDS_PATH, encoding="utf-8") as f:
        rules = json.load(f)["rules"]
    return {r["id"]: r for r in rules}


def load_seed() -> dict:
    """graph_seed.json как есть: areas (name -> [rule_id]), related, examples."""
    with open(SEED_PATH, encoding="utf-8") as f:
        data = json.load(f)
    return {
        "areas": {a["name"]: a["rules"] for a in data["areas"]},
        "related": data["related"],
        "examples": data["examples"],
    }


def rule_embed_text(rule: dict) -> str:
    """Текст, который векторизуется для карточки правила (title + text)."""
    return f"{rule['title']}. {rule['text']}"


def cosine(a: list[float], b: list[float]) -> float:
    """Одна реализация косинуса для обоих backend'ов: при одинаковых векторах
    результат совпадает бит в бит, поэтому пороги и сортировка не расходятся."""
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


# --- Общий конвейер (используют оба backend'а) ---------------------------------
def select_vector_hits(all_cos: dict[str, float]) -> list[tuple[str, float]]:
    """Векторная стадия: порог релевантности и топ-VECTOR_SEEDS по убыванию
    косинуса (тай-брейк по id - детерминированно в обоих backend'ах)."""
    hits = [(rid, s) for rid, s in all_cos.items() if s >= VECTOR_SIM_FLOOR]
    hits.sort(key=lambda pair: (-pair[1], pair[0]))
    return hits[:VECTOR_SEEDS]


def _merge(vector_hits: list[tuple[str, float]],
           related_edges: list[tuple[str, str, str]],
           rules_meta: dict[str, dict],
           all_cos: dict[str, float],
           top_k: int) -> dict:
    """Слияние векторной и графовой стадий.

    vector_hits:   [(rule_id, cosine)] - результат select_vector_hits, по убыванию;
    related_edges: (from, to, why) - связи RELATED_TO, инцидентные семенам
                   (топ-EXPAND_SEEDS попаданий), в направлении хранения;
    rules_meta:    карточки всех правил, которые могут попасть в выдачу;
    all_cos:       косинус запроса с каждым правилом выбранной категории - по нему
                   сосед проверяется на релевантность (GRAPH_SIM_FLOOR).
    Порядок обхода связей на результат не влияет: оценка правила - максимум по
    его связям с семенами, тай-брейк сортировки - по id. Поэтому Neo4j (свой
    порядок обхода) и JSON (порядок seed-файла) дают идентичную выдачу.
    """
    vector_scores = {rid: s for rid, s in vector_hits}
    seed_ids = {rid for rid, _ in vector_hits[:EXPAND_SEEDS]}
    scores = dict(vector_scores)
    sources: dict[str, set[str]] = {rid: {"vector"} for rid in vector_scores}

    # графовая стадия: для каждого конца связи смотрим, является ли другой конец
    # векторным семенем; связь двух не-семян графовым каналом не считается
    candidate: dict[str, float] = {}  # найденные только связью
    support: dict[str, int] = {}      # найденные обоими каналами: связи с семенами
    for frm, to, why in related_edges:
        for end, other in ((frm, to), (to, frm)):
            if other not in seed_ids:
                continue
            if end in vector_scores:
                support[end] = support.get(end, 0) + 1
            elif all_cos.get(end, 0.0) >= GRAPH_SIM_FLOOR:
                candidate[end] = max(candidate.get(end, 0.0),
                                     vector_scores[other] * GRAPH_DECAY)

    for rid, edges in support.items():
        scores[rid] = vector_scores[rid] + GRAPH_BONUS * min(edges, MAX_BONUS_EDGES)
        sources[rid] = {"vector", "graph"}
    for rid, cand in candidate.items():
        scores[rid] = cand
        sources[rid] = {"graph"}

    # сортировка с детерминированным тай-брейком по id (равные score - частый случай)
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    final = [rid for rid, _ in ranked[:top_k]]

    rules_out = []
    for rid in final:
        card = rules_meta[rid]
        rules_out.append({
            "id": rid,
            "category": card["category"],
            "area": card["area"],
            "title": card["title"],
            "text": card["text"],
            "source": card["source"],
            "score": round(scores[rid], 3),
            "sources": sorted(sources[rid]),
        })

    # только связи между правилами выдачи: модель не должна видеть rule_id,
    # который ей запрещено цитировать
    final_set = set(final)
    related_out = sorted(
        ({"from": frm, "to": to, "why": why}
         for frm, to, why in related_edges
         if frm in final_set and to in final_set),
        key=lambda e: (e["from"], e["to"]),
    )[:MAX_RELATED_OUT]

    return {
        "rules": rules_out,
        "related": related_out,
    }


def _attach_examples(merged: dict, examples: list[dict]) -> list[dict]:
    """examples[] для найденных правил: до EXAMPLES_PER_RULE на правило,
    суммарно не более MAX_EXAMPLES_OUT (размер observation ограничен).
    Сортировка по (rule, label) - оба backend'а дают одинаковый порядок."""
    final_ids = {r["id"] for r in merged["rules"]}
    ordered = sorted(examples, key=lambda e: (e["rule"], e["label"]))
    picked = []
    per_rule: dict[str, int] = {}
    for ex in ordered:
        if ex["rule"] not in final_ids or len(picked) >= MAX_EXAMPLES_OUT:
            continue
        if per_rule.get(ex["rule"], 0) >= EXAMPLES_PER_RULE:
            continue
        per_rule[ex["rule"]] = per_rule.get(ex["rule"], 0) + 1
        picked.append({"rule": ex["rule"], "label": ex["label"],
                       "description": ex["description"], "code": ex["code"]})
    return picked


# --- Backend 1: Neo4j -----------------------------------------------------------
class Neo4jStore:
    """Neo4j 5: векторный индекс по свойству Rule.embedding + Cypher-обход связей.

    Векторный поиск и обход графа выполняются в одной базе - как «лексический
    граф + граф знаний» из лекции 11. Всё, что нужно поиску, читается из базы;
    сверка с постоянным кэшем при подключении ловит случай «кэш перезаписали,
    граф не перезалили».
    """

    BACKEND_NAME = "neo4j"

    def __init__(self, uri: str, user: str, password: str):
        try:
            from neo4j import GraphDatabase
        except ImportError as exc:
            raise GraphStoreError(
                "package 'neo4j' is not installed (pip install -r requirements.txt)"
            ) from exc
        self._rules_meta = load_rules()   # нужен только seed()
        self._seed = load_seed()          # нужен только seed()
        self._GraphDatabase = GraphDatabase
        self._driver = GraphDatabase.driver(uri, auth=(user, password))
        self.fallback_reason = None
        self._rule_count = 0

    def _run(self, query: str, **params) -> list[dict]:
        """Выполнить Cypher и вернуть строки. Любой сбой базы или драйвера -
        GraphStoreError: иначе runtime объявит его дефектом кода executor."""
        try:
            with self._driver.session() as session:
                return session.run(query, **params).data()
        except GraphStoreError:
            raise
        except Exception as exc:
            raise GraphStoreError(
                f"Neo4j query failed ({type(exc).__name__}): {exc}") from exc

    def connect(self, check_seed: bool = True) -> None:
        """check_seed=False используют только загрузочные сценарии: база может
        быть еще пустой или засеянной старой моделью - ее сейчас перезапишут."""
        try:
            self._driver.verify_connectivity()
        except Exception as exc:
            raise GraphStoreError(
                f"Neo4j is not reachable ({exc}). Start the container "
                "(docker start hw4-neo4j) or run with HW4_GRAPH=json."
            ) from exc
        if check_seed:
            self.check_seeded()

    def check_seeded(self) -> None:
        """База должна быть засеяна seed_graph.py: правила, векторный индекс,
        та же модель эмбеддингов, те же векторы, что в постоянном кэше.
        Проверка явная, чтобы пустая база не превращалась в пустую выдачу."""
        from embeddings import EMBED_MODEL, cached_vector

        has_index = self._run(
            "SHOW INDEXES YIELD name WHERE name = 'rule_vec' RETURN name")
        rows = self._run(
            "MATCH (r:Rule) RETURN r.id AS id, r.title AS title, r.text AS text, "
            "r.embed_model AS model, r.embedding AS embedding")
        if not has_index or not rows:
            raise GraphStoreError(
                "graph is not seeded (no vector index 'rule_vec' or no Rule nodes): "
                "run 'python -X utf8 seed_graph.py' first")
        other_model = [row["id"] for row in rows if row["model"] != EMBED_MODEL]
        if other_model:
            raise GraphStoreError(
                f"graph was seeded with another embedding model (rules "
                f"{', '.join(sorted(other_model))}), the current model is "
                f"'{EMBED_MODEL}': re-run seed_graph.py")
        stale = []
        for row in rows:
            cached = cached_vector(rule_embed_text(row))
            if cached is None:
                continue  # постоянного кэша нет - граф самодостаточен
            vec = row["embedding"] or []
            if len(vec) != len(cached) or any(
                    abs(a - b) > 1e-6 for a, b in zip(vec, cached)):
                stale.append(row["id"])
        if stale:
            raise GraphStoreError(
                f"graph embeddings differ from context/embeddings_cache.json "
                f"(rules {', '.join(sorted(stale))}): the graph was not re-seeded "
                "after the cache changed - run seed_graph.py")
        self._rule_count = len(rows)

    def init_schema(self, dim: int) -> None:
        """Ограничение уникальности rule_id + векторный индекс нужной размерности."""
        # dim подставляется литералом: DDL OPTIONS не принимает параметры.
        # int() ниже исключает инъекцию - dim приходит только из len(vector).
        dim = int(dim)
        self._run(
            "CREATE CONSTRAINT rule_id IF NOT EXISTS "
            "FOR (r:Rule) REQUIRE r.id IS UNIQUE")
        self._run(
            f"CREATE VECTOR INDEX rule_vec IF NOT EXISTS "
            f"FOR (r:Rule) ON (r.embedding) "
            f"OPTIONS {{indexConfig: {{`vector.dimensions`: {dim}, "
            f"`vector.similarity_function`: 'cosine'}}}}")
        # если индекс уже существовал с другой размерностью - честная ошибка
        rec = self._run(
            "SHOW INDEXES YIELD name, options WHERE name = 'rule_vec' "
            "RETURN options")
        actual = ((rec[0] if rec else {}).get("options", {})
                  .get("indexConfig", {}).get("vector.dimensions"))
        if actual is not None and int(actual) != dim:
            raise GraphStoreError(
                f"vector index 'rule_vec' exists with dim {actual}, but embeddings "
                f"have dim {dim}. Drop the index (DROP INDEX rule_vec) and re-seed.")

    def seed(self, rule_vectors: dict[str, list[float]]) -> None:
        """Идемпотентная загрузка: MERGE не создает дублей при повторном запуске."""
        from embeddings import EMBED_MODEL

        rows = [{**card, "embedding": rule_vectors[rid]}
                for rid, card in self._rules_meta.items()]
        self._run(
            "UNWIND $rows AS row MERGE (r:Rule {id: row.id}) "
            "SET r.category = row.category, r.title = row.title, "
            "r.text = row.text, r.source = row.source, r.embedding = row.embedding, "
            "r.embed_model = $model",
            rows=rows, model=EMBED_MODEL)
        area_rows = [{"name": name, "rule": rid}
                     for name, rids in self._seed["areas"].items() for rid in rids]
        self._run(
            "UNWIND $rows AS row MERGE (a:Area {name: row.name}) "
            "WITH a, row MATCH (r:Rule {id: row.rule}) "
            "MERGE (r)-[:IN_AREA]->(a)", rows=area_rows)
        self._run(
            "UNWIND $rows AS row MATCH (a:Rule {id: row.from}), (b:Rule {id: row.to}) "
            "MERGE (a)-[rel:RELATED_TO]->(b) SET rel.why = row.why",
            rows=self._seed["related"])
        self._run(
            "UNWIND $rows AS row MERGE (e:Example {rule: row.rule, label: row.label}) "
            "SET e.description = row.description, e.code = row.code "
            "WITH e, row MATCH (r:Rule {id: row.rule}) "
            "MERGE (r)-[:HAS_EXAMPLE]->(e)", rows=self._seed["examples"])

    def hybrid_search(self, query_vec: list[float],
                      category: str | None = None, top_k: int = 3) -> dict:
        """kNN по векторному индексу (+ обход IN_AREA) -> RELATED_TO от семян ->
        общий конвейер слияния."""
        # кандидаты - все правила базы (self._rule_count): фильтр категории и порог
        # применяются уже в Python, тем же кодом, что и в JsonGraphStore
        rows = self._run(
            "CALL db.index.vector.queryNodes('rule_vec', $k, $vec) "
            "YIELD node, score WITH node, score "
            "OPTIONAL MATCH (node)-[:IN_AREA]->(a:Area) "
            "RETURN node.id AS id, node.category AS category, "
            "node.title AS title, node.text AS text, node.source AS source, "
            "node.embedding AS embedding, collect(DISTINCT a.name) AS areas",
            k=self._rule_count, vec=query_vec)
        all_cos: dict[str, float] = {}
        rules_meta: dict[str, dict] = {}
        for row in rows:
            if category is not None and row["category"] != category:
                continue
            all_cos[row["id"]] = cosine(query_vec, row["embedding"])
            rules_meta[row["id"]] = {
                "id": row["id"], "category": row["category"],
                "area": ", ".join(sorted(row["areas"])),
                "title": row["title"], "text": row["text"],
                "source": row["source"],
            }
        hits = select_vector_hits(all_cos)
        edges = self._related_edges([rid for rid, _ in hits[:EXPAND_SEEDS]])
        merged = _merge(hits, edges, rules_meta, all_cos, top_k)
        merged["examples"] = _attach_examples(
            merged, self._examples([r["id"] for r in merged["rules"]]))
        return merged

    def _related_edges(self, seed_ids: list[str]) -> list[tuple[str, str, str]]:
        """Связи RELATED_TO, инцидентные семенам: направление хранения и why -
        из базы. Обход в обе стороны; DISTINCT схлопывает связь, у которой
        оба конца - семена."""
        if not seed_ids:
            return []
        rows = self._run(
            "UNWIND $ids AS sid MATCH (s:Rule {id: sid})-[rel:RELATED_TO]-(r:Rule) "
            "RETURN DISTINCT startNode(rel).id AS from_id, endNode(rel).id AS to_id, "
            "rel.why AS why", ids=seed_ids)
        return [(row["from_id"], row["to_id"], row["why"] or "") for row in rows]

    def _examples(self, rule_ids: list[str]) -> list[dict]:
        """Примеры из базы только для правил финальной выдачи."""
        if not rule_ids:
            return []
        return self._run(
            "UNWIND $ids AS rid MATCH (r:Rule {id: rid})-[:HAS_EXAMPLE]->(e:Example) "
            "RETURN r.id AS rule, e.label AS label, "
            "e.description AS description, e.code AS code", ids=rule_ids)

    def counts(self) -> dict:
        rec = self._run(
            "MATCH (r:Rule) WITH count(r) AS rules "
            "MATCH (a:Area) WITH rules, count(a) AS areas "
            "MATCH (e:Example) WITH rules, areas, count(e) AS examples "
            "MATCH (:Rule)-[rel:RELATED_TO]->(:Rule) "
            "RETURN rules, areas, examples, count(rel) AS related")
        return dict(rec[0]) if rec else {}

    def close(self) -> None:
        self._driver.close()


# --- Backend 2: встроенный JSON-стор --------------------------------------------
class JsonGraphStore:
    """Fallback без Docker: векторы из постоянного кэша, связи, области и примеры
    из graph_seed.json.

    Тот же интерфейс и тот же конвейер, что у Neo4jStore; отличие - только
    источник данных. Векторы правил берутся из context/embeddings_cache.json
    (пишет seed_graph.py), поэтому без seed поиск не стартует - это честная
    ошибка, а не молчаливая деградация.
    """

    BACKEND_NAME = "json"

    def __init__(self):
        from embeddings import cached_vector  # lazy: избегаем цикла импортов в seed

        self._rules_meta = load_rules()
        self._seed = load_seed()
        self._area_of = {rid: name for name, rids in self._seed["areas"].items()
                         for rid in rids}
        self._cached_vector = cached_vector
        self._vectors: dict[str, list[float]] = {}
        self.fallback_reason = None

    def connect(self) -> None:
        """Загрузка векторов правил из постоянного кэша (без LM Studio)."""
        for rid, card in self._rules_meta.items():
            vec = self._cached_vector(rule_embed_text(card))
            if vec is None:
                raise GraphStoreError(
                    f"no cached embedding for rule {rid}: run 'python -X utf8 "
                    "seed_graph.py' once with LM Studio running, then the JSON "
                    "backend works offline")
            self._vectors[rid] = vec

    def init_schema(self, dim: int) -> None:
        pass  # структура фиксирована graph_seed.json

    def seed(self, rule_vectors: dict[str, list[float]]) -> None:
        pass  # постоянный кэш уже записан embeddings.embed_permanent

    def hybrid_search(self, query_vec: list[float],
                      category: str | None = None, top_k: int = 3) -> dict:
        all_cos: dict[str, float] = {}
        rules_meta: dict[str, dict] = {}
        for rid, card in self._rules_meta.items():
            if category is not None and card["category"] != category:
                continue
            all_cos[rid] = cosine(query_vec, self._vectors[rid])
            rules_meta[rid] = {**card, "area": self._area_of.get(rid, "")}
        hits = select_vector_hits(all_cos)
        seed_set = {rid for rid, _ in hits[:EXPAND_SEEDS]}
        edges = [(e["from"], e["to"], e["why"]) for e in self._seed["related"]
                 if e["from"] in seed_set or e["to"] in seed_set]
        merged = _merge(hits, edges, rules_meta, all_cos, top_k)
        merged["examples"] = _attach_examples(merged, self._seed["examples"])
        return merged

    def counts(self) -> dict:
        return {
            "rules": len(self._rules_meta),
            "areas": len(self._seed["areas"]),
            "examples": len(self._seed["examples"]),
            "related": len(self._seed["related"]),
        }

    def close(self) -> None:
        pass


# --- Фабрика backend'а -----------------------------------------------------------
def make_store(mode: str | None = None, check_seed: bool = True):
    """HW4_GRAPH=auto|neo4j|json (или явный аргумент mode).

    auto: Neo4j, при любой недоступности (не запущен, не засеян, другая модель
    эмбеддингов) - встроенный JSON-стор с предупреждением в stderr. Явный режим
    neo4j ту же ошибку пробрасывает GraphStoreError.
    check_seed=False - только для seed_graph.py (базу сейчас перезапишут).
    """
    resolved = (mode or os.environ.get("HW4_GRAPH", "auto")).lower()
    if resolved not in ("auto", "neo4j", "json"):
        raise GraphStoreError(
            f"HW4_GRAPH={resolved!r} is invalid; use auto, neo4j or json")
    fallback_reason = None
    if resolved in ("auto", "neo4j"):
        try:
            store = Neo4jStore(
                os.environ.get("HW4_NEO4J_URI", "bolt://127.0.0.1:7687"),
                os.environ.get("HW4_NEO4J_USER", "neo4j"),
                os.environ.get("HW4_NEO4J_PASS", "hw4pass2026"),
            )
            store.connect(check_seed)
            return store
        except GraphStoreError as exc:
            if resolved == "neo4j":
                raise
            fallback_reason = str(exc)
            # только ASCII: консоль Windows без -X utf8 не гарантирует UTF-8
            safe_reason = fallback_reason.encode("ascii", "replace").decode("ascii")
            print(f"[WARN] graph backend: {safe_reason} "
                  "Falling back to the built-in JSON store; set HW4_GRAPH=json "
                  "to silence this warning.", file=sys.stderr)
    store = JsonGraphStore()
    store.connect()
    store.fallback_reason = fallback_reason
    return store
