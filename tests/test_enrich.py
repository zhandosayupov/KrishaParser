"""Проверки расчётов: пометки в тексте, копии, корзины, цена «под ключ».

Запуск:  python -m unittest discover tests
"""
import unittest

from krisha.benefit import combine, describe
from krisha.config import load_config
from krisha.enrich import find_duplicates, text_flags
from krisha.report import price_label, year_label


class TextFlags(unittest.TestCase):
    def bargain(self, text):
        return text_flags(text)[1]

    def test_bargain(self):
        for text in ("Торг при осмотре", "продам, торг", "Готов торговаться", "торгуемся"):
            self.assertEqual(self.bargain(text), 1, text)

    def test_no_bargain(self):
        for text in ("Без торга", "торга нет", "Торг не уместен", "", None):
            self.assertEqual(self.bargain(text), 0, text)

    def test_shops_are_not_bargain(self):
        for text in ("Рядом торговый центр", "торговая площадь", "возле торгового дома", "магазин Евроторг"):
            self.assertEqual(self.bargain(text), 0, text)

    def test_shop_and_bargain_together(self):
        self.assertEqual(self.bargain("Рядом торговый центр, торг"), 1)

    def test_urgent(self):
        self.assertEqual(text_flags("Срочно продам")[0], 1)
        self.assertEqual(text_flags("Продам")[0], 0)


class Duplicates(unittest.TestCase):
    def flat(self, id_, price, **other):
        return {"id": id_, "price": price, "complex": "X", "address": None, "rooms": 2,
                "area": 50.0, "floor": 3, "floors": 9, **other}

    def test_cheapest_copy_is_primary(self):
        got = find_duplicates([self.flat(1, 105), self.flat(2, 100)])
        self.assertEqual(got, {2: (1, 1, 2), 1: (1, 0, 2)})

    def test_different_flats_are_not_glued(self):
        self.assertEqual(find_duplicates([self.flat(1, 100), self.flat(2, 120)]), {})             # цена
        self.assertEqual(find_duplicates([self.flat(1, 100), self.flat(2, 100, floor=4)]), {})    # этаж
        self.assertEqual(find_duplicates([self.flat(1, 100, floor=None),
                                          self.flat(2, 100, floor=None)]), {})                    # этаж неизвестен


class Benefit(unittest.TestCase):
    def setUp(self):
        self.b = {**load_config()["benefit"], "small_flat_max_m2": 50, "ready_from_level": 7,
                  "renovation_per_m2": {4: 60000, 8: 0}, "furniture_per_m2": {"full": 35000},
                  "furniture_class_factor": {"economy": 0.6}}

    def test_seller_words(self):
        flat = {"area": 60, "price": 30_000_000, "condition": "требует ремонта", "furniture": "полностью"}
        d = describe(flat, None, self.b)
        self.assertEqual((d["level"], d["source"], d["scenario"]), (4, "seller", "renovate"))
        self.assertEqual((d["reno"], d["equip"]), (3_600_000, 1_260_000))
        self.assertAlmostEqual(d["ready_m2"], (30_000_000 + 3_600_000 - 1_260_000) / 60)

    def test_unknown_condition_is_left_empty(self):
        self.assertIsNone(describe({"area": 60, "price": 1, "condition": None, "furniture": None}, None, self.b))

    def test_combine(self):
        self.assertEqual(combine([5, None, 2], "min"), 2)
        self.assertEqual(combine([4, None, 2], "avg"), 3)
        self.assertIsNone(combine([None], "min"))


class Labels(unittest.TestCase):
    def test_price(self):
        self.assertEqual(price_label(60_000_000, 10), "50–60 млн")
        self.assertEqual(price_label(60_000_001, 10), "60–70 млн")

    def test_year(self):
        edges = [1990, 2000, 2020, 2021]
        self.assertEqual([year_label(y, edges) for y in (None, 1980, 1995, 2020, 2025)],
                         ["год не указан", "до 1990", "1990–1999", "2020", "2021+"])


if __name__ == "__main__":
    unittest.main()
