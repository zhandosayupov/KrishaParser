"""Проверки сборщика на поддельном сайте: когда объявления можно помечать снятыми.

Запуск:  python -m unittest discover tests
"""
import unittest
from unittest import mock

from krisha import collector, db

CFG = {"search_url": "https://krisha.kz/prodazha/kvartiry/almaty/", "filters": {},
       "collector": {"pause_min_sec": 0, "pause_max_sec": 0, "max_pages": 100, "timeout_sec": 1}}
NOTHING_FOUND = '<script id="jsdata">window.data = {"search": {"nbTotal": "0"}};</script>'


def page(*ids, total=3):
    """Страница списка с объявлениями ids; total — сколько всего обещает сайт."""
    cards = "".join(f'<div class="a-card" data-id="{i}"><div class="a-card__title">2-комнатная · 50 м²</div>'
                    f'<div class="a-card__price">30 000 000</div></div>' for i in ids)
    return cards + f'<script id="jsdata">window.data = {{"search": {{"nbTotal": "{total}"}}}};</script>'


class FakeSession:
    """Вместо сайта отдаёт заготовленные страницы по очереди, после них — пустые."""

    def __init__(self, pages):
        self.pages, self.headers = list(pages), {}

    def get(self, url, timeout):
        html = self.pages.pop(0) if self.pages else page()
        return mock.Mock(text=html, status_code=200)


class MarkingGone(unittest.TestCase):
    def setUp(self):
        self.con = db.connect(":memory:")
        self.addCleanup(self.con.close)
        # Объявление из прошлого прохода.
        db.upsert_listing(self.con, {"id": 99, "price": 1}, "2020-01-01T00:00:00")

    def collect(self, *pages, **settings):
        cfg = {**CFG, "collector": {**CFG["collector"], **settings}}
        with mock.patch.object(collector.requests, "Session", lambda: FakeSession(pages)):
            return collector.collect(cfg, self.con, log=lambda *a: None)

    def old_is_active(self):
        return self.con.execute("SELECT active FROM listings WHERE id = 99").fetchone()[0] == 1

    def test_full_pass_marks_missing_as_gone(self):
        stats = self.collect(page(1, 2), page(3))
        self.assertEqual((stats["status"], stats["found"], stats["gone"]), ("ok", 3, 1))
        self.assertFalse(self.old_is_active())

    def test_pass_cut_by_max_pages_keeps_old_listings(self):
        stats = self.collect(page(1), page(2), page(3), max_pages=2)
        self.assertEqual((stats["status"], stats["found"]), ("partial", 2))
        self.assertTrue(self.old_is_active())

    def test_unreadable_page_keeps_old_listings(self):
        # Сайт обещает объявления, а разобрать не удалось ни одного: поменялась вёрстка.
        stats = self.collect(page(total=528))
        self.assertEqual((stats["status"], stats["found"]), ("error", 0))
        self.assertTrue(self.old_is_active())

    def test_page_without_counter_keeps_old_listings(self):
        stats = self.collect("<html>что-то совсем другое</html>")
        self.assertEqual(stats["status"], "error")
        self.assertTrue(self.old_is_active())

    def test_search_with_no_results_is_a_full_pass(self):
        stats = self.collect(NOTHING_FOUND)
        self.assertEqual((stats["status"], stats["gone"]), ("ok", 1))


if __name__ == "__main__":
    unittest.main()
