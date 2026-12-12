"""podx - export, translate and summarise Apple Podcasts transcripts."""

__version__ = "2.0.0"

# Exit codes (see SPEC section 6)
EXIT_OK = 0
EXIT_USAGE = 1
EXIT_TIMEOUT = 2
EXIT_LLM = 3


class PodxError(Exception):
    """A user-facing error: `message` is one plain sentence, `code` is the exit code.

    `retryable` tells the retry loop whether trying again could possibly help.
    Bad credentials or a rejected request are not worth repeating; a rate limit,
    a timeout or a server-side fault are.
    """

    def __init__(self, message: str, code: int = EXIT_USAGE, retryable: bool = True):
        super().__init__(message)
        self.message = message
        self.code = code
        self.retryable = retryable
