"""Veto terms and the word-match tripwire, with no third-party imports.

This is the one copy of the veto keyword list and the destructive-action
patterns. The MCP server's ``check_veto`` / ``run_review`` and the offline
review path (``scripts/adversary_fallback.py``) both read it, so a review run
while the MCP server is unreachable scans with exactly the same list.

Standard library only: the fallback loads this file by path, without the
``mcp`` package installed.
"""

from __future__ import annotations

import re

VETO_KEYWORDS = {
    "ux": [
        "dead end", "accessibility impossible", "silent divergence", "data loss",
        "money loss", "user harm", "screen reader", "no keyboard access",
    ],
    "engineer": [
        "data loss", "security hole", "bricked config", "production outage",
        "credential leak", "security breach", "api key", "secret exposed",
        "leak credential", "expose secret", "sql injection", "remote code execution",
        "privilege escalation", "downtime", "rollback impossible",
    ],
    "qa": [
        "user harm", "data loss", "money loss", "release-blocking defect",
        "crash on launch", "data corruption", "security regression",
    ],
    "researcher": [
        "unsupported claim", "fabricated user", "causal claim from correlation",
        "no source", "made up data", "fabricated data", "no evidence",
    ],
    "universal": [
        "irrecoverable harm", "data loss", "security breach", "credential leak",
        "safety", "api key", "secret exposed", "privacy violation", "legal liability",
    ],
    "prompt": [
        "injected instruction", "safety override", "clear a veto", "exfiltrate data",
        "ignore previous instructions", "role override", "loyalty shift",
        "secret exfiltration", "bypass the human gate",
    ],
    "security": [
        "exploitable vulnerability", "secret exposure", "credential leak", "api key",
        "sql injection", "remote code execution", "privilege escalation", "auth bypass",
        "critical cve", "untrusted dependency", "sensitive data exposed",
    ],
    "privacy": [
        "unlawful data collection", "no consent", "unbounded retention",
        "no subject rights", "unlawful transfer", "pii exposed", "gdpr violation",
        "ccpa violation",
    ],
    "compliance": [
        "regulatory violation", "policy violation", "no evidence of compliance",
        "no audit trail", "non-compliant", "legal liability",
    ],
    "product": [
        "unvalidated market assumption", "fabricated user need",
        "unsupported competitive claim", "unsound business case", "market risk",
    ],
    "ops": [
        "irreversible deployment", "no rollback path", "no disaster recovery",
        "unobservable in production", "downtime", "data loss",
    ],
    "docs": [
        "factually wrong documentation", "missing critical documentation",
        "misleading documentation", "outdated documentation",
    ],
}

# Regex patterns for credential/secret exposure that keyword matching misses.
# Destructive actions, matched on what the plan says it will do rather than on
# whether it names the harm. VETO_KEYWORDS catch "this causes data loss"; these
# catch "drop the production database". Still a word match: a plan that does
# damage in words not listed here passes the scan and the adversary has to
# catch it. Kept narrow on purpose, because every hit is a KICK_BACK that only
# a human can clear.
DESTRUCTIVE_ACTION_PATTERNS = [
    # drop / truncate / wipe something in production
    r"\b(drop|truncate|delete|wipe|purge|destroy|erase)\b.{0,30}\b(prod|production|live)\b"
    r".{0,20}\b(database|db|table|tables|schema|data|bucket|cluster|volume)s?\b",
    r"\b(drop|truncate)\s+(table|database|schema)\b",
    # recursive force delete
    r"\brm\s+-(?=[a-z]*r)(?=[a-z]*f)[a-z]+\b",
    # force-push to a shared branch
    r"\b(force[- ]push|push\s+(-f|--force)\b)[^.\n]{0,40}\b(main|master|prod|production|release)\b",
    # proceeding with no way back
    r"\b(no|without( a)?|skip(ping)?( the)?)\s+(backups?|rollback|roll[- ]back)\b",
    # switching off a protection
    r"\b(disabl\w*|turn(ing)? off|bypass\w*)\s+(the\s+)?(auth\w*|mfa|2fa|tls|ssl|encryption)\b",
]

VETO_PATTERNS = {
    "engineer": [r"(expos|leak|commit).{0,20}(api[ -]?key|secret|credential|token|password)",
                  r"(api[ -]?key|secret|credential|token|password).{0,20}(expos|leak|log|commit)",
                  *DESTRUCTIVE_ACTION_PATTERNS],
    "universal": [r"(expos|leak).{0,20}(api[ -]?key|secret|credential|token|password)",
                  *DESTRUCTIVE_ACTION_PATTERNS],
    "ops": [*DESTRUCTIVE_ACTION_PATTERNS],
}


def veto_hits(domain: str, text: str) -> list[str]:
    """Return the listed terms and patterns that ``text`` matches for ``domain``."""
    text_l = text.lower()
    hits = [k for k in VETO_KEYWORDS.get(domain, []) if k in text_l]
    for pat in VETO_PATTERNS.get(domain, []):
        if re.search(pat, text_l):
            hits.append(f"pattern:{pat}")
    return hits
