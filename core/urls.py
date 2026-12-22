from django.urls import path
from django.views.i18n import set_language

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("login/", views.login_start, name="login"),
    path("login/verify/", views.login_verify, name="login_verify"),
    path("health/", views.health, name="health"),
    path("privacy/", views.privacy, name="privacy"),
    path("language/", set_language, name="set_language"),
    path("logout/", views.logout_view, name="logout"),
    path("org/<uuid:org_id>/", views.choose_org, name="choose_org"),
]
