# The website and the worker on a server (server/compose.yml). For a laptop, see README.md.
FROM python:3.13-slim-trixie

# Pango draws the PDFs. The Noto fonts are for names the reports' own font has no letters for.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
    libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-noto-core \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 PYTHONUNBUFFERED=1 PATH=/app/.venv/bin:$PATH
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache
COPY . .

# Not root. A new volume starts with the owner of the folder it covers.
RUN useradd --uid 10001 --create-home app \
 && mkdir -p /data/media staticfiles && chown -R app /data staticfiles
USER app
CMD ["gunicorn", "--config", "server/gunicorn.conf.py", "config.wsgi"]
