from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import security
from app.config import settings
from app.db import SessionLocal, get_session
from app.deps import CurrentUser, current_user
from app.errors import DomainError, not_found
from app.models import User
from app.schemas import LoginIn, RegisterIn, TokenOut, UserOut

router = APIRouter(prefix="/auth", tags=["Auth"])

# Hash once at import so a login for an unknown email costs the same time as a wrong password
# (no user enumeration through response timing).
_DUMMY_HASH = security.hash_password("dummy-password-1")


@router.post("/register", response_model=UserOut, status_code=201, summary="Register a new user (role=user)")
def register(data: RegisterIn):
    try:
        with SessionLocal.begin() as session:
            user = User(email=data.email.lower(), password_hash=security.hash_password(data.password),
                        full_name=data.full_name, role="user")
            session.add(user)
            session.flush()
            return UserOut.model_validate(user)
    except IntegrityError:
        raise DomainError(409, "EMAIL_TAKEN", "Email is already registered")


@router.post("/login", response_model=TokenOut, summary="Exchange email + password for a JWT")
def login(data: LoginIn, session: Session = Depends(get_session)):
    user = session.scalar(select(User).where(func.lower(User.email) == data.email.lower()))
    password_ok = security.verify_password(data.password, user.password_hash if user else _DUMMY_HASH)
    if user is None or not password_ok:
        raise DomainError(401, "BAD_CREDENTIALS", "Invalid email or password")
    return TokenOut(access_token=security.create_token(user.id, user.role), expires_in=settings.jwt_ttl_minutes * 60)


@router.get("/me", response_model=UserOut, summary="Current user profile")
def me(user: CurrentUser = Depends(current_user), session: Session = Depends(get_session)):
    row = session.get(User, user.id)
    if row is None:
        raise not_found("User")
    return UserOut.model_validate(row)
