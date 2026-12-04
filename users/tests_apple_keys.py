import json
import time
from unittest import mock

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.test import TestCase, override_settings
from jwt.algorithms import RSAAlgorithm
from rest_framework.test import APIClient

from users import apple_keys
from users.models import User

CLIENT_ID = "com.discountbuddy.iosapp"


def _make_key(kid):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return private_key, jwk


def _response(keys):
    resp = mock.Mock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"keys": keys}
    return resp


def _apple_token(private_key, kid, email="apple.user@example.com"):
    now = int(time.time())
    return jwt.encode(
        {
            "iss": "https://appleid.apple.com",
            "aud": CLIENT_ID,
            "sub": "001234.abcd",
            "email": email,
            "iat": now,
            "exp": now + 600,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": kid},
    )


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "apple-keys-tests"}},
    APPLE_OAUTH_ALLOWED_CLIENT_IDS=[CLIENT_ID],
)
class AppleKeysTests(TestCase):
    def setUp(self):
        cache.clear()
        self.private_key, self.jwk = _make_key("kid-1")

    def test_fetch_uses_timeout_and_cache(self):
        with mock.patch("users.apple_keys.requests.get", return_value=_response([self.jwk])) as get:
            self.assertEqual(apple_keys.get_apple_public_key("kid-1")["kid"], "kid-1")
            self.assertEqual(apple_keys.get_apple_public_key("kid-1")["kid"], "kid-1")
        get.assert_called_once_with(apple_keys.APPLE_KEYS_URL, timeout=apple_keys.APPLE_KEYS_TIMEOUT_SECONDS)

    def test_unknown_kid_refetches_once_per_minute(self):
        _, rotated = _make_key("kid-2")
        with mock.patch(
            "users.apple_keys.requests.get",
            side_effect=[_response([self.jwk]), _response([self.jwk, rotated]), _response([self.jwk, rotated])],
        ) as get:
            apple_keys.get_apple_public_key("kid-1")  # fills the cache
            self.assertEqual(apple_keys.get_apple_public_key("kid-2")["kid"], "kid-2")  # rotation: refetch
            self.assertIsNone(apple_keys.get_apple_public_key("kid-unknown"))  # within the minute: no refetch
        self.assertEqual(get.call_count, 2)

    def test_network_error_raises(self):
        with mock.patch("users.apple_keys.requests.get", side_effect=requests.Timeout("slow")):
            with self.assertRaises(requests.Timeout):
                apple_keys.get_apple_public_key("kid-1")

    def test_apple_login_succeeds_with_cached_keys(self):
        token = _apple_token(self.private_key, "kid-1")
        client = APIClient()
        with mock.patch("users.apple_keys.requests.get", return_value=_response([self.jwk])) as get:
            first = client.post("/user/api/users/oauth", {"provider": "apple", "token": token}, format="json")
            second = client.post("/user/api/users/oauth", {"provider": "apple", "token": token}, format="json")
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(second.status_code, 200, second.content)
        self.assertIn("access", first.json())
        self.assertEqual(get.call_count, 1)
        self.assertTrue(User.objects.filter(email="apple.user@example.com").exists())

    def test_apple_login_timeout_returns_401(self):
        token = _apple_token(self.private_key, "kid-1")
        with mock.patch("users.apple_keys.requests.get", side_effect=requests.Timeout("slow")):
            resp = APIClient().post("/user/api/users/oauth", {"provider": "apple", "token": token}, format="json")
        self.assertEqual(resp.status_code, 401)
