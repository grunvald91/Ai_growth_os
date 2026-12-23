import unittest
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "webapp" / "blog_related.py"
spec = importlib.util.spec_from_file_location("blog_related", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
related_articles = module.related_articles


def post(slug, title, lead="", primary_query=""):
    return {"slug": slug, "title": title, "lead": lead, "primary_query": primary_query}


class RelatedTest(unittest.TestCase):
    def test_related_links_are_relevant_and_independent_of_order(self):
        items = [post("calendar", "Календарь записи клиентов", "Работа с расписанием салона"),
                 post("weather", "Погодные условия Антарктиды", "Температура воздуха зимой"),
                 post("schedule", "Управление календарём записей", "Расписание салона и клиентов")]
        self.assertEqual([x["slug"] for x in related_articles(items[0], items)], ["schedule"])
        self.assertEqual(related_articles(items[0], items), related_articles(items[0], items[::-1]))
        self.assertEqual(related_articles(items[1], items), [])

    def test_catalog_has_incoming_links_with_three_card_limit(self):
        # All articles in one cluster. Even if scores prefer newest-like titles,
        # no page with relevant candidates is left behind in this fixture.
        items = [post(str(i), "Календарь записи клиентов " + str(i),
                      "Расписание клиентов салона") for i in range(24)]
        edges = [related_articles(a, items) for a in items]
        self.assertTrue(all(0 < len(e) <= 3 for e in edges))
        self.assertTrue(all(a not in e and len(set(x["slug"] for x in e)) == len(e)
                            for a, e in zip(items, edges)))
        self.assertEqual({x["slug"] for e in edges for x in e}, {a["slug"] for a in items})

    def test_unpublished_item_disappears_immediately(self):
        a = post("a", "Календарь записи клиентов", "Календарь салона")
        b = post("b", "Календарь записи клиентов", "Календарь салона")
        self.assertEqual(related_articles(a, [a,b]), [b])
        self.assertEqual(related_articles(a, [a]), [])

    def test_old_query_does_not_override_content(self):
        a = post("a", "Управление расписанием клиентов", "Календарь салона", "Антарктида")
        b = post("b", "Расписание клиентов салона", "Управление календарём")
        c = post("c", "Антарктида", "Климат ледников")
        self.assertEqual(related_articles(a, [a,b,c]), [b])

    def test_changed_text_rebuilds_graph(self):
        a = post("a", "Управление расписанием клиентов", "Календарь салона")
        b = post("b", "Расписание клиентов салона", "Управление календарём")
        self.assertEqual(related_articles(a, [a,b]), [b])
        b = post("b", "Теория квантовых полей", "Элементарные частицы")
        self.assertEqual(related_articles(a, [a,b]), [])
