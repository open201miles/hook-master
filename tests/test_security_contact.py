"""Contract: no undeliverable contact addresses, working fallback while private reporting is disabled."""
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEAD = ("@ellmos.ai", "@open-bricks.org", "@lukasgeiger.com")


def test_security_contact_fallback_without_dead_mailboxes():
    for rel in ("SECURITY.md", "CODE_OF_CONDUCT.md", "CONTRIBUTING.md", "README.md", "README_de.md",
                "THIRD_PARTY_LICENSES.md", "THIRD_PARTY_LICENSES.txt", "llms.txt"):
        text = (REPO / rel).read_text(encoding="utf-8")
        for domain in DEAD:
            assert domain not in text, f"Undeliverable {domain} contact in {rel}"
    security = (REPO / "SECURITY.md").read_text(encoding="utf-8")
    conduct = (REPO / "CODE_OF_CONDUCT.md").read_text(encoding="utf-8")
    assert security.count("issues/new?title=Security%20contact%20request") == 2
    assert security.count("security/advisories/new") == 2
    assert "best-effort maintainer targets" in security
    assert "Best-Effort-Ziele" in security
    assert conduct.count("issues/new?title=Conduct%20contact%20request") == 2
    assert "security/advisories/new" not in conduct
