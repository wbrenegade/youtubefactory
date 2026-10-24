"""Encryption at rest for customer OAuth credentials (cryptography's Fernet: AES-128-CBC + HMAC-SHA256, authenticated).

Keys come from TOKEN_ENCRYPTION_KEY (current) and TOKEN_ENCRYPTION_KEYS_OLD (still accepted for decryption, enabling rotation).
Generate a key with:  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class CredentialCipher:
    def __init__(self, keys: list[str]):
        if not keys:
            raise ValueError("No token encryption key configured (TOKEN_ENCRYPTION_KEY).")
        self._fernets = [Fernet(k.encode() if isinstance(k, str) else k) for k in keys]
        self._multi = MultiFernet(self._fernets)

    def encrypt(self, plaintext: str) -> bytes:
        return self._multi.encrypt(plaintext.encode("utf-8"))

    def decrypt(self, token: bytes) -> str:
        try:
            return self._multi.decrypt(bytes(token)).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("Credential could not be decrypted (wrong key or tampered data).") from exc

    def rotate(self, token: bytes) -> bytes:
        """Re-encrypt with the current key (after adding a new TOKEN_ENCRYPTION_KEY and moving the old one to *_OLD)."""
        return self._multi.rotate(bytes(token))

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode()
