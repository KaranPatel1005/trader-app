import datetime as dt
import json

import jwt
import pytest

from backend.auth import tokens
from backend.auth.tokens import Claims, InvalidToken, TokenVerifier
from tests.backend.conftest import KID, SUPABASE_URL, FetchCounter, b64url, public_jwk


def test_valid_token(verifier, make_token):
    c = verifier.verify(make_token("11111111-1111-1111-1111-111111111111"))
    assert c.sub == "11111111-1111-1111-1111-111111111111"
    assert c.email == "learner@example.com"
    assert isinstance(c, Claims) and c.exp.tzinfo is not None and c.exp > dt.datetime.now(dt.UTC)
    with pytest.raises(AttributeError):
        c.sub = "other"


def test_email_optional(verifier, make_token):
    assert verifier.verify(make_token("u", email=None)).email is None


@pytest.mark.parametrize("bad", [
    {"exp": -60}, {"aud": "anon"}, {"iss": "https://evil/auth/v1"}, {"role": "anon"}, {"sub": None},
    {"aud": None}, {"iss": None}, {"exp": None}, {"role": None}, {"sub": 123},
])
def test_rejected_claims(verifier, make_token, bad):
    with pytest.raises(InvalidToken):
        verifier.verify(make_token("u", **bad))


def test_hs256_and_none_refused(verifier, good_claims, unsigned_token):
    hs_key = "secret-" * 6  # long enough that PyJWT does not warn about key length
    toks = (
        jwt.encode(good_claims, hs_key, algorithm="HS256"),
        jwt.encode(good_claims, hs_key, algorithm="HS256", headers={"kid": KID}),
        unsigned_token(good_claims),
    )
    for tok in toks:
        with pytest.raises(InvalidToken):
            verifier.verify(tok)


def test_rs256_header_with_ec_key_is_invalid_not_crash(verifier, forged_header_token):
    with pytest.raises(InvalidToken):
        verifier.verify(forged_header_token("RS256"))


def test_tampered_signature_refused(verifier, make_token):
    head, body, sig = make_token("u").split(".")
    flipped = ("A" if sig[0] != "A" else "B") + sig[1:]
    with pytest.raises(InvalidToken):
        verifier.verify(f"{head}.{body}.{flipped}")


def test_token_signed_by_another_key_refused(verifier, good_claims):
    from cryptography.hazmat.primitives.asymmetric import ec

    other = ec.generate_private_key(ec.SECP256R1())
    tok = jwt.encode(good_claims, other, algorithm="ES256", headers={"kid": KID})
    with pytest.raises(InvalidToken):
        verifier.verify(tok)


def test_unknown_kid_refetches_at_most_once_a_minute(verifier, fetch_counter, token_with_kid):
    for _ in range(20):
        with pytest.raises(InvalidToken):
            verifier.verify(token_with_kid("unknown"))
    assert fetch_counter.calls == 1   # the initial load; the refetch waits 60 s


def test_rotated_key_picked_up_after_a_minute(monkeypatch, ec_key, good_claims):
    now = [1000.0]
    monkeypatch.setattr(tokens, "_now", lambda: now[0])
    counter = FetchCounter({"keys": [public_jwk(ec_key, KID)]})
    v = TokenVerifier(SUPABASE_URL, fetch_jwks=counter)
    new_tok = jwt.encode(good_claims, ec_key, algorithm="ES256", headers={"kid": "rotated"})
    with pytest.raises(InvalidToken):
        v.verify(new_tok)
    counter.jwks = {"keys": [public_jwk(ec_key, KID), public_jwk(ec_key, "rotated")]}
    now[0] += 30
    with pytest.raises(InvalidToken):
        v.verify(new_tok)          # still inside the 60 s refetch window
    assert counter.calls == 1
    now[0] += 31
    assert v.verify(new_tok).sub == good_claims["sub"]
    assert counter.calls == 2


def test_key_set_cached_for_five_minutes(monkeypatch, verifier, fetch_counter, make_token):
    now = [1000.0]
    monkeypatch.setattr(tokens, "_now", lambda: now[0])
    for _ in range(5):
        verifier.verify(make_token("u"))
    assert fetch_counter.calls == 1
    now[0] += 299
    verifier.verify(make_token("u"))
    assert fetch_counter.calls == 1
    now[0] += 2
    verifier.verify(make_token("u"))
    assert fetch_counter.calls == 2


def test_fetch_failure_is_invalid_token(good_claims, ec_key):
    def broken() -> dict:
        raise OSError("network down")

    tok = jwt.encode(good_claims, ec_key, algorithm="ES256", headers={"kid": KID})
    with pytest.raises(InvalidToken):
        TokenVerifier(SUPABASE_URL, fetch_jwks=broken).verify(tok)


@pytest.mark.parametrize("kid", [None, "", 7])
def test_missing_kid_never_fetches(verifier, fetch_counter, ec_key, good_claims, kid):
    _, body, sig = jwt.encode(good_claims, ec_key, algorithm="ES256").split(".")
    header = {"alg": "ES256", "typ": "JWT"} | ({} if kid is None else {"kid": kid})
    tok = f"{b64url(json.dumps(header).encode())}.{body}.{sig}"
    with pytest.raises(InvalidToken):
        verifier.verify(tok)
    assert fetch_counter.calls == 0


def test_anonymous_user_refused(verifier, make_token):
    with pytest.raises(InvalidToken):
        verifier.verify(make_token("u", is_anonymous=True))


@pytest.mark.parametrize("tok", ["x.y.z-secret", "", "not-a-jwt", None])
def test_token_not_in_error(verifier, tok):
    e = pytest.raises(InvalidToken, verifier.verify, tok).value
    if tok:
        assert tok not in str(e)


def test_valid_token_not_in_error_when_rejected(verifier, make_token):
    tok = make_token("u", role="anon")
    e = pytest.raises(InvalidToken, verifier.verify, tok).value
    assert tok not in str(e) and tok.split(".")[2] not in str(e)


def test_default_fetch_uses_supabase_jwks_url(monkeypatch):
    seen = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"keys": []}

    def fake_get(url, timeout):
        seen.update(url=url, timeout=timeout)
        return Resp()

    monkeypatch.setattr(tokens.httpx2, "get", fake_get)
    TokenVerifier(SUPABASE_URL)._fetch_jwks()
    assert seen == {"url": f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json", "timeout": 5.0}


class FlakyFetch(FetchCounter):
    """A FetchCounter that raises OSError while `down` is set (the call is still counted)."""

    def __init__(self, jwks: dict, down: bool = False):
        super().__init__(jwks)
        self.down = down

    def __call__(self) -> dict:
        self.calls += 1
        if self.down:
            raise OSError("network down")
        return self.jwks


def test_failed_refresh_keeps_last_good_keys(monkeypatch, ec_key, make_token):
    now = [1000.0]
    monkeypatch.setattr(tokens, "_now", lambda: now[0])
    fetch = FlakyFetch({"keys": [public_jwk(ec_key, KID)]})
    v = TokenVerifier(SUPABASE_URL, fetch_jwks=fetch)
    assert v.verify(make_token("u")).sub == "u"
    fetch.down = True
    now[0] += 301                              # the set is due for a refresh, which fails
    assert v.verify(make_token("u")).sub == "u"
    assert fetch.calls == 2
    now[0] += 30
    assert v.verify(make_token("u")).sub == "u"
    assert fetch.calls == 2                    # with keys loaded, retries wait 60 s
    now[0] += 31
    assert v.verify(make_token("u")).sub == "u"
    assert fetch.calls == 3


def test_keys_dropped_after_six_hours_without_a_refresh(monkeypatch, ec_key, make_token):
    now = [1000.0]
    monkeypatch.setattr(tokens, "_now", lambda: now[0])
    fetch = FlakyFetch({"keys": [public_jwk(ec_key, KID)]})
    v = TokenVerifier(SUPABASE_URL, fetch_jwks=fetch)
    v.verify(make_token("u"))
    fetch.down = True
    now[0] += 6 * 3600 - 1
    assert v.verify(make_token("u")).sub == "u"
    now[0] += 1
    with pytest.raises(InvalidToken):
        v.verify(make_token("u"))


def test_first_fetch_failure_retried_after_ten_seconds(monkeypatch, ec_key, make_token):
    now = [1000.0]
    monkeypatch.setattr(tokens, "_now", lambda: now[0])
    fetch = FlakyFetch({"keys": [public_jwk(ec_key, KID)]}, down=True)
    v = TokenVerifier(SUPABASE_URL, fetch_jwks=fetch)
    with pytest.raises(InvalidToken):
        v.verify(make_token("u"))
    fetch.down = False
    now[0] += 9
    with pytest.raises(InvalidToken):
        v.verify(make_token("u"))
    assert fetch.calls == 1
    now[0] += 1
    assert v.verify(make_token("u")).sub == "u"
    assert fetch.calls == 2


def test_small_clock_skew_tolerated(verifier, make_token):
    future_iat = int(dt.datetime.now(dt.UTC).timestamp()) + 5
    assert verifier.verify(make_token("u", iat=future_iat)).sub == "u"
    with pytest.raises(InvalidToken):
        verifier.verify(make_token("u", exp=-30))  # 10 s of leeway, no more
