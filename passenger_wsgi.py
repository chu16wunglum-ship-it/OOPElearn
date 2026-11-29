# Entry point for hosts that run Python apps via Passenger (cPanel/DirectAdmin "Setup Python App").
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'oopelearn.settings')

from oopelearn.wsgi import application  # noqa: E402,F401
