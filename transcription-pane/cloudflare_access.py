"""The Cloudflare Access door's identity check: one Access JWT, verified here, never trusted on sight.

Cloudflare Access forwards every request it admits with one ``Cf-Access-Jwt-Assertion`` header, an
RS256 JWT signed by the team's rotating keys at ``https://<team domain>/cdn-cgi/access/certs``. The
pane admits the request only after checking that token itself: the signature against the team's
keys, ``aud`` containing the application's AUD tag, ``iss`` the team domain, ``exp``/``nbf`` with a
small leeway, and ``email`` equal to the configured identity. ``Cf-Access-Authenticated-User-Email``
alone proves nothing and is never read.
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request

LEEWAY_SECONDS = 60
FETCH_TIMEOUT_SECONDS = 5
KEYS_MAX_AGE_SECONDS = 3600  # the team's keys are refetched at most hourly, by the next request after that
REFETCH_GAP_SECONDS = 30  # and never more often than this, whatever key id a request names
TOKEN_LIMIT = 16384
CERTS_LIMIT = 1 << 20


class AccessDenied(Exception):
    """The request's token does not prove the configured Access identity."""


def fetch_certs(url, timeout):
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "transcription-pane"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(CERTS_LIMIT))


# @beacon[
#   id=opc-pane@AccessVerifier,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Cloudflare Access door JWT check: RS256 against the team's cached keys (refetched hourly or on an unknown kid, at most every 30 s, 5 s timeout; the last good keys survive a failed fetch), aud/iss/exp/nbf with 60 s leeway and the configured email; any failure is AccessDenied.,
# ]
class AccessVerifier:
    """One Access application's token check; the team's keys are cached across requests and threads."""

    def __init__(self, team_domain, aud, email, *, fetch=fetch_certs, monotonic=time.monotonic):
        import jwt  # PyJWT with cryptography's RSA support; missing either keeps the door OFF at startup
        from jwt.algorithms import RSAAlgorithm
        self._jwt, self._rsa = jwt, RSAAlgorithm
        self.issuer = "https://" + team_domain
        self.certs_url = self.issuer + "/cdn-cgi/access/certs"
        self.aud, self.email = aud, email
        self._fetch, self._monotonic = fetch, monotonic
        self._lock = threading.Lock()
        self._keys = {}
        self._fetched = self._attempted = None
        self._failing = False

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

    def _key(self, kid):
        with self._lock:
            now = self._monotonic()
            stale = self._fetched is None or now - self._fetched >= KEYS_MAX_AGE_SECONDS
            if (stale or kid not in self._keys) and (
                    self._attempted is None or now - self._attempted >= REFETCH_GAP_SECONDS):
                self._attempted = now
                try:
                    self._keys = self._parse(self._fetch(self.certs_url, FETCH_TIMEOUT_SECONDS))
                    self._fetched, self._failing = now, False
                except Exception as error:  # noqa: BLE001 - the last good keys stay; one line per outage
                    if not self._failing:
                        print(f"pane Cloudflare Access keys unavailable: {self.certs_url}: {error}",
                              file=sys.stderr, flush=True)
                    self._failing = True
            return self._keys.get(kid)

    def warm(self):
        """Fetch the team's keys once at startup, so the first remote request does not wait for them."""
        self._key(None)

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
