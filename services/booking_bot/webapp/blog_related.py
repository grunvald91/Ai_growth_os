"""Deterministic related-post graph from the published ServGo catalog.

Title and lead describe what a reader actually finds on a page. Old SEO
queries can be stale and should not drive internal links.
Character trigrams tolerate common Russian word inflections without a model
or dependency. IDF downweights terms repeated across the entire catalog.
"""
from collections import Counter, defaultdict
from functools import lru_cache
import math
import re

_WORD = re.compile(r"[a-zа-я0-9]+", re.I)
_STOP = frozenset("для как это что чтобы при или без по на из от до под про над "
                  "своей свой есть его если она они оно уже вам вас ваш мы вы "
                  "сервго servgo будет быть нужно можно надо который".split())
_MIN_SIMILARITY = 0.12
_MAX_RELATED = 3


def _features(value):
    for word in _WORD.findall(value.lower().replace("ё", "е")):
        if len(word) < 3 or word in _STOP:
            continue
        token = "^" + word + "$"
        yield from ("g:" + token[i:i+3] for i in range(len(token) - 2))
        yield "w:" + word


def _vector(title, lead):
    result = Counter()
    for text, weight in ((title[:300], 3), (lead[:600], 1)):
        for f, n in Counter(_features(text)).items():
            result[f] += weight * min(n, 3)
    return result


@lru_cache(maxsize=2)
def _graph(catalog):
    if len(catalog) < 2:
        return {}
    vectors = [_vector(title, lead) for _, title, lead in catalog]
    frequency = Counter(f for v in vectors for f in v)
    inverted = defaultdict(list)
    normalized = []
    for i, vector in enumerate(vectors):
        weighted = {f: n * (math.log((1 + len(vectors)) / (1 + frequency[f])) + 1)
                    for f, n in vector.items()}
        norm = math.sqrt(sum(w*w for w in weighted.values()))
        unit = {term: weight/norm for term, weight in weighted.items()} if norm else {}
        normalized.append(unit)
        for term, weight in unit.items():
            inverted[term].append((i, weight))
    # Sparse similarities for pages sharing terms, instead of a dense matrix.
    rankings = []
    for i, vector in enumerate(normalized):
        scores = defaultdict(float)
        for f, source in vector.items():
            for j, weight in inverted[f]:
                if i != j:
                    scores[j] += source*weight
        candidates = sorted((j for j, score in scores.items() if score >= _MIN_SIMILARITY),
                            key=lambda j: (-scores[j], catalog[j][0]))
        rankings.append(candidates)

    # Start with the two strongest matches, then add a third relevant link
    # to pages without incoming links. Never fabricate unrelated links.
    outgoing = [candidates[:2] for candidates in rankings]
    incoming = Counter(j for edges in outgoing for j in edges)
    for orphan in range(len(catalog)):
        if incoming[orphan]:
            continue
        for source in rankings[orphan]:
            if orphan in outgoing[source]:
                break
            if len(outgoing[source]) < _MAX_RELATED:
                outgoing[source].append(orphan)
                incoming[orphan] += 1
                break
            # Keep at least one incoming link on an already linked page.
            replaceable = [j for j in reversed(outgoing[source]) if incoming[j] > 1]
            if replaceable:
                outgoing[source].remove(replaceable[0])
                incoming[replaceable[0]] -= 1
                outgoing[source].append(orphan)
                incoming[orphan] += 1
                break
    return {catalog[i][0]: tuple(catalog[j][0] for j in edges)
            for i, edges in enumerate(outgoing)}


def related_articles(article, everything):
    """Return only current published articles; stable across listing order."""
    by_slug = {item["slug"]: item for item in everything}
    if article["slug"] not in by_slug:
        return []
    catalog = tuple(sorted((slug, item.get("title") or "", item.get("lead") or "") for slug, item in by_slug.items()))
    return [by_slug[slug] for slug in _graph(catalog).get(article["slug"], ())]
