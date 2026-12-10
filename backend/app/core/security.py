"""Secret encryption and masking for hybrid integration configuration.

Fernet keys come from ``VERIFIX_ENCRYPTION_KEY``. In local development an
ephemeral key is generated at startup when the setting is empty, with a warning
that encrypted values will not survive a restart.
"""

from __future__ import annotations

import logging
import threading

from cryptography.fernet import Fernet, InvalidToken

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

MASK_CHAR = "•"
MASK_WIDTH = 8

_lock = threading.Lock()
_fernet: Fernet | None = None


class SecurityError(RuntimeError):
    """Base class for secret security failures."""


class InvalidEncryptionKeyError(SecurityError):
    """Raised when VERIFIX_ENCRYPTION_KEY is not a valid Fernet key."""


class SecretDecryptionError(SecurityError):
    """Raised when an encrypted secret cannot be decrypted."""


def configure_encryption(settings: Settings) -> None:
    """Configure the process-wide Fernet instance from settings.

    An empty key is allowed only for local development; a new ephemeral key is
    generated and logged. Set ``VERIFIX_ENCRYPTION_KEY`` to keep encrypted
    integration credentials readable across restarts.
    """
    key = settings.verifix_encryption_key.strip()
    if not key:
        key = Fernet.generate_key().decode("ascii")
        logger.warning(
            "VERIFIX_ENCRYPTION_KEY is empty; generated an ephemeral Fernet key. "
            "Encrypted integration secrets will not survive a restart. "
            "Set VERIFIX_ENCRYPTION_KEY to a stable 32-byte base64 key."
        )
    try:
        fernet = Fernet(key.encode("ascii"))
    except (TypeError, ValueError) as exc:
        raise InvalidEncryptionKeyError(
            "VERIFIX_ENCRYPTION_KEY must be a valid Fernet 32-byte base64 key"
        ) from exc

    global _fernet
    with _lock:
        _fernet = fernet


def _get_fernet() -> Fernet:
    if _fernet is None:
        configure_encryption(get_settings())
    with _lock:
        if _fernet is None:  # pragma: no cover - configure always sets it
            raise InvalidEncryptionKeyError("Encryption is not configured")
        return _fernet


def encrypt_secret(raw: str) -> str:
    """Encrypt a plaintext secret. Empty input stays empty."""
    if not raw:
        return ""
    return _get_fernet().encrypt(raw.encode("utf-8")).decode("ascii")


def decrypt_secret(encrypted: str) -> str:
    """Decrypt a Fernet token. Empty input stays empty."""
    if not encrypted:
        return ""
    try:
        return _get_fernet().decrypt(encrypted.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise SecretDecryptionError(
            "Encrypted secret could not be decrypted; verify VERIFIX_ENCRYPTION_KEY"
        ) from exc


def is_masked(value: str | None) -> bool:
    """Return True when a value is already a UI mask rather than a raw secret."""
    if not value:
        return False
    return MASK_CHAR in value


def is_masked_or_empty(value: str | None) -> bool:
    """Return True when an update must retain the existing ciphertext."""
    return not value or is_masked(value)


def make_secret_hint(raw: str | None) -> str:
    """Create a compact recognition hint without exposing the whole secret."""
    if not raw:
        return ""
    if is_masked(raw):
        return raw
    if len(raw) <= 8:
        return MASK_CHAR * 4
    return f"{raw[:4]}{MASK_CHAR * 4}{raw[-4:]}"


def mask_secret(raw: str | None) -> str:
    """Mask a secret while keeping a short prefix and suffix for recognition."""
    if not raw:
        return ""
    if is_masked(raw):
        return raw
    if len(raw) <= MASK_WIDTH:
        return MASK_CHAR * MASK_WIDTH
    return f"{raw[:4]}{MASK_CHAR * MASK_WIDTH}{raw[-4:]}"
