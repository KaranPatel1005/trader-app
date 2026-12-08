"""Auth fixtures: a local P-256 key, a counting stub JWKS fetch and token builders. No network."""
import base64
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from backend.auth.tokens import TokenVerifier

SUPABASE_URL = "https://test-project.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
KID = "test-key-1"


class FetchCounter:
    """Stands in for the JWKS GET: returns the key set and counts calls."""

    def __init__(self, jwks: dict):
        self.jwks = jwks
        self.calls = 0

    def __call__(self) -> dict:
        self.calls += 1
        return self.jwks


def public_jwk(key: ec.EllipticCurvePrivateKey, kid: str) -> dict:
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    return {**jwk, "kid": kid, "alg": "ES256", "use": "sig"}


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@pytest.fixture(scope="session")
def ec_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture
def fetch_counter(ec_key) -> FetchCounter:
    return FetchCounter({"keys": [public_jwk(ec_key, KID)]})


@pytest.fixture
def verifier(fetch_counter) -> TokenVerifier:
    return TokenVerifier(SUPABASE_URL, fetch_jwks=fetch_counter)


@pytest.fixture
def good_claims() -> dict:
    now = int(time.time())
    return {
        "sub": "11111111-1111-1111-1111-111111111111",
        "aud": "authenticated",
        "iss": ISSUER,
        "iat": now,
        "exp": now + 3600,
        "role": "authenticated",
        "email": "learner@example.com",
        "is_anonymous": False,
    }


@pytest.fixture
def make_token(ec_key, good_claims):
    """make_token(sub, **claims): an ES256 token signed by ec_key.

    `exp` is given in seconds from now (exp=-60 expired a minute ago); a claim set to None is dropped,
    so make_token("u", **{"sub": None}) builds a token with no sub.
    """

    def _make(sub, /, **claims) -> str:
        payload = {**good_claims, "sub": sub}
        if "exp" in claims and claims["exp"] is not None:
            claims = {**claims, "exp": int(time.time()) + claims["exp"]}
        payload.update(claims)
        payload = {k: v for k, v in payload.items() if v is not None}
        return jwt.encode(payload, ec_key, algorithm="ES256", headers={"kid": KID})

    return _make


@pytest.fixture
def token_with_kid(ec_key, good_claims):
    """token_with_kid(kid): a good ES256 token whose header names `kid`."""

    def _make(kid: str) -> str:
        return jwt.encode(good_claims, ec_key, algorithm="ES256", headers={"kid": kid})

    return _make


@pytest.fixture
def unsigned_token():
    """unsigned_token(claims): an alg=none token naming the real kid, with an empty signature."""

    def _make(claims: dict) -> str:
        header = {"alg": "none", "typ": "JWT", "kid": KID}
        return f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(claims).encode())}."

    return _make


@pytest.fixture
def forged_header_token(ec_key, good_claims):
    """forged_header_token(alg): an ES256-signed token whose header is rewritten to claim `alg`."""

    def _make(alg: str) -> str:
        tok = jwt.encode(good_claims, ec_key, algorithm="ES256", headers={"kid": KID})
        _, body, sig = tok.split(".")
        header = {"alg": alg, "typ": "JWT", "kid": KID}
        return f"{b64url(json.dumps(header).encode())}.{body}.{sig}"

    return _make
