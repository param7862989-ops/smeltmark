"""The settings a server runs with. Each case starts Django afresh, with only the environment given."""

import os
import secrets
import subprocess
import sys

import pytest

STRONG = secrets.token_urlsafe(50)
SERVER = {"DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": STRONG, "POSTGRES_PASSWORD": "x"}
SHOW = "from django.conf import settings as s; print(s.{})"


def django(env, code):
    """Run `code` after loading the real settings, not the tests' own."""
    keep = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "POSTGRES_"))}
    script = f"import django; django.setup(); {code}"
    return subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        env=keep | {"DJANGO_SETTINGS_MODULE": "config.settings"} | env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def value(env, name):
    answer = django(env, SHOW.format(name))
    assert answer.returncode == 0, answer.stderr
    return answer.stdout.strip()


@pytest.mark.parametrize("key", ["change-me", "test-only", "short"])
def test_a_server_refuses_a_weak_key(key):
    answer = django(SERVER | {"DJANGO_SECRET_KEY": key}, "")
    assert answer.returncode == 1 and "DJANGO_SECRET_KEY is too weak" in answer.stderr


def test_a_laptop_may_use_any_key():
    assert value({"DJANGO_DEBUG": "1", "DJANGO_SECRET_KEY": "change-me"}, "DEBUG") == "True"


def test_the_deployment_check_finds_only_email_left():
    """Email is step 6b; until then the console backend is all Django finds."""
    answer = django(
        SERVER,
        "from django.core.management import call_command; "
        "call_command('check', deploy=True, fail_level='DEBUG')",
    )
    assert "mail.E001" in answer.stderr
    found = {line.split(")")[0] for line in answer.stderr.splitlines() if line.startswith("?: (")}
    assert found == {"?: (mail.E001"}


def test_on_a_server_everything_is_https():
    shown = django(
        SERVER,
        "from django.conf import settings as s; "
        "print(s.SECURE_SSL_REDIRECT, s.SECURE_HSTS_SECONDS, s.SESSION_COOKIE_SECURE, "
        "s.CSRF_COOKIE_SECURE, s.SECURE_PROXY_SSL_HEADER)",
    ).stdout.split()
    assert shown == ["True", "3600", "True", "True", "None"]


def test_the_proxy_header_is_trusted_only_when_asked():
    with_proxy = SERVER | {"DJANGO_BEHIND_PROXY": "1"}
    assert value(with_proxy, "SECURE_PROXY_SSL_HEADER") == "('HTTP_X_FORWARDED_PROTO', 'https')"


def test_old_keys_still_open_old_links():
    old = secrets.token_urlsafe(50)
    signed = django(
        SERVER | {"DJANGO_SECRET_KEY": old},
        "from django.core.signing import Signer; print(Signer(salt='x').sign('a'))",
    ).stdout.strip()
    rotated = SERVER | {"DJANGO_SECRET_KEY_FALLBACKS": f"{old},"}
    read = "from django.core.signing import Signer; print(Signer(salt='x').unsign('{}'))"
    assert value(rotated, "SECRET_KEY_FALLBACKS") == f"['{old}']"
    assert django(rotated, read.format(signed)).stdout.strip() == "a"
    assert "BadSignature" in django(SERVER, read.format(signed)).stderr


def test_errors_reach_the_log_when_debug_is_off():
    answer = django(SERVER, "import logging; logging.getLogger('django.request').error('boom')")
    assert "boom" in answer.stderr


def test_the_database_connection_can_require_tls():
    assert value(
        SERVER | {"POSTGRES_SSLMODE": "verify-full"}, "DATABASES['default']['OPTIONS']"
    ) == ("{'sslmode': 'verify-full'}")
