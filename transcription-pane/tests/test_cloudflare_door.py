"""The Cloudflare Access door's own JWT check (cloudflare_access.py), over locally signed RS256 tokens.

No network and no route: the team's certs read is injected, and server.py's wiring of the door is C5's.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import json
from pathlib import Path
import sys
import time

import pytest
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloudflare_access  # noqa: E402

TEAM = 'fixture-team.cloudflareaccess.com'
AUD = 'fixture-aud-0123456789abcdef'
EMAIL = 'dan@example.test'  # fixture only, never Dan's configuration
KEY_A = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KEY_B = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk(key, kid):
    return {**json.loads(RSAAlgorithm.to_jwk(key.public_key())), 'kid': kid, 'alg': 'RS256', 'use': 'sig'}


def token(key=KEY_A, kid='kid-1', **claims):
    now = int(time.time())
    payload = {'aud': [AUD], 'iss': 'https://' + TEAM, 'email': EMAIL, 'iat': now, 'nbf': now,
               'exp': now + 600, 'type': 'app', 'sub': 'fixture-user', **claims}
    return jwt.encode({k: v for k, v in payload.items() if v is not None}, key, algorithm='RS256',
                      headers={'kid': kid})


class Fetcher:
    """Stands in for the certs endpoint: answers its published keys, records each read, may refuse."""

    def __init__(self, keys=('kid-1',), error=None):
        self.keys = list(keys)
        self.error = error
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        if self.error is not None:
            raise self.error
        by_kid = {'kid-1': KEY_A, 'kid-2': KEY_B}
        return {'keys': [jwk(by_kid[kid], kid) for kid in self.keys]}


def verifier(fetcher):
    return cloudflare_access.AccessVerifier(TEAM, AUD, EMAIL, fetch=fetcher)


def test_a_valid_rs256_token_is_verified_from_one_read_of_the_team_keys():
    fetch = Fetcher()
    claims = verifier(fetch).verify(token())
    assert claims['email'] == EMAIL
    assert fetch.calls == ['https://' + TEAM + '/cdn-cgi/access/certs']


def test_an_unknown_key_id_reads_the_team_keys_again_and_verifies_the_rotated_key():
    fetch = Fetcher(keys=('kid-1',))
    owner = verifier(fetch)
    assert owner.verify(token(kid='kid-1'))['email'] == EMAIL
    fetch.keys = ['kid-2']  # the team rotated its signing key
    assert owner.verify(token(key=KEY_B, kid='kid-2'))['email'] == EMAIL
    assert len(fetch.calls) == 2


def test_a_failed_keys_read_refuses_by_name_and_never_uses_an_older_answer():
    fetch = Fetcher(keys=('kid-1',))
    owner = verifier(fetch)
    assert owner.verify(token())['email'] == EMAIL
    fetch.error = OSError('certs endpoint unreachable')
    with pytest.raises(cloudflare_access.AccessDenied, match='Cloudflare Access keys could not be read'):
        owner.verify(token(key=KEY_B, kid='kid-2'))
    assert len(fetch.calls) == 2


def test_a_keys_document_with_no_rsa_keys_is_a_named_refusal():
    fetch = Fetcher(keys=())
    with pytest.raises(cloudflare_access.AccessDenied, match='no RSA signing keys'):
        verifier(fetch).verify(token())


def test_warm_reads_the_keys_and_a_failure_is_access_denied():
    fetch = Fetcher()
    verifier(fetch).warm()
    assert len(fetch.calls) == 1
    fetch.error = OSError('down')
    with pytest.raises(cloudflare_access.AccessDenied, match='keys could not be read'):
        verifier(fetch).warm()


def test_the_rfc7519_sixty_second_leeway_is_kept():
    now = int(time.time())
    owner = verifier(Fetcher())
    assert owner.verify(token(exp=now - 30))['email'] == EMAIL
    with pytest.raises(cloudflare_access.AccessDenied, match='Access token refused'):
        owner.verify(token(exp=now - 120))


@pytest.mark.parametrize('claims', [{'email': 'someone.else@example.test'},
                                    {'aud': ['another-application']},
                                    {'iss': 'https://another-team.cloudflareaccess.com'}])
def test_another_identity_application_or_issuer_is_denied(claims):
    with pytest.raises(cloudflare_access.AccessDenied, match='Access token refused|another identity'):
        verifier(Fetcher()).verify(token(**claims))


def test_a_token_that_is_not_rs256_with_a_key_id_is_denied_before_any_keys_read():
    fetch = Fetcher()
    payload = {'aud': [AUD], 'iss': 'https://' + TEAM, 'email': EMAIL,
               'exp': int(time.time()) + 600, 'sub': 'fixture-user'}
    hs = jwt.encode(payload, 'fixture-secret', algorithm='HS256', headers={'kid': 'kid-1'})
    with pytest.raises(cloudflare_access.AccessDenied, match='not RS256'):
        verifier(fetch).verify(hs)
    no_kid = jwt.encode(payload, KEY_A, algorithm='RS256')
    with pytest.raises(cloudflare_access.AccessDenied, match='not RS256 with a key id'):
        verifier(fetch).verify(no_kid)
    assert fetch.calls == []


@pytest.mark.parametrize('value', [None, '', 'not-a-jwt', 'a' * (cloudflare_access.TOKEN_LIMIT + 1)])
def test_a_missing_oversized_or_malformed_token_is_denied(value):
    with pytest.raises(cloudflare_access.AccessDenied, match='missing or oversized|malformed'):
        verifier(Fetcher()).verify(value)


def test_the_verifier_keeps_no_fetch_timeout_no_key_age_and_no_refetch_interval():
    for name in ('FETCH_TIMEOUT_SECONDS', 'KEYS_MAX_AGE_SECONDS', 'REFETCH_GAP_SECONDS'):
        assert not hasattr(cloudflare_access, name)
    assert cloudflare_access.LEEWAY_SECONDS == 60
