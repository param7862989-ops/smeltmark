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


SES = {
    "EMAIL_HOST": "email-smtp.ap-south-1.amazonaws.com",
    "EMAIL_HOST_USER": "AKIAEXAMPLE",
    "EMAIL_HOST_PASSWORD": "secret",
    "PRIVACY_CONTACT_NAME": "Asha Mehta",
    "PRIVACY_CONTACT_EMAIL": "privacy@smeltmark.example",
}
CHECK = (
    "from django.core.management import call_command; "
    "call_command('check', deploy=True, fail_level='DEBUG')"
)


def test_the_deployment_check_passes_with_ses():
    answer = django(SERVER | SES, CHECK)
    assert answer.returncode == 0 and "no issues" in answer.stdout, answer.stderr


def test_without_a_mail_server_the_deployment_check_fails():
    answer = django(SERVER, CHECK)
    found = {line.split(")")[0] for line in answer.stderr.splitlines() if line.startswith("?: (")}
    assert answer.returncode == 1 and found == {"?: (mail.E001", "?: (core.E001"}


def test_ses_is_reached_over_tls_with_a_time_limit():
    shown = django(
        SERVER | SES,
        "from django.core.mail import mailers; m = mailers.default; "
        "print(type(m).__module__, m.host, m.port, m.username, m.use_tls, m.use_ssl, m.timeout)",
    )
    assert shown.stdout.split() == [
        "django.core.mail.backends.smtp",
        "email-smtp.ap-south-1.amazonaws.com",
        "587",
        "AKIAEXAMPLE",
        "True",
        "False",
        "10",
    ], shown.stderr


def test_port_465_is_encrypted_from_the_start():
    shown = django(
        SERVER | SES | {"EMAIL_PORT": "465"},
        "from django.core.mail import mailers; m = mailers.default; "
        "print(m.port, m.use_tls, m.use_ssl)",
    )
    assert shown.stdout.split() == ["465", "False", "True"], shown.stderr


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


def test_a_bucket_name_moves_files_to_s3_in_mumbai():
    assert value(SERVER, "STORAGES['default']['BACKEND']") == (
        "django.core.files.storage.FileSystemStorage"
    )
    options = SERVER | {"AWS_STORAGE_BUCKET_NAME": "smeltmark-files"}
    assert value(options, "STORAGES['default']['BACKEND']") == "storages.backends.s3.S3Storage"
    shown = value(options, "STORAGES['default']['OPTIONS']")
    assert "'region_name': 'ap-south-1'" in shown and "'file_overwrite': False" in shown


def test_alerts_are_off_until_there_is_an_address():
    active = "import sentry_sdk; print(sentry_sdk.get_client().is_active())"
    assert django(SERVER, active).stdout.strip() == "False"
    on = django(SERVER | {"SENTRY_DSN": "https://key@sentry.example/1"}, active)
    assert on.stdout.strip() == "True", on.stderr
