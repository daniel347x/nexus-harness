"""Source-data checks for the provider hookup guide, without running a proxy."""

from pathlib import Path


GUIDE = Path(__file__).resolve().parents[1] / "docs" / "subscription-providers.md"


def test_provider_guide_names_the_current_refusal_authoring_tables():
    text = " ".join(GUIDE.read_text(encoding="utf-8").split())
    assert "`refusals.providers.<provider id>`" in text
    assert "`proxy_refusal_mode`" in text
    assert "`proxy_mode`" in text
    assert "`429_only`" in text and "`all_errors`" in text
    assert "`max_retries`" in text and "`retry_budget_s`" in text
    assert "ROUTE_429_KIND" not in text and "ROUTE_ERROR_KIND" not in text


def test_provider_guide_names_reload_and_the_declared_default_upstream():
    text = " ".join(GUIDE.read_text(encoding="utf-8").split())
    assert "`proxy/oc_payload_proxy.sh reload`" in text
    assert "`restart` is a cold systemd restart" in text
    assert "`default_upstream`" in text
    assert "source publication is not a running-generation receipt" in text
