"""Signed-in users (Amazon Cognito).

Staff and customers sign in to the same Cognito user pool. The browser sends
the Cognito ID token as "Authorization: Bearer <token>"; the API checks its
signature against the pool's public keys (JWKS), its issuer, audience (our app
client), expiry and token_use. Membership of the "staff" group gives staff
rights (everything the admin key allows); everyone else is a customer who can
only see and act on bags linked to their own account.

Locally, with no user pool configured, sign-in is simply unavailable.
"""
from dataclasses import dataclass, field
from typing import Optional

from fastapi import Header, HTTPException

from . import config as C

STAFF_GROUP = "staff"
PASSENGER_GROUP = "passengers"
_jwks = {"client": None}
_joined = set()  # (sub, group) already added by this container


@dataclass
class User:
    sub: str
    email: str
    name: str
    groups: list = field(default_factory=list)
    username: str = ""

    @property
    def is_staff(self) -> bool:
        return STAFF_GROUP in self.groups

    @property
    def role(self) -> str:
        return "staff" if self.is_staff else "customer"


def enabled() -> bool:
    return bool(C.COGNITO_POOL_ID and C.COGNITO_CLIENT_ID)


def issuer() -> str:
    return f"https://cognito-idp.{C.COGNITO_REGION}.amazonaws.com/{C.COGNITO_POOL_ID}"


def _signing_key(token: str):
    import jwt
    if _jwks["client"] is None:
        _jwks["client"] = jwt.PyJWKClient(issuer() + "/.well-known/jwks.json", cache_keys=True, lifespan=3600)
    return _jwks["client"].get_signing_key_from_jwt(token).key


def verify(token: Optional[str]) -> Optional[User]:
    """The user a Cognito ID token belongs to, or None if it is not valid for this app."""
    if not token or not enabled():
        return None
    try:
        import jwt
        claims = jwt.decode(token, _signing_key(token), algorithms=["RS256"], audience=C.COGNITO_CLIENT_ID,
                            issuer=issuer(), options={"require": ["exp", "iat", "sub", "aud", "iss"]}, leeway=30)
    except Exception:
        return None
    if claims.get("token_use") != "id":
        return None
    email = claims.get("email", "")
    return User(sub=claims["sub"], email=email, name=(claims.get("name") or email.split("@")[0])[:80],
                groups=list(claims.get("cognito:groups") or []),
                username=claims.get("cognito:username") or claims["sub"])


def bearer(authorization: Optional[str]) -> Optional[str]:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def current_user(authorization: Optional[str] = Header(default=None)) -> Optional[User]:
    return verify(bearer(authorization))


def require_user(authorization: Optional[str] = Header(default=None)) -> User:
    user = verify(bearer(authorization))
    if not user:
        raise HTTPException(401, "sign in required")
    return user


def _idp():
    import boto3
    return boto3.client("cognito-idp", region_name=C.COGNITO_REGION)


def add_to_group(user: User, group: str):
    if (user.sub, group) in _joined or group in user.groups:
        return
    _idp().admin_add_user_to_group(UserPoolId=C.COGNITO_POOL_ID, Username=user.username or user.sub, GroupName=group)
    _joined.add((user.sub, group))


def remove_from_group(user: User, group: str):
    try:
        _idp().admin_remove_user_from_group(UserPoolId=C.COGNITO_POOL_ID, Username=user.username or user.sub,
                                            GroupName=group)
    except Exception:
        pass  # was not a member
    _joined.discard((user.sub, group))
