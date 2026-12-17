import os

# Test defaults matching compose.yml; real env vars win.
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only")
os.environ.setdefault("POSTGRES_PASSWORD", "smeltmark")

from .settings import *

GEMINI_API_KEY = ""  # tests never call Gemini, whatever is in the environment
