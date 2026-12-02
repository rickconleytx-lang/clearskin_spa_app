"""Explicit Master Admin APNs environment authorization."""

import os


def configured_apns_scope():
    """Return an authorized server-side environment pair."""

    api = os.environ.get(
        "PSP_APNS_API_ENVIRONMENT", ""
    ).strip()

    provider = os.environ.get(
        "PSP_APNS_ENVIRONMENT", ""
    ).strip()

    if (api, provider) == ("local", "development"):
        return api, provider

    if (
        (api, provider) == ("live", "production")
        and os.environ.get(
            "PSP_APNS_LIVE_ENABLED", ""
        ).strip() == "1"
    ):
        return api, provider

    return None


def notification_history_enabled():
    """Preserve existing Local history behavior."""

    if os.environ.get(
        "PSP_APNS_API_ENVIRONMENT", ""
    ).strip() == "local":
        return True

    return configured_apns_scope() == (
        "live", "production"
    )
