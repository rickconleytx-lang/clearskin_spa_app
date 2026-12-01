"""Privacy-safe Master Admin APNs notification payload.

The push notification is a generic signal that authenticated
Notification History may contain a new alert.

Never include event details, account information, business
information, database identifiers or authentication credentials.

No network requests or device registration occur here.
"""

import json


def build_apns_payload():
    """Return a fixed, UTF-8 encoded APNs notification payload.

    Deliberately accepts no alert, account or device data.

    The notification marker is a navigation hint only.
    It must never be treated as proof of authentication.

    Badge counts and alert details must come from the
    authenticated Notification History API.
    """

    payload = {
        "aps": {
            "alert": {
                "title": "Peach Suite Pro Alert",
                "body": (
                    "A new Master Admin notification is available. "
                    "Open the app to view details."
                ),
            },
            "sound": "default",
        },
        "psp_notification": "master_admin_alert",
    }

    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")

    if not 0 < len(encoded) <= 4096:
        raise ValueError(
            "Invalid APNs payload size"
        )

    return encoded
