from meydan.bridge import PermanentError


class RefusedError(PermanentError):
    """The Meydan App doesn't take it. The text is for the external system's developer, and holds
    none of its data."""


class NotConnectedError(RefusedError):
    """Not an external system this Meydan App knows, or no longer."""
