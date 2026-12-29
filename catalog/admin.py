from __future__ import annotations

from django.contrib import admin

from catalog.admin_books import BookAdmin, BookCopyAdmin
from catalog.admin_references import AuthorAdmin, CategoryAdmin
from catalog.models import Author, Book, BookCopy, Category

admin.site.register(Author, AuthorAdmin)
admin.site.register(Category, CategoryAdmin)
admin.site.register(Book, BookAdmin)
admin.site.register(BookCopy, BookCopyAdmin)
