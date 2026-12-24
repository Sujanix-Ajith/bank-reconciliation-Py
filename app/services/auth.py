"""Login, sessions, passwords and users (FR-12.1, FR-12.2)."""

import hashlib
import re
import secrets
from datetime import datetime, timedelta

import bcrypt
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, FieldErrors, NotFoundError
from app.core.models import ROLES, User, UserSession
from app.services import audit, config

MAX_ATTEMPTS = 5
LOCK_MINUTES = 15
_DUMMY_HASH = bcrypt.hashpw(b"not-a-password", bcrypt.gensalt(12))


def hash_password(password: str) -> str:
    """Return a salted bcrypt hash."""
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(12)).decode()


def verify_password(password: str, stored: str) -> bool:
    """Check a password. Hashes of the PHP application ($2y$) are accepted."""
    if len(password.encode()) > 72:
        return False
    try:
        return bcrypt.checkpw(password.encode(), stored.replace("$2y$", "$2b$", 1).encode())
    except ValueError:
        return False


def check_strength(password: str) -> str:
    """Return a message when the password is too weak."""
    if len(password) < 8 or not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "Use at least 8 characters with letters and digits"
    if len(password.encode()) > 72:
        return "Use at most 72 characters"
    return ""


def login(db: Session, login_id: str, password: str) -> tuple[User, str]:
    """Check the credentials and open a session. Every attempt is logged."""
    now = datetime.now()
    user = db.scalar(
        select(User).where(User.login_id == login_id.strip().lower()).with_for_update()
    )
    if user is None:
        bcrypt.checkpw(b"x", _DUMMY_HASH)
        audit.record(db, None, "login_failed", "user", None, "Login failed: unknown user ID")
        db.commit()
        raise AppError("The user ID or password is not correct.")
    if user.locked_until and user.locked_until > now:
        audit.record(db, user.id, "login_failed", "user", user.id, "Login failed: account locked")
        db.commit()
        raise AppError(f"The account is locked. Try again after {user.locked_until:%H:%M}.")
    if not verify_password(password, user.password) or not user.active:
        _count_failure(db, user, now)
    user.failed_attempts, user.locked_until, user.last_login_at = 0, None, now
    if not user.password.startswith("$2b$12$"):
        user.password = hash_password(password)
    audit.record(db, user.id, "login", "user", user.id, "Logged in")
    token = open_session(db, user)
    db.commit()
    return user, token


def _count_failure(db: Session, user: User, now: datetime) -> None:
    user.failed_attempts += 1
    message = "The user ID or password is not correct."
    if user.failed_attempts >= MAX_ATTEMPTS:
        user.failed_attempts = 0
        user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
        message = f"Account locked for {LOCK_MINUTES} minutes after {MAX_ATTEMPTS} wrong passwords."
    audit.record(db, user.id, "login_failed", "user", user.id, message)
    db.commit()
    raise AppError(message)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(db: Session, user: User) -> str:
    """Create a session and return the cookie token."""
    now = datetime.now()
    db.execute(delete(UserSession).where(UserSession.last_seen < now - timedelta(days=1)))
    token = secrets.token_urlsafe(32)
    db.add(
        UserSession(
            token_hash=_hash_token(token),
            user_id=user.id,
            csrf_token=secrets.token_urlsafe(32),
            last_seen=now,
        )
    )
    return token


def find_session(db: Session, token: str | None) -> UserSession | None:
    """Return the live session of a cookie and extend it, or None when it has expired."""
    if not token:
        return None
    session = db.get(UserSession, _hash_token(token))
    if session is None:
        return None
    now = datetime.now()
    expired = now - session.last_seen >= timedelta(minutes=config.session_minutes(db))
    if expired or not session.user.active:
        db.delete(session)
        db.commit()
        return None
    if now - session.last_seen > timedelta(seconds=20):
        session.last_seen = now
        db.commit()
    return session


def close_session(db: Session, session: UserSession) -> None:
    """Log out."""
    audit.record(db, session.user_id, "logout", "user", session.user_id, "Logged out")
    db.delete(session)
    db.commit()


def _close_all(db: Session, user_id: int, keep: str = "") -> None:
    db.execute(
        delete(UserSession).where(UserSession.user_id == user_id, UserSession.token_hash != keep)
    )


def change_password(
    db: Session, session: UserSession, current: str, new: str, confirm: str
) -> None:
    """Change the user's own password and end their other sessions."""
    user = session.user
    if not verify_password(current, user.password):
        raise FieldErrors({"current": "The current password is not correct"})
    weakness = check_strength(new)
    if weakness:
        raise FieldErrors({"new": weakness})
    if new == current:
        raise FieldErrors({"new": "Choose a password you are not using now"})
    if new != confirm:
        raise FieldErrors({"confirm": "The two new passwords differ"})
    user.password, user.must_change_password = hash_password(new), False
    _close_all(db, user.id, keep=session.token_hash)
    audit.record(db, user.id, "password", "user", user.id, "Changed own password")
    db.commit()


def get_user(db: Session, user_id: int) -> User:
    """Load a user or raise NotFoundError."""
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError("The user was not found.")
    return user


def _temporary_password() -> str:
    return secrets.token_urlsafe(9) + "7a"


def create_user(db: Session, admin_id: int | None, login_id: str, name: str, role: str) -> str:
    """Create a user and return the temporary password, which is shown once."""
    login_id, name = login_id.strip().lower(), name.strip()
    errors = _user_errors(name, role)
    if not re.fullmatch(r"[a-z0-9._@\-]{3,100}", login_id):
        errors["login_id"] = "Use 3 or more letters, digits, dots, hyphens or @"
    elif db.scalar(select(User.id).where(User.login_id == login_id)):
        errors["login_id"] = "User ID already exists"
    if errors:
        raise FieldErrors(errors)
    password = _temporary_password()
    user = User(
        login_id=login_id,
        name=name,
        role=role,
        password=hash_password(password),
        must_change_password=True,
    )
    db.add(user)
    db.flush()
    audit.record(
        db, admin_id, "create", "user", user.id, f"User {login_id} created as {ROLES[role]}"
    )
    db.commit()
    return password


def _user_errors(name: str, role: str) -> dict[str, str]:
    errors = {}
    if not name:
        errors["name"] = "This field is required"
    if role not in ROLES:
        errors["role"] = "Select a role"
    return errors


def update_user(db: Session, admin: User, user_id: int, name: str, role: str, active: bool) -> None:
    """Change the name, role or status of a user."""
    user = get_user(db, user_id)
    errors = _user_errors(name.strip(), role)
    if user.id == admin.id and (not active or role != user.role):
        errors["role"] = "You cannot change your own role or status"
    if errors:
        raise FieldErrors(errors)
    if role != user.role or not active:
        _close_all(db, user.id)
    user.name, user.role, user.active = name.strip(), role, active
    audit.record(
        db,
        admin.id,
        "update",
        "user",
        user.id,
        f"User {user.login_id} updated",
        {"role": role, "active": active},
    )
    db.commit()


def reset_password(db: Session, admin: User, user_id: int) -> str:
    """Set a temporary password, unlock the account and return the password once."""
    user = get_user(db, user_id)
    password = _temporary_password()
    user.password, user.must_change_password = hash_password(password), True
    user.failed_attempts, user.locked_until = 0, None
    _close_all(db, user.id)
    audit.record(db, admin.id, "password", "user", user.id, f"Password reset for {user.login_id}")
    db.commit()
    return password
