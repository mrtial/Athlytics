"""Messages for a failed Garmin or Tonal connection.

The connect routes redirect back to a page with one of these codes in the
URL, so reloading that page never resends the login. Only the code travels:
the text shown is always one of the messages below, never the provider's own
error, which can contain account details.
"""

CONNECT_ERRORS = {
    "garmin_login": (
        "Garmin didn't accept that login, so it wasn't saved. Check your email and password, then try again. "
        "If they're right, sign in at connect.garmin.com to check your account before trying here again."
    ),
    "garmin_code": (
        "Garmin didn't accept that code. Check it and try again. If it has expired, "
        "connect Garmin again to get a new one."
    ),
    "garmin_expired": (
        "Garmin is no longer waiting for a code. If Garmin isn't shown as connected, connect it again."
    ),
    "garmin_blocked": (
        "Garmin is refusing logins for now because there were too many attempts. Your login wasn't saved. "
        "Wait a few hours before trying again, because more attempts can make this last longer."
    ),
    "garmin_unavailable": (
        "Athlytics couldn't log in to Garmin, so your login wasn't saved. Garmin may be down, or blocking logins "
        "from this server. Wait a while before trying again, because repeated attempts can make a block last longer."
    ),
    "tonal_login": (
        "Tonal didn't accept that login, so it wasn't saved. Check your email and password, then try again. "
        "If they're right, wait a while before trying again."
    ),
    "tonal_blocked": (
        "Tonal is refusing logins for now because there were too many requests. Your login wasn't saved. "
        "Wait a while before trying again."
    ),
    "tonal_unavailable": (
        "Athlytics couldn't log in to Tonal, so your login wasn't saved. Tonal may be down. "
        "Wait a while before trying again."
    ),
}


class ConnectError(Exception):
    """A connection attempt failed. `code` is a key of CONNECT_ERRORS."""

    def __init__(self, code: str):
        super().__init__(CONNECT_ERRORS[code])
        self.code = code


def connect_error_context(code: str | None) -> dict[str, str | None]:
    """Template variables for a page shown after a failed connection.
    Unknown codes are ignored, since anyone can edit the URL."""
    if code not in CONNECT_ERRORS:
        return {"error": None, "error_source": None}
    return {"error": CONNECT_ERRORS[code], "error_source": code.split("_")[0]}
