"""Password hashing (bcrypt) and stateless JWT access tokens."""
from datetime import timedelta

import bcrypt
import jwt

from app import clock
from app.config import settings

ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode(), password_hash.encode())


def create_token(user_id: int, role: str) -> str:
    now = clock.now()
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.jwt_ttl_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    """Raises jwt.InvalidTokenError (incl. ExpiredSignatureError) on a bad token.
    Expiry is checked against app.clock (not the library's own clock) so tests can freeze time."""
    claims = jwt.decode(
        token, settings.jwt_secret, algorithms=[ALGORITHM],
        options={"require": ["exp", "sub"], "verify_exp": False},
    )
    if claims["exp"] <= clock.now().timestamp():
        raise jwt.ExpiredSignatureError("Signature has expired")
    return claims
