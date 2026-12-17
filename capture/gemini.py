"""Asking Gemini about page images. The only file that knows which AI provider is used.

https://aistudio.google.com/docs/interactions-overview"""

import base64
import json
import urllib.error
import urllib.request
from http.client import HTTPException

from django.conf import settings

URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
TIMEOUT = 90  # seconds


class Busy(Exception):
    """Too many requests, or a passing fault. Worth trying again in a while."""


class Refused(Exception):
    """Trying again won't help: a bad key, a bad request or an unusable answer."""


def ask(question: str, pictures: list[bytes], schema: dict) -> dict:
    """Gemini's answer about some WebP images, as JSON in the shape of `schema`."""
    images = [
        {"type": "image", "mime_type": "image/webp", "data": base64.b64encode(p).decode()}
        for p in pictures
    ]
    body = {
        "model": settings.GEMINI_MODEL,
        "store": False,  # otherwise Google keeps the bill for up to 55 days
        "input": [{"type": "text", "text": question}, *images],
        "response_format": {"type": "text", "mime_type": "application/json", "schema": schema},
        "generation_config": {"temperature": 0},
    }
    request = urllib.request.Request(
        URL,
        json.dumps(body).encode(),
        {
            "Content-Type": "application/json",
            "Api-Revision": "2026-05-20",
            "x-goog-api-key": settings.GEMINI_API_KEY,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            reply = json.load(response)
    except urllib.error.HTTPError as e:
        if e.code == 429 or e.code >= 500:
            raise Busy(f"HTTP {e.code}") from e
        raise Refused(f"HTTP {e.code}") from e
    except (
        OSError,
        HTTPException,
        ValueError,
    ) as e:  # no connection, timed out, or cut off half way
        raise Busy(type(e).__name__) from e
    try:
        if reply["status"] != "completed":
            raise Refused(f"status {reply['status']}")
        text = "".join(
            part["text"]
            for step in reply["steps"]
            if step["type"] == "model_output"
            for part in step["content"]
            if part["type"] == "text"
        )
        answer = json.loads(text)
        if not isinstance(answer, dict):
            raise TypeError
    except (KeyError, TypeError, ValueError) as e:
        raise Refused("unusable answer") from e
    return answer
