"""Central registry of fields designated for PSP encryption.

Field identifiers are permanent database identifiers,
not customizable business-facing labels.

Registry membership describes encryption policy.
It does not prove that an existing database value is
encrypted or authorize a caller to decrypt that value.
"""


class ClientFieldRegistryError(ValueError):
    """Invalid or unsupported client field identifier."""


_PROTECTED_FIELDS = frozenset({
    "client_health_profile.allergies",
    "client_health_profile.medications",
})


def get_protected_client_fields():
    """Return an immutable collection of designated fields."""
    return _PROTECTED_FIELDS


def is_protected_client_field(field_id):
    """Return whether an exact permanent identifier is registered."""

    if not isinstance(field_id, str):
        return False

    return field_id in _PROTECTED_FIELDS


def require_protected_client_field(field_id):
    """Reject fields not designated for encryption."""

    if not is_protected_client_field(field_id):
        raise ClientFieldRegistryError(
            "Client field is not registered for encryption."
        )

    return field_id
