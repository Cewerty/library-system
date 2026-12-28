from __future__ import annotations

import pytest

from catalog.queries import search_book_ids
from tests.factories import make_author, make_book, make_category

pytestmark = pytest.mark.django_db


def test_russian_morphology_and_multiword_out_of_order() -> None:
    cat = make_category(name="Информатика")
    target = make_book(
        title="Основы алгоритмов и структур данных",
        category=cat,
        authors=[make_author(name="Соколова Анна")],
    )
    make_book(
        title="История античной философии",
        category=cat,
        authors=[make_author(name="Петров Иван")],
    )

    assert int(target.pk) in search_book_ids(
        q="основами алгоритмах", category_id=None, include_archived=False
    )
    assert int(target.pk) in search_book_ids(
        q="структур основы", category_id=None, include_archived=False
    )


def test_trigram_typo_tolerance_for_title_and_author() -> None:
    cat = make_category(name="Информатика")
    target = make_book(
        title="Основы алгоритмов",
        category=cat,
        authors=[make_author(name="Соколова Анна")],
    )
    unrelated = make_book(
        title="Введение в микробиологию",
        category=cat,
        authors=[make_author(name="Петров Иван")],
    )

    title_typo = search_book_ids(q="алгаритм", category_id=None, include_archived=False)
    assert int(target.pk) in title_typo
    assert int(unrelated.pk) not in title_typo

    author_typo = search_book_ids(q="сокалова", category_id=None, include_archived=False)
    assert int(target.pk) in author_typo
    assert int(unrelated.pk) not in author_typo


def test_exact_substring_punctuation_and_relevance_ranking() -> None:
    cat = make_category(name="Программирование")
    exact_book = make_book(
        title="Язык C++ для практики",
        category=cat,
        authors=[make_author(name="Иванов")],
    )
    fuzzy_book = make_book(
        title="Алгоритмизация задач",
        category=cat,
        authors=[make_author(name="Сидоров")],
    )
    exact_algo = make_book(
        title="Алгоритм и сложность",
        category=cat,
        authors=[make_author(name="Кузнецов")],
    )

    assert int(exact_book.pk) in search_book_ids(q="C++", category_id=None, include_archived=False)
    ranked = search_book_ids(q="алгоритм", category_id=None, include_archived=False)
    assert ranked.index(int(exact_algo.pk)) < ranked.index(int(fuzzy_book.pk))


def test_stopword_phrase_does_not_false_match_long_title() -> None:
    cat = make_category(name="Длинные названия")
    make_book(
        title="Книга " + "очень длинное название " * 8,
        category=cat,
        isbn="",
    )

    assert search_book_ids(q="нет такой книги", category_id=None, include_archived=False) == []
