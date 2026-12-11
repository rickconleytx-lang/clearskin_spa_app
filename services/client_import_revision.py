"""Canonical Client Import browser revision tokens.

These tokens bind optimistic concurrency submissions to their
authorized business, workspace and Import Run context.

They are not authentication credentials or authorization tokens.
Database revision verification remains mandatory under the
exclusive parent-record lock.
"""

_MAX_BIGINT = 9223372036854775807


def _positive_integer(value):

    if type(value) is int:

        return value if 0 < value <= _MAX_BIGINT else None

    if (
        type(value) is not str
        or not value
        or len(value) > 19
        or not value.isascii()
        or not value.isdigit()
        or value.startswith("0")
    ):

        return None

    number = int(value)

    return number if 0 < number <= _MAX_BIGINT else None


def format_client_import_revision_token(
    *,
    spa_id,
    business_unit_id,
    import_run_id,
    revision,
):

    scope = tuple(
        _positive_integer(value)
        for value in (
            spa_id,
            business_unit_id,
            import_run_id,
        )
    )

    if (
        any(value is None for value in scope)
        or type(revision) is not int
        or _positive_integer(revision) is None
    ):

        return None

    return (
        "v1:"
        + ":".join(
            str(value)
            for value in (*scope, revision)
        )
    )


def parse_client_import_revision_token(
    values,
    *,
    spa_id,
    business_unit_id,
    import_run_id,
):

    if (
        type(values) not in (list, tuple)
        or len(values) != 1
        or type(values[0]) is not str
        or not values[0].isascii()
        or len(values[0]) > 82
    ):

        return None

    parts = values[0].split(":")

    if len(parts) != 5 or parts[0] != "v1":

        return None

    revision = _positive_integer(parts[4])

    if revision is None:

        return None

    canonical = format_client_import_revision_token(
        spa_id=spa_id,
        business_unit_id=business_unit_id,
        import_run_id=import_run_id,
        revision=revision,
    )

    if canonical is None or canonical != values[0]:

        return None

    return revision
