"""The Cloudflare Access door's identity check: one Access JWT, verified here, never trusted on sight.

Cloudflare Access forwards every request it admits with one ``Cf-Access-Jwt-Assertion`` header, an
RS256 JWT signed by the team's rotating keys at ``https://<team domain>/cdn-cgi/access/certs``. The
pane admits the request only after checking that token itself: the signature against the team's
keys, ``aud`` containing the application's AUD tag, ``iss`` the team domain, ``exp``/``nbf`` with the
RFC 7519 ``60 s`` clock-skew leeway, and ``email`` equal to the configured identity.
``Cf-Access-Authenticated-User-Email`` alone proves nothing and is never read.

The team's keys are Cloudflare's own published answer: read directly from its certs endpoint when the
verifier starts and again whenever a token names a key that the last read did not carry. There is no
fetch timeout, no key age, no refetch interval and no last-good fallback — a keys read that fails
refuses the request ``AccessDenied`` by name, because a stale key set is a guess dressed up as a
verification.
"""
from __future__ import annotations

import json
import urllib.request

LEEWAY_SECONDS = 60
TOKEN_LIMIT = 16384
CERTS_LIMIT = 1 << 20


class AccessDenied(Exception):
    """The request's token does not prove the configured Access identity."""


def fetch_certs(url):
    """The team's published certs document, read once the way Cloudflare serves it (no timeout, no fallback)."""
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "transcription-pane"})
    with urllib.request.urlopen(request) as response:
        return json.loads(response.read(CERTS_LIMIT))


# @beacon[
#   id=opc-pane@AccessVerifier,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Cloudflare Access door JWT check: RS256 against the team's published keys, read directly from its certs endpoint and re-read when a token names a key the last read did not carry (no fetch timeout, no key age, no refetch interval, no last-good fallback: a failed read refuses AccessDenied); aud/iss/exp/nbf with 60 s leeway and the configured email; any fetch or verification failure is AccessDenied.,
# ]
class AccessVerifier:
    """One Access application's token check; the team's keys are the provider's published answer."""

    def __init__(self, team_domain, aud, email, *, fetch=fetch_certs):
        import jwt  # PyJWT with cryptography's RSA support; missing either keeps the door OFF at startup
        from jwt.algorithms import RSAAlgorithm
        self._jwt, self._rsa = jwt, RSAAlgorithm
        self.issuer = "https://" + team_domain
        self.certs_url = self.issuer + "/cdn-cgi/access/certs"
        self.aud, self.email = aud, email
        self._fetch = fetch
        # The team's latest published keys. Never aged and never re-used after a failed read: the read below
        # replaces them whole, or refuses the request by name.
        self._keys = None

    def _parse(self, document):
        keys = {}
        for jwk in document.get("keys", []) if isinstance(document, dict) else []:
            if (isinstance(jwk, dict) and jwk.get("kty") == "RSA" and isinstance(jwk.get("kid"), str) and
                    jwk.get("use", "sig") == "sig"):
                try:
                    keys[jwk["kid"]] = self._rsa.from_jwk(json.dumps(jwk))
                except Exception:  # noqa: BLE001 - one malformed key never hides the others
                    continue
        if not keys:
            raise ValueError("no RSA signing keys")
        return keys

    def _read_keys(self):
        """Read the team's published keys now; any failure refuses the request AccessDenied by name."""
        try:
            keys = self._parse(self._fetch(self.certs_url))
        except Exception as error:  # noqa: BLE001 - a keys read that fails is a refusal, never a stale answer
            raise AccessDenied(
                f"Cloudflare Access keys could not be read from {self.certs_url}: {type(error).__name__}: {error}"
            ) from None
        self._keys = keys
        return keys

    def _key(self, kid):
        keys = self._keys
        if keys is None or kid not in keys:
            keys = self._read_keys()  # an unknown kid re-reads the provider's answer directly
        return keys.get(kid)

    def warm(self):
        """Read the team's keys once at startup so the first remote request does not pay for it; a failure is AccessDenied."""
        self._read_keys()

    def verify(self, token):
        """Return the verified claims, or raise AccessDenied."""
        if not isinstance(token, str) or not token or len(token) > TOKEN_LIMIT:
            raise AccessDenied("missing or oversized Access token")
        jwt = self._jwt
        try:
            header = jwt.get_unverified_header(token)
        except Exception as error:  # noqa: BLE001
            raise AccessDenied("malformed Access token") from error
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str):
            raise AccessDenied("Access token is not RS256 with a key id")
        key = self._key(kid)
        if key is None:
            raise AccessDenied("Access token signed by an unknown key")
        try:
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.aud, issuer=self.issuer,
                                leeway=LEEWAY_SECONDS, options={"require": ["exp", "iss", "aud"]})
        except Exception as error:  # noqa: BLE001 - every decode failure refuses, never a 500
            raise AccessDenied(f"Access token refused: {error}") from error
        email = claims.get("email")
        if not isinstance(email, str) or email.casefold() != self.email.casefold():
            raise AccessDenied("Access token is for another identity")
        return claims
