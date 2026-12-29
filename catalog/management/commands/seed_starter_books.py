from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction

from catalog.models import Author, Book, BookCopy, Category


@dataclass(frozen=True, slots=True)
class StarterBookSpec:
    title: str
    category: str
    authors: tuple[str, ...]
    isbn: str
    inventory_prefix: str
    copies: int


STARTER_BOOKS: tuple[StarterBookSpec, ...] = (
    StarterBookSpec(
        title="Грокаем алгоритмы",
        category="Программирование и алгоритмы",
        authors=("Бхаргава Адитья",),
        isbn="978-5-4461-0923-4",
        inventory_prefix="SRD-PRG-001",
        copies=3,
    ),
    StarterBookSpec(
        title="Чистая архитектура. Искусство разработки программного обеспечения",
        category="Программирование и алгоритмы",
        authors=("Мартин Роберт",),
        isbn="978-5-4461-0772-8",
        inventory_prefix="SRD-PRG-002",
        copies=2,
    ),
    StarterBookSpec(
        title="Алгоритмы: построение и анализ",
        category="Программирование и алгоритмы",
        authors=("Кормен Томас", "Лейзерсон Чарльз", "Ривест Рональд", "Штайн Клиффорд"),
        isbn="978-5-8459-2016-4",
        inventory_prefix="SRD-PRG-003",
        copies=2,
    ),
    StarterBookSpec(
        title="Высоконагруженные приложения. Программирование, масштабирование, поддержка",
        category="Программирование и алгоритмы",
        authors=("Клеппман Мартин",),
        isbn="978-5-4461-0491-8",
        inventory_prefix="SRD-PRG-004",
        copies=2,
    ),
    StarterBookSpec(
        title="Изучаем Python",
        category="Программирование и алгоритмы",
        authors=("Лутц Марк",),
        isbn="978-5-907144-52-1",
        inventory_prefix="SRD-PRG-005",
        copies=3,
    ),
    StarterBookSpec(
        title="Дискретная математика для программистов",
        category="Математика и анализ",
        authors=("Новиков Фёдор",),
        isbn="978-5-91180-759-7",
        inventory_prefix="SRD-MTH-001",
        copies=2,
    ),
    StarterBookSpec(
        title="Введение в теорию вероятностей и математическую статистику",
        category="Математика и анализ",
        authors=("Гмурман Владимир",),
        isbn="978-5-534-00211-9",
        inventory_prefix="SRD-MTH-002",
        copies=3,
    ),
    StarterBookSpec(
        title="Линейная алгебра и аналитическая геометрия",
        category="Математика и анализ",
        authors=("Ильин Владимир", "Позняк Эдуард"),
        isbn="978-5-9221-0481-4",
        inventory_prefix="SRD-MTH-003",
        copies=2,
    ),
    StarterBookSpec(
        title="Основы экономической теории",
        category="Экономика и управление",
        authors=("Липсиц Игорь",),
        isbn="978-5-406-07124-3",
        inventory_prefix="SRD-ECN-001",
        copies=2,
    ),
    StarterBookSpec(
        title="Менеджмент: теория и практика управления проектами",
        category="Экономика и управление",
        authors=("Виханский Олег", "Наумов Александр"),
        isbn="978-5-9776-0321-8",
        inventory_prefix="SRD-ECN-002",
        copies=2,
    ),
    StarterBookSpec(
        title="Правовое обеспечение профессиональной деятельности",
        category="Право и гуманитарные науки",
        authors=("Румынина Виктория",),
        isbn="978-5-4468-8912-3",
        inventory_prefix="SRD-LAW-001",
        copies=2,
    ),
    StarterBookSpec(
        title="Пиши, сокращай. Как создавать сильный текст",
        category="Право и гуманитарные науки",
        authors=("Ильяхов Максим", "Сарычева Людмила"),
        isbn="978-5-9614-5967-8",
        inventory_prefix="SRD-LAW-002",
        copies=3,
    ),
)


class Command(BaseCommand):
    help = "Idempotently seed starter catalog books, authors, categories and copies."

    def handle(self, *args: Any, **options: Any) -> None:
        del args, options
        created_categories = 0
        created_authors = 0
        created_books = 0
        created_copies = 0

        with transaction.atomic():
            for spec in STARTER_BOOKS:
                category, cat_created = Category.objects.get_or_create(name=spec.category)
                if cat_created:
                    created_categories += 1

                author_objs: list[Author] = []
                for author_name in spec.authors:
                    author, auth_created = Author.objects.get_or_create(name=author_name)
                    if auth_created:
                        created_authors += 1
                    author_objs.append(author)

                book, book_created = Book.objects.get_or_create(
                    title=spec.title,
                    defaults={"category": category, "isbn": spec.isbn},
                )
                if book_created:
                    created_books += 1
                book.authors.add(*author_objs)

                for idx in range(1, spec.copies + 1):
                    inv = f"{spec.inventory_prefix}-{idx:02d}"
                    _, copy_created = BookCopy.objects.get_or_create(
                        inventory_number=inv,
                        defaults={"book": book, "status": BookCopy.Status.OK},
                    )
                    if copy_created:
                        created_copies += 1

        payload = {
            "event": "seed_starter_books",
            "status": "ok",
            "created_categories": created_categories,
            "created_authors": created_authors,
            "created_books": created_books,
            "created_copies": created_copies,
            "total_books": Book.objects.count(),
            "total_copies": BookCopy.objects.count(),
        }
        self.stdout.write(json.dumps(payload, ensure_ascii=False))
