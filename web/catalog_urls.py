from django.urls import path

from web import catalog_views

app_name = "catalog"

urlpatterns = [
    path("", catalog_views.catalog_list_view, name="list"),
    path("<int:book_id>/", catalog_views.book_detail_view, name="detail"),
]
