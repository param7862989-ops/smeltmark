"""Error alerts by Sentry, and what may be in them.

An alert says where the code broke, never whose data it was handling: a bill, an email address or the
address of a share link must not leave the server. So it is built from a list of what is allowed, not
from a list of what to hide. The full error is in the server's own log.
"""

import logging
import re

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

FRAME = ("filename", "module", "function", "lineno", "context_line", "pre_context", "post_context")
ALLOWED = ("event_id", "timestamp", "platform", "level", "logger", "environment", "sdk")


def clean(event, hint=None) -> dict:
    """The event with only what is allowed. An error's own words are left out: the database quotes
    the row it refused, and the mail server the address."""
    kept = {k: event[k] for k in ALLOWED if k in event}
    route = event.get("transaction") or ""  # a page or a job; sometimes the library puts SQL here
    if route and " " not in route:
        kept["transaction"] = hide_shares(route)
    if words := (event.get("logentry") or {}).get("message"):
        kept["logentry"] = {"message": words}  # before the values are filled in
    if errors := (event.get("exception") or {}).get("values"):
        kept["exception"] = {"values": [_error(e) for e in errors]}
    return kept


def _error(e) -> dict:
    frames = (e.get("stacktrace") or {}).get("frames") or []
    return {
        "type": e.get("type"),
        "module": e.get("module"),
        "stacktrace": {"frames": [{k: f[k] for k in FRAME if k in f} for f in frames]},
    }


def _nothing(item, hint):
    return None


def start(dsn: str, **more) -> None:
    """Send alerts to this Sentry address. Nothing but errors: no visits, timings or logs."""
    sentry_sdk.init(
        dsn=dsn,
        before_send=clean,
        integrations=[LoggingIntegration(event_level=logging.ERROR)],
        before_send_log=_nothing,
        before_send_metric=_nothing,
        data_collection={  # clean() drops these as well; here they aren't even gathered
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "off"}, "response": {"mode": "off"}},
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "database_query_data": False,
            "queues": False,
            "stack_frame_variables": False,
        },
        max_request_body_size="never",
        max_breadcrumbs=0,
        auto_session_tracking=False,
        trace_propagation_targets=[],  # adds nothing to our requests to Google
        **more,
    )


def hide_shares(text: str) -> str:
    return re.sub(r"/share/[^/\s]+", "/share/…", text)


class HideShares(logging.Filter):
    """Keeps the addresses of share links out of the server's log, where Django names the page that
    failed or wasn't found."""

    def filter(self, record):
        if "/share/" in (text := record.getMessage()):
            record.msg, record.args = hide_shares(text), None
        return True
