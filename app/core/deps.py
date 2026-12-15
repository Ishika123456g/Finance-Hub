"""
FastAPI dependencies for JWT authentication and current-user resolution.
"""

from typing import Optional
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),  
) -> User:
    """ 
    Validate Bearer JWT token and return the authenticated User.
    - Returns 401 if token is missing, invalid, expired, or user not found.
    - Returns 403 if the user account is inactive.
    """
    auth_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing or invalid authentication token.",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if not credentials or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise auth_error

    token = credentials.credentials
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.InvalidTokenError:
        raise auth_error

    sub = payload.get("sub")
    user_id = payload.get("user_id")
    if not sub and user_id is None:
        raise auth_error

    user: Optional[User] = None
    if isinstance(user_id, int):
        user = db.query(User).filter(User.id == user_id).first()

    if not user and sub:
        sub_str = str(sub).strip()
        user = (
            db.query(User)
            .filter(
                (User.phone_number == sub_str)
                | (func.lower(User.email) == sub_str.lower())
            )
            .first()
        )
        if not user and sub_str.isdigit():
            user = db.query(User).filter(User.id == int(sub_str)).first()

    if not user:
        raise auth_error

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive.",
        )

    return user

