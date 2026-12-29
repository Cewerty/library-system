from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import BooleanField, CheckConstraint, Q, UniqueConstraint
from django.db.models.expressions import RawSQL


class Author(models.Model):
    name = models.CharField(max_length=255)
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            CheckConstraint(
                condition=RawSQL(
                    'btrim("name") <> \'\' AND "name" = btrim("name")',
                    [],
                    output_field=BooleanField(),
                ),
                name="catalog_author_name_trim_chk",
            )
        ]

    def clean(self) -> None:
        super().clean()
        self.name = (self.name or "").strip()
        if not self.name:
            raise ValidationError({"name": "Имя автора не может быть пустым."})

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.name = (self.name or "").strip()
        super().save(*args, **kwargs)


class Category(models.Model):
    name = models.CharField(max_length=255)
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            CheckConstraint(
                condition=RawSQL(
                    'btrim("name") <> \'\' AND "name" = btrim("name")',
                    [],
                    output_field=BooleanField(),
                ),
                name="catalog_category_name_trim_chk",
            )
        ]

    def clean(self) -> None:
        super().clean()
        self.name = (self.name or "").strip()
        if not self.name:
            raise ValidationError({"name": "Название категории не может быть пустым."})

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.name = (self.name or "").strip()
        super().save(*args, **kwargs)


class Book(models.Model):
    title = models.CharField(max_length=500)
    category_id: int
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="books")
    isbn = models.CharField(max_length=32, blank=True, default="")
    authors = models.ManyToManyField(Author, blank=True, related_name="books")
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            CheckConstraint(
                condition=RawSQL(
                    'btrim("title") <> \'\' AND "title" = btrim("title")',
                    [],
                    output_field=BooleanField(),
                ),
                name="catalog_book_title_trim_chk",
            )
        ]

    def clean(self) -> None:
        super().clean()
        self.title = (self.title or "").strip()
        errors: dict[str, list[str]] = {}
        if not self.title:
            errors.setdefault("title", []).append("Название книги не может быть пустым.")
        if not self.category_id:
            errors.setdefault("category", []).append("Категория обязательна.")
        if errors:
            raise ValidationError(errors)

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.title = (self.title or "").strip()
        self.isbn = (self.isbn or "").strip()
        super().save(*args, **kwargs)


class BookCopy(models.Model):
    class Status(models.TextChoices):
        OK = "OK", "Исправен"
        DAMAGED = "DAMAGED", "Повреждён"
        LOST = "LOST", "Утерян"
        WRITTEN_OFF = "WRITTEN_OFF", "Списан"

    book_id: int
    book = models.ForeignKey(Book, on_delete=models.PROTECT, related_name="copies")
    inventory_number = models.CharField(max_length=100)
    status = models.CharField(max_length=16, choices=Status.choices)
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            CheckConstraint(
                condition=RawSQL(
                    "btrim(\"inventory_number\") <> '' "
                    'AND "inventory_number" = btrim("inventory_number")',
                    [],
                    output_field=BooleanField(),
                ),
                name="catalog_bookcopy_inventory_trim_chk",
            ),
            CheckConstraint(
                condition=Q(status__in=["OK", "DAMAGED", "LOST", "WRITTEN_OFF"]),
                name="catalog_bookcopy_status_valid",
            ),
            UniqueConstraint(
                fields=["inventory_number"],
                name="catalog_bookcopy_inventory_number_uniq",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        self.inventory_number = (self.inventory_number or "").strip()
        errors: dict[str, list[str]] = {}
        if not self.inventory_number:
            errors.setdefault("inventory_number", []).append(
                "Инвентарный номер не может быть пустым."
            )
        if not self.book_id:
            errors.setdefault("book", []).append("Книга обязательна.")
        if errors:
            raise ValidationError(errors)

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.inventory_number = (self.inventory_number or "").strip()
        super().save(*args, **kwargs)
