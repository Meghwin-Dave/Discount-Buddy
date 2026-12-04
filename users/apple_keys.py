"""
Apple Sign In public keys (JWKS), fetched with a timeout and cached.

Before this, every Apple login fetched https://appleid.apple.com/auth/keys with
no timeout, so a slow Apple response could hold a gunicorn worker indefinitely.
"""
import requests
from django.core.cache import cache

APPLE_KEYS_URL = "https://appleid.apple.com/auth/keys"
APPLE_KEYS_CACHE_KEY = "apple_auth_keys_v1"
APPLE_KEYS_CACHE_SECONDS = 24 * 60 * 60
APPLE_KEYS_TIMEOUT_SECONDS = 5
# Unknown key ids trigger at most one refetch per minute (Apple rotates keys rarely;
# this stops tokens with made-up key ids from hammering Apple).
APPLE_KEYS_REFRESH_LOCK_KEY = "apple_auth_keys_refresh_lock_v1"
APPLE_KEYS_REFRESH_LOCK_SECONDS = 60


def _fetch_apple_keys():
    response = requests.get(APPLE_KEYS_URL, timeout=APPLE_KEYS_TIMEOUT_SECONDS)
    response.raise_for_status()
    keys = response.json().get("keys") or []
    if not keys:
        raise ValueError("Apple returned no public keys")
    cache.set(APPLE_KEYS_CACHE_KEY, keys, APPLE_KEYS_CACHE_SECONDS)
    return keys


def _find_key(keys, kid):
    return next((k for k in keys if k.get("kid") == kid), None)


def get_apple_public_key(kid):
    """
    Return Apple's JWK dict for `kid`, or None if Apple has no such key.

    Raises on network/HTTP errors; the caller turns that into a 401.
    """
    keys = cache.get(APPLE_KEYS_CACHE_KEY)
    if keys is None:
        keys = _fetch_apple_keys()
        return _find_key(keys, kid)

    key = _find_key(keys, kid)
    if key is None and cache.add(APPLE_KEYS_REFRESH_LOCK_KEY, True, APPLE_KEYS_REFRESH_LOCK_SECONDS):
        key = _find_key(_fetch_apple_keys(), kid)
    return key
