import os

# Test defaults matching compose.yml; real env vars win.
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-" + "x" * 50)
os.environ.setdefault("POSTGRES_PASSWORD", "smeltmark")

from .settings import *

SECURE_SSL_REDIRECT = False  # the test client speaks plain HTTP
SENTRY_DSN = ""
GEMINI_API_KEY = ""  # tests never call Gemini, whatever is in the environment
