"""Keeps a Render free web service from spinning down.

Render stops a free service after about 15 minutes without incoming requests, and the
next visitor waits for it to boot. While the app is running it therefore requests its
own public health check. Does nothing outside Render; set KEEP_ALIVE=0 to turn it off
(for example on a paid plan, which never sleeps).
"""

import logging
import os
import threading
import urllib.request

INTERVAL_SECONDS = 5 * 60  # leaves room for a failed ping before the 15 minute limit
logger = logging.getLogger(__name__)


def ping(url):
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            response.read()
        return True
    except OSError as error:
        logger.warning('keep-alive ping failed: %s', error)
        return False


def _run(url, stopped):
    while not stopped.wait(INTERVAL_SECONDS):
        ping(url)


def start():
    """Start the background pinger. Returns an Event that stops it, or None if not needed."""
    host = os.environ.get('RENDER_EXTERNAL_HOSTNAME')
    if not host or os.environ.get('KEEP_ALIVE') == '0':
        return None
    stopped = threading.Event()
    threading.Thread(
        target=_run, args=(f'https://{host}/healthz/', stopped), name='keep-alive', daemon=True,
    ).start()
    return stopped
