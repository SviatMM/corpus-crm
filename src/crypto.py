"""Криптографія CORPUS CRM: PBKDF2-паролі, сесійні токени й Timestamp-HMAC."""

import hashlib
import hmac
import secrets
import time

_PBKDF2_ITERATIONS = 600_000
_HMAC_MAX_SKEW_SECONDS = 300
_DUMMY_PBKDF2_SALT = "corpus_crm_dummy_timing_salt_2026"
_DUMMY_PASSWORD_HASH = (
    f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${_DUMMY_PBKDF2_SALT}${'0' * 64}"
)


def hash_password(plain_password: str) -> str:
    """Хешувати пароль оператора через PBKDF2-HMAC-SHA256 (600k ітерацій)."""
    # 1. Генеруємо криптографічно стійку сіль і обчислюємо ключ
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        plain_password.encode("utf-8"),
        salt.encode("utf-8"),
        _PBKDF2_ITERATIONS,
    ).hex()

    # 2. Повертаємо версіонований рядок із алгоритмом, ітераціями, сіллю й хешем
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt}${digest}"


def verify_password(plain_password: str, stored_hash: str) -> bool:
    """Перевірити пароль оператора у constant-time через hmac.compare_digest."""
    # 1. Розбираємо версіонований формат pbkdf2_sha256$iterations$salt$digest
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
    except ValueError:
        return False
    salt, expected = parts[2], parts[3]

    # 2. Обчислюємо хеш кандидата й порівнюємо без витоку часу
    candidate = hashlib.pbkdf2_hmac(
        "sha256",
        plain_password.encode("utf-8"),
        salt.encode("utf-8"),
        iterations,
    ).hex()
    return hmac.compare_digest(candidate, expected)


def verify_password_dummy(password: str) -> bool:
    """Виконати повний раунд PBKDF2 (600k) для усунення timing-оракула email."""
    # 1. Запускаємо повний обсяг PBKDF2-HMAC-SHA256 на фіктивній солі
    verify_password(password, _DUMMY_PASSWORD_HASH)
    # 2. Завжди повертаємо False незалежно від переданого пароля
    return False


def generate_session_token() -> tuple[str, str]:
    """Згенерувати випадковий токен сесії оператора та його SHA-256 хеш."""
    # 1. Створюємо високоентропійний токен через secrets
    raw_token = f"crm_{secrets.token_urlsafe(32)}"

    # 2. Повертаємо сирий токен (клієнту) та хеш (у таблицю crm_sessions)
    return raw_token, hash_session_token(raw_token)


def hash_session_token(raw_token: str) -> str:
    """Обчислити SHA-256 хеш Bearer-токена сесії оператора."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def verify_service_key(provided_key: str, expected_key: str) -> bool:
    """Порівняти service-to-service API-ключ у constant-time."""
    if not provided_key or not expected_key:
        return False
    return hmac.compare_digest(provided_key.strip(), expected_key.strip())


def sign_timestamped_payload(
    raw_body: bytes,
    timestamp: str,
    secret: str,
) -> str:
    """Підписати тіло HTTP-події з прив'язкою до Unix-timestamp (HMAC-SHA256)."""
    # 1. Зв'язуємо мітку часу й сирі байти тіла для захисту від Replay Attack
    signed_input = timestamp.encode("utf-8") + b"." + raw_body
    digest = hmac.new(
        secret.encode("utf-8"),
        signed_input,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


def verify_timestamped_signature(
    raw_body: bytes,
    timestamp_header: str,
    signature_header: str,
    secret: str,
    *,
    now_ts: int | None = None,
    max_skew_seconds: int = _HMAC_MAX_SKEW_SECONDS,
) -> bool:
    """Перевірити HMAC-SHA256 підпис і вікно свіжості timestamp (±300 с)."""
    # 1. Валідуємо наявність заголовків і коректність цілочисельного timestamp
    if not timestamp_header or not signature_header:
        return False
    if not signature_header.startswith("sha256="):
        return False
    try:
        ts_val = int(timestamp_header.strip())
    except ValueError:
        return False

    # 2. Перевіряємо, що мітка часу лежить у дозволеному вікні anti-replay
    current_ts = int(time.time()) if now_ts is None else now_ts
    if abs(current_ts - ts_val) > max_skew_seconds:
        return False

    # 3. Порівнюємо очікуваний і отриманий дайджест у constant-time
    expected = sign_timestamped_payload(raw_body, str(ts_val), secret)
    return hmac.compare_digest(expected, signature_header.strip())
