"""
WSGI config for oopelearn project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.1/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

from oopelearn import keepalive

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'oopelearn.settings')

application = get_wsgi_application()
keepalive.start()
