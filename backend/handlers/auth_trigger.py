"""Cognito Pre-Signup trigger allowing any email to sign up with OTP verification."""

from typing import Any


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Allow account creation for any email while keeping OTP verification active."""
    response = event.setdefault("response", {})
    response["autoConfirmUser"] = False
    response["autoVerifyEmail"] = False
    return event
