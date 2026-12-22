from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("login/", views.login_start, name="login"),
    path("login/verify/", views.login_verify, name="login_verify"),
    path("health/", views.health, name="health"),
    path("privacy/", views.privacy, name="privacy"),
    path("logout/", views.logout_view, name="logout"),
    path("org/<uuid:org_id>/", views.choose_org, name="choose_org"),
]
