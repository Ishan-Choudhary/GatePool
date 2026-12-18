"""Cognito Pre-Signup Lambda trigger enforcing institutional email domain whitelist."""

import os
from typing import Any

DEFAULT_ALLOWED_DOMAINS = (".edu.in", ".ac.in", "@nmims.edu.in", "@nmims.in", "@svkm.ac.in")


def _get_allowed_rules() -> tuple[str, ...]:
    raw = os.environ.get("ALLOWED_DOMAINS", "")
    if not raw.strip():
        return DEFAULT_ALLOWED_DOMAINS
    return tuple(part.strip().lower() for part in raw.split(",") if part.strip())


def is_allowed_institutional_email(email: str) -> bool:
    """Return True if the email belongs to an allowed institutional domain."""
    normalized = (email or "").strip().lower()
    if "@" not in normalized or normalized.count("@") != 1:
        return False

    local_part, domain = normalized.split("@", 1)
    if not local_part or not domain or "." not in domain:
        return False

    for rule in _get_allowed_rules():
        if rule.startswith("@"):
            if f"@{domain}" == rule:
                return True
        elif rule.startswith("."):
            if domain.endswith(rule) and len(domain) > len(rule):
                return True
        else:
            if domain == rule or domain.endswith(f".{rule}"):
                return True
    return False


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Validate email domain before Cognito creates the user and sends the 6-digit OTP."""
    user_attrs = event.get("request", {}).get("userAttributes", {})
    email = user_attrs.get("email", "")

    if not is_allowed_institutional_email(email):
        raise ValueError(
            "Only institutional student emails (.edu.in, .ac.in, @nmims.edu.in, @nmims.in, @svkm.ac.in) "
            "are allowed. Use the College ID Card verification tab instead."
        )

    # Keep OTP verification active; do not auto-confirm or auto-verify.
    response = event.setdefault("response", {})
    response["autoConfirmUser"] = False
    response["autoVerifyEmail"] = False
    return event
