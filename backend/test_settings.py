"""Fast, isolated settings for the GeoConnect Django test suite."""

import os

os.environ.setdefault("SECRET_KEY", "geoconnect-test-only-secret-key")
os.environ.setdefault("DEBUG", "True")

from config.settings import *  # noqa: F403,E402

DEBUG = True
SECRET_KEY = "geoconnect-test-only-secret-key"
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels.layers.InMemoryChannelLayer",
    }
}

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
