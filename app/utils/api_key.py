"""Partner API key generation and hashing utilities.

Mirrors the refresh-token approach in ``app/utils/jwt.py``: a high-entropy
secret generated with :mod:`secrets`, stored only as a SHA-256 hash, and
compared in constant time. The plaintext key is shown to the caller exactly
once at creation and is never recoverable afterwards.

Key layout::

    <prefix>_<public8>_<secret>
    └─ key_prefix ──┘ └ secret ┘

- ``key_prefix`` (``<prefix>_<public8>``) is stored and displayed: it lets an
  admin recognise a key in a list without exposing the secret.
- ``key_hash`` = ``sha256(full_key)`` is the only credential persisted and is
  the indexed lookup column used at authentication time.
"""

import hashlib
import secrets


# Length (characters) of the public, non-secret discriminator embedded in the
# prefix. Random hex so two keys of the same OP stay distinguishable.
_PUBLIC_ID_LENGTH = 8

# Byte strength of the secret part (256 bits, URL-safe base64), aligned with
# ``create_refresh_token`` in app/utils/jwt.py.
_SECRET_NBYTES = 32


def hash_api_key(full_key: str) -> str:
    """Hash a full API key for storage/lookup using SHA-256 (hex digest)."""
    return hashlib.sha256(full_key.encode()).hexdigest()


def verify_api_key(full_key: str, stored_hash: str) -> bool:
    """Constant-time comparison of a presented key against a stored hash."""
    return secrets.compare_digest(hash_api_key(full_key), stored_hash)


def generate_api_key(prefix: str) -> tuple[str, str, str]:
    """Generate a new API key.

    Args:
        prefix: Environment/issuer prefix (e.g. ``"ipper"``).

    Returns:
        ``(full_key, key_prefix, key_hash)`` where ``full_key`` is shown to the
        caller once, ``key_prefix`` is stored for display, and ``key_hash`` is
        the only persisted credential.
    """
    public_id = secrets.token_hex(_PUBLIC_ID_LENGTH // 2)
    secret = secrets.token_urlsafe(_SECRET_NBYTES)
    key_prefix = f"{prefix}_{public_id}"
    full_key = f"{key_prefix}_{secret}"
    return full_key, key_prefix, hash_api_key(full_key)
