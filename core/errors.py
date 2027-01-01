class UserMessageError(ValueError):
    """An error whose text is written for the user, so it is safe to show.

    The MCP tools pass this text on to Claude and hide every other exception.
    Never put a provider's response or another exception's text in it: those
    may contain account details.
    """
