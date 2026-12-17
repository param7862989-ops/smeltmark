from django.urls import path

from . import views

urlpatterns = [
    path("", views.document_list, name="documents"),
    path("add/", views.document_add, name="document_add"),
    path("<uuid:doc_id>/", views.document_detail, name="document"),
    path("<uuid:doc_id>/replace/", views.document_replace, name="document_replace"),
    path("<uuid:doc_id>/file/", views.document_file, name="document_file"),
]
