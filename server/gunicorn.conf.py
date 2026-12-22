import logging

from config.alerts import HideShares

bind = "0.0.0.0:8000"  # inside Docker only; Caddy is the one door to the internet
workers = 2
threads = 4
timeout = 120  # seconds; a binder for a big year is put together during the request
worker_tmp_dir = "/dev/shm"


def on_starting(server):
    # Gunicorn names the page when it fails itself, and a share link's address is a secret.
    logging.getLogger("gunicorn.error").addFilter(HideShares())
