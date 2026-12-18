from django.urls import path

from . import check_views, plant_views, record_views, supplier_views, views

urlpatterns = [
    path("documents/", views.document_list, name="documents"),
    path("documents/add/", views.document_add, name="document_add"),
    path("documents/<uuid:doc_id>/", views.document_detail, name="document"),
    path("documents/<uuid:doc_id>/replace/", views.document_replace, name="document_replace"),
    path("documents/<uuid:doc_id>/read/", views.document_read, name="document_read"),
    path("documents/<uuid:doc_id>/reading/", views.document_reading, name="document_reading"),
    path("documents/<uuid:doc_id>/file/", views.document_file, name="document_file"),
    path("documents/<uuid:doc_id>/pages/<int:number>/", views.document_page, name="document_page"),
    path("documents/<uuid:doc_id>/entries/", record_views.entry_from_document, name="entry_add"),
    path("documents/<uuid:doc_id>/figures/", supplier_views.figures_add, name="figures_add"),
    path("data/", record_views.year, name="data"),
    path("data/add/", record_views.entry_manual, name="entry_manual"),
    path("data/<int:year>/", record_views.year, name="year"),
    path("data/<int:year>/<int:month>/", record_views.month, name="month"),
    path("data/<uuid:entry_id>/", record_views.entry_edit, name="entry"),
    path("data/<uuid:entry_id>/remove/", record_views.entry_remove, name="entry_remove"),
    path("checks/", check_views.checks, name="checks"),
    path("checks/<int:year>/", check_views.checks, name="checks_year"),
    path("suppliers/", supplier_views.suppliers, name="suppliers"),
    path("suppliers/add/", supplier_views.good_add, name="good_add"),
    path("suppliers/<uuid:good_id>/", supplier_views.good_edit, name="good"),
    path("suppliers/<uuid:good_id>/remove/", supplier_views.good_remove, name="good_remove"),
    path("suppliers/figures/<uuid:figures_id>/", supplier_views.figures_edit, name="figures"),
    path(
        "suppliers/figures/<uuid:figures_id>/remove/",
        supplier_views.figures_remove,
        name="figures_remove",
    ),
    path("plant/", plant_views.plant, name="plant"),
    path("plant/edit/", plant_views.plant_edit, name="plant_edit"),
    path("plant/processes/add/", plant_views.process_add, name="process_add"),
    path("plant/processes/<uuid:process_id>/", plant_views.process_edit, name="process"),
    path(
        "plant/processes/<uuid:process_id>/remove/",
        plant_views.process_remove,
        name="process_remove",
    ),
]
