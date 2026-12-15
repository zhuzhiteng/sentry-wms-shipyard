"""B32: fork version policy and response security headers.

Two independent concerns share this file because both are "engineering
hygiene" checks that must not silently regress:

1. C-03 -- the fork's version string follows ``<upstream>-shipyard.N``.
   ``api/Dockerfile`` bakes ``__version__`` into ``BUILD_VERSION`` and
   ``test_build_version_check.py`` compares the two, so the format is
   not cosmetic: a wrong shape would either break that startup check or
   make the base/change distinction unreadable to operators.

2. V-050 / V-051 -- CSP is set on every response and HSTS is emitted
   only when the request was HTTPS-terminated (warehouse LANs run plain
   HTTP, where HSTS would lock browsers out of the host).
"""

import re

import pytest

import version


FORK_VERSION_RE = re.compile(r"^(?P<base>\d+\.\d+\.\d+)-shipyard\.(?P<seq>[1-9]\d*)$")

# The base this fork tracks (docs/shipyard/baseline.md, upstream v1.37.0).
EXPECTED_UPSTREAM_BASE = "1.37.0"


def test_version_follows_fork_policy():
    match = FORK_VERSION_RE.match(version.__version__)
    assert match is not None, (
        f"__version__={version.__version__!r} must match "
        "<upstream>-shipyard.<N>, e.g. 1.37.0-shipyard.1"
    )
    assert match.group("base") == EXPECTED_UPSTREAM_BASE
    assert int(match.group("seq")) >= 1


def test_version_has_no_whitespace_or_extra_suffix():
    raw = version.__version__
    assert raw == raw.strip()
    # The Dockerfile regex stops at the closing quote, so an embedded
    # quote or newline would silently truncate BUILD_VERSION.
    assert '"' not in raw and "\n" not in raw
    # A second suffix (e.g. -shipyard.1.2) would break the regex above
    # without failing the Dockerfile grep, so pin the shape here.
    assert raw.count("-") == 1


@pytest.fixture(scope="module")
def health_response(client):
    return client.get("/api/health")


def test_health_endpoint_ok(health_response):
    assert health_response.status_code == 200
    assert health_response.get_json()["status"] == "ok"


def test_health_headers_include_nosniff_and_csp(health_response):
    assert health_response.headers.get("X-Content-Type-Options") == "nosniff"
    csp = health_response.headers.get("Content-Security-Policy", "")
    assert csp, "/api/health must carry a Content-Security-Policy header"
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp


def test_csp_forbids_inline_script_and_objects(health_response):
    csp = health_response.headers.get("Content-Security-Policy", "")
    directives = {}
    for part in csp.split(";"):
        tokens = part.strip().split()
        if tokens:
            directives[tokens[0]] = tokens[1:]
    assert directives.get("script-src") == ["'self'"]
    assert directives.get("object-src") == ["'none'"]
    assert directives.get("base-uri") == ["'self'"]


def test_hsts_absent_on_plain_http(client):
    # Warehouse LANs run HTTP; HSTS here would force HTTPS-only forever.
    resp = client.get("/api/health", environ_overrides={"wsgi.url_scheme": "http"})
    assert "Strict-Transport-Security" not in resp.headers


def test_hsts_present_when_request_scheme_is_https(client):
    resp = client.get(
        "/api/health", environ_overrides={"wsgi.url_scheme": "https"}
    )
    assert resp.headers.get("Strict-Transport-Security") == (
        "max-age=31536000; includeSubDomains"
    )


def test_hsts_present_behind_tls_terminating_proxy(client):
    resp = client.get("/api/health", headers={"X-Forwarded-Proto": "https"})
    assert resp.headers.get("Strict-Transport-Security") == (
        "max-age=31536000; includeSubDomains"
    )
