from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class SessionDecryptionError(ValueError):
    """Raised when stored session material cannot be decrypted with the configured key."""


class SessionCipher:
    def __init__(self, key: str) -> None:
        self._fernet = Fernet(key.encode("ascii"))

    def encrypt(self, session: str) -> str:
        return self._fernet.encrypt(session.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError) as exc:
            raise SessionDecryptionError(
                "Cannot decrypt the Telegram session with SESSION_ENCRYPTION_KEY"
            ) from exc

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode("ascii")
