"""JWT 鉴权模块。

设计要点：
- 密码不明文存储：pbkdf2_hmac(sha256, salt, 100000) 派生哈希，校验用
  hmac.compare_digest 常量时间比对，防时序侧信道。
- Token：PyJWT 签发 HS256，payload 含 sub(用户名)/iat/exp，服务端无状态校验，
  不依赖服务端 session，便于水平扩展。
- 用 FastAPI 依赖注入（Depends）保护路由，未登录统一返回 401 + WWW-Authenticate。
- AUTH_ENABLED=0 可整体关闭鉴权（本地演示/压测用），平滑升级不影响既有调用方。
"""
import base64
import hashlib
import hmac
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer

from config import settings

ALGORITHM = "HS256"
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)


def verify_password(password: str) -> bool:
    """校验密码，常量时间比对。"""
    try:
        salt = base64.b64decode(settings.AUTH_PASSWORD_SALT)
        expect = base64.b64decode(settings.AUTH_PASSWORD_HASH)
    except Exception:
        return False
    return hmac.compare_digest(_derive(password, salt), expect)


def create_access_token(subject: str, expires_delta: timedelta | None = None) -> tuple[str, int]:
    """签发 token，返回 (token, 有效期秒数)。"""
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(minutes=settings.JWT_EXPIRE_MINUTES))
    payload = {"sub": subject, "iat": now, "exp": expire}
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm=ALGORITHM)
    return token, int((expire - now).total_seconds())


def decode_access_token(token: str) -> str:
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="无效的访问凭证")
    sub = payload.get("sub")
    if not sub:
        raise HTTPException(status_code=401, detail="凭证缺少用户信息")
    return sub


def current_user(token: str | None = Depends(oauth2_scheme)) -> str:
    """受保护路由的依赖：开启鉴权时强制校验，关闭时放行。"""
    if not settings.AUTH_ENABLED:
        return "anonymous"
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或凭证缺失",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return decode_access_token(token)
