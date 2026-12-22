"""Error alerts: they arrive, and nothing about a customer or a person is in them."""

import json
import logging

import pytest
import sentry_sdk
from django.db import OperationalError
from sentry_sdk.transport import Transport
from test_settings import django

from capture import reading, tasks
from config import alerts

pytestmark = pytest.mark.django_db
# Up here, because an alert quotes the lines of code around an error.
BILL, COOKIE, TYPED, PERSON = "consumer 4711", "cookie-value", "typed", "asha@example.com"


class Caught(Transport):
    def __init__(self):
        super().__init__()
        self.sent = []

    def capture_envelope(self, envelope):
        self.sent += [i.payload.json for i in envelope.items]


@pytest.fixture
def caught():
    """Real alerts, stopped just before they would be sent."""
    transport = Caught()
    alerts.start("https://key@sentry.example/1", transport=transport)
    yield transport.sent
    sentry_sdk.init()  # off again


def test_a_broken_page_sends_an_alert_with_no_customer_data(client, caught, monkeypatch):
    def broken(email):
        raise ValueError(f"{email} {BILL}")

    monkeypatch.setattr("core.otp.issue_code", broken)
    client.raise_request_exception = False
    client.cookies["sessionid"] = COOKIE
    assert client.post(f"/login/?q={TYPED}", {"email": PERSON}).status_code == 500
    (event,) = caught
    (error,) = event["exception"]["values"]
    assert error["type"] == "ValueError"
    assert error["stacktrace"]["frames"][-1]["function"] == "broken"
    for private in (BILL, COOKIE, TYPED, PERSON):
        assert private not in json.dumps(event), private
    assert not {"request", "user", "extra", "breadcrumbs", "contexts"} & set(event)


def test_a_share_links_address_is_in_no_alert_and_no_log(client, caught, monkeypatch):
    def broken(token):
        raise RuntimeError(token)

    monkeypatch.setattr("capture.shares.ids", broken)
    client.raise_request_exception = False
    secret = "s3cret" + "token"  # in one piece it would be in an alert as this very line
    assert client.get(f"/share/{secret}/").status_code == 500
    assert caught and secret not in json.dumps(caught)

    record = logging.LogRecord("x", 40, "", 0, "Not Found: %s", ("/share/s3cret-token/a/",), None)
    assert alerts.HideShares().filter(record)
    assert record.getMessage() == "Not Found: /share/…/a/"


SERVED = """
import io, json
from django.core.handlers.wsgi import WSGIHandler
from django.test import RequestFactory
from sentry_sdk.transport import Transport
from config import alerts
class Show(Transport):
    def capture_envelope(self, envelope):
        print(json.dumps([i.payload.json for i in envelope.items]))
alerts.start("https://key@sentry.example/1", transport=Show())
environ = RequestFactory().get("/share/s3cret/", headers={"host": "localhost"}).environ
WSGIHandler()(environ, lambda status, headers: None)
"""


def test_through_the_real_server_the_alert_names_the_page_but_not_the_link():
    """As a web server calls it, with the database down."""
    env = {"DJANGO_DEBUG": "1", "DJANGO_SECRET_KEY": "x", "POSTGRES_PORT": "1"}
    answer = django(env, f"exec({SERVED!r}, {{}})")
    (line,) = answer.stdout.splitlines()
    (event,) = json.loads(line)
    assert event["exception"]["values"][-1]["type"] == "OperationalError"
    assert event["transaction"].startswith("/share/")
    assert "s3cret" not in answer.stdout


def test_a_logged_error_is_sent_without_its_values(caught):
    logging.getLogger("x").error("Couldn't send to %s", "asha@example.com")
    (event,) = caught
    assert event["logentry"] == {"message": "Couldn't send to %s"}


def test_a_queue_that_is_down_is_reported(caught, monkeypatch):
    def down(*args, **kwargs):
        raise reading.OperationalError("redis://:pass" + "word@host")

    monkeypatch.setattr(tasks.read_document, "apply_async", down)
    monkeypatch.setattr(reading, "fail", lambda *a: None)
    reading._send(type("R", (), {"organisation_id": 1, "id": 2}))
    (event,) = caught
    assert "handed to the worker" in event["logentry"]["message"]
    assert "password" not in json.dumps(event)


def test_the_uptime_page_answers_without_an_account(client):
    r = client.get("/health/")
    assert (r.status_code, r.content) == (200, b"ok") and "no-cache" in r["Cache-Control"]


def test_the_uptime_page_fails_when_the_database_is_down(client, monkeypatch):
    def down(org_id):
        raise OperationalError("no connection")

    client.raise_request_exception = False
    monkeypatch.setattr("core.tenancy.set_tenant", down)
    assert client.get("/health/").status_code == 500


def test_the_privacy_page_names_sentry_only_when_it_is_used(client, settings):
    assert "Sentry" not in client.get("/privacy/").content.decode()
    settings.SENTRY_DSN = "https://key@sentry.example/1"
    assert "Sentry" in client.get("/privacy/").content.decode()
