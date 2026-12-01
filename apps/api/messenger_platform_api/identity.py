"""User identity boundary; mail is committed to a separately dispatched outbox."""
import asyncio
import hashlib
import hmac
import re
import secrets
import time
from datetime import timedelta
from uuid import UUID, uuid4
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, model_validator
import pyotp
from sqlalchemy import insert, select, update, text, func
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import identity_models as im, models as m
from .security import utcnow, encrypt_secret, decrypt_secret
from .identity_mail import enqueue_token, enqueue_notification, flush_local, require_identity_mail, MailDeliveryError

hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)
DUMMY_HASH = hasher.hash("synthetic-dummy-password-never-accepted")
password_budget = asyncio.Semaphore(4)


async def assert_identity_role(connection):
    row=(await connection.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user"))).one()
    owns=await connection.scalar(text("SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename IN ('users','user_credentials') AND tableowner=current_user"))
    messages_access=await connection.scalar(text("SELECT has_table_privilege(current_user,'public.messages','SELECT')"))
    if row.rolsuper or row.rolbypassrls or owns or messages_access:
        raise RuntimeError("Unsafe identity database role")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Signup(Strict):
    email: EmailStr
    password: SecretStr = Field(min_length=12, max_length=128)


class Login(Signup):
    otp: str | None = Field(default=None, pattern=r"^[0-9]{6}$")
    recovery_code: SecretStr | None = Field(default=None, min_length=40, max_length=40)

    @model_validator(mode="after")
    def one_factor(self):
        if self.otp is not None and self.recovery_code is not None:
            raise ValueError("choose_one_mfa_factor")
        return self


class FreshFactor(Strict):
    password: SecretStr = Field(min_length=12, max_length=128)
    otp: str | None = Field(default=None, pattern=r"^[0-9]{6}$")
    recovery_code: SecretStr | None = Field(default=None, min_length=40, max_length=40)

    @model_validator(mode="after")
    def one_factor(self):
        if self.otp is not None and self.recovery_code is not None:
            raise ValueError("choose_one_mfa_factor")
        return self


class ReplacementID(Strict):
    replacement_id: UUID


class ReplacementConfirmation(ReplacementID):
    otp: str = Field(pattern=r"^[0-9]{6}$")


class Token(Strict):
    token: SecretStr = Field(min_length=40, max_length=150)


class Reset(Token):
    password: SecretStr = Field(min_length=12, max_length=128)


class Email(Strict):
    email: EmailStr


class OTP(Strict):
    otp: str = Field(pattern=r"^[0-9]{6}$")


def identity_engine(request):
    engine = getattr(request.app.state, "identity_engine", None)
    if engine is None:
        raise HTTPException(503, "identity_not_configured")
    return engine


def cookie_name(settings):
    return "mp_dev_session" if settings.environment in ("development", "test") else "__Host-mp_session"


def require_origin(request):
    if request.headers.get("origin") != request.app.state.settings.public_origin:
        raise HTTPException(403, "origin_not_allowed")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "origin_not_allowed")


def require_bootstrap_origin(request):
    """A credentialed same-origin fetch may recover CSRF; navigation may not."""
    if request.headers.get("x-mp-bootstrap") != "1":
        raise HTTPException(403, "bootstrap_header_required")
    origin = request.headers.get("origin")
    expected = request.app.state.settings.public_origin
    site = request.headers.get("sec-fetch-site")
    if origin is not None and origin != expected:
        raise HTTPException(403, "origin_not_allowed")
    if site is not None and site != "same-origin":
        raise HTTPException(403, "origin_not_allowed")
    if origin is None and site is None:
        try:
            referrer = urlsplit(request.headers.get("referer", ""))
            referrer_origin = f"{referrer.scheme}://{referrer.netloc}"
        except ValueError:
            raise HTTPException(403, "origin_not_allowed") from None
        if referrer_origin != expected:
            raise HTTPException(403, "origin_not_allowed")


def mfa_view(credential, verified):
    pending_expiry = credential["pending_totp_expires_at"]
    return {
        "mfa_verified": verified,
        "mfa_enrolled": bool(credential["totp_secret_ciphertext"]),
        "mfa_enrollment_expires_at": pending_expiry.isoformat()
            if credential["pending_totp_ciphertext"] and pending_expiry and pending_expiry > utcnow() else None,
    }


def recovery_deadline(session):
    deadline = session["created_at"] + timedelta(minutes=5)
    return deadline if (session["mfa_verified"] and session["authentication_method"] == "recovery_code"
        and deadline > utcnow()) else None


async def recovery_view(connection, credential, session):
    remaining = await connection.scalar(select(func.count()).select_from(im.recovery_codes).where(
        im.recovery_codes.c.user_id == credential["user_id"],
        im.recovery_codes.c.generation == credential["recovery_generation"],
        im.recovery_codes.c.used_at.is_(None), im.recovery_codes.c.revoked_at.is_(None)))
    attempt = (await connection.execute(select(im.replacements.c.id, im.replacements.c.expires_at).where(
        im.replacements.c.user_id == credential["user_id"], im.replacements.c.session_id == session["id"],
        im.replacements.c.mfa_generation == credential["mfa_generation"],
        im.replacements.c.state == "pending", im.replacements.c.expires_at > utcnow()))).mappings().first()
    deadline = recovery_deadline(session)
    return {"authentication_method": session["authentication_method"], "recovery_codes_remaining": remaining,
        "recovery_replacement_expires_at": deadline.isoformat() if deadline else None,
        "mfa_replacement": {"id": str(attempt["id"]), "expires_at": attempt["expires_at"].isoformat()} if attempt else None}


def recovery_digest(user_id, code):
    if not re.fullmatch(r"mrc1-(?:[0-9a-f]{8}-){3}[0-9a-f]{8}", code.lower(), flags=re.ASCII):
        raise HTTPException(401, "mfa_required_or_invalid")
    return digest("mp-mfa-recovery-v1:" + str(user_id) + ":" + code.lower())


async def replace_recovery_codes(connection, credential):
    """Credential lock is held. Codes exist in plaintext only in this response."""
    now, generation = utcnow(), credential["recovery_generation"] + 1
    codes = []
    for _ in range(10):
        value = secrets.token_hex(16)
        codes.append("mrc1-" + "-".join(value[index:index+8] for index in range(0, 32, 8)))
    await connection.execute(update(im.recovery_codes).where(
        im.recovery_codes.c.user_id == credential["user_id"], im.recovery_codes.c.revoked_at.is_(None))
        .values(revoked_at=now))
    await connection.execute(insert(im.recovery_codes), [dict(id=uuid4(), user_id=credential["user_id"],
        generation=generation, verifier=recovery_digest(credential["user_id"], code), created_at=now) for code in codes])
    await connection.execute(update(im.credentials).where(im.credentials.c.user_id == credential["user_id"])
        .values(recovery_generation=generation))
    return {"recovery_codes": codes, "remaining": 10, "generated_at": now.isoformat()}


async def accept_factor(connection, credential, body, settings):
    if not credential["totp_secret_ciphertext"]:
        raise HTTPException(409, "mfa_not_enrolled")
    if body.recovery_code is not None:
        verifier = recovery_digest(credential["user_id"], body.recovery_code.get_secret_value())
        found = await connection.scalar(update(im.recovery_codes).where(
            im.recovery_codes.c.user_id == credential["user_id"],
            im.recovery_codes.c.generation == credential["recovery_generation"],
            im.recovery_codes.c.verifier == verifier, im.recovery_codes.c.used_at.is_(None),
            im.recovery_codes.c.revoked_at.is_(None)).values(used_at=utcnow()).returning(im.recovery_codes.c.id))
        if not found:
            raise HTTPException(401, "mfa_required_or_invalid")
        return "recovery_code"
    secret = decrypt_secret(credential["totp_secret_ciphertext"], settings.encryption_key)
    counter = otp_counter(secret, body.otp, credential["last_totp_counter"])
    if counter is None:
        raise HTTPException(401, "mfa_required_or_invalid")
    await connection.execute(update(im.credentials).where(im.credentials.c.user_id == credential["user_id"])
        .values(last_totp_counter=counter))
    return "totp"


async def fresh_password(request, user, supplied):
    """Bounded Argon2 work outside the credential lock, then compare under lock."""
    async with identity_engine(request).connect() as connection:
        encoded = await connection.scalar(select(im.credentials.c.password_hash).where(im.credentials.c.user_id == user["id"]))
    if not encoded or not await verify_password(encoded, supplied.get_secret_value()):
        raise HTTPException(401, "reauthentication_failed")
    return encoded


async def cancel_replacements(connection, user_id, *, session_id=None, state="cancelled"):
    query = update(im.replacements).where(im.replacements.c.user_id == user_id, im.replacements.c.state == "pending")
    if session_id is not None:
        query = query.where(im.replacements.c.session_id == session_id)
    await connection.execute(query.values(state=state, secret_ciphertext=None, finished_at=utcnow()))


async def notify_security(connection, user_id, event, settings):
    # The notification intent is committed with the identity mutation. Neither
    # this outbox nor the local mail file contains passwords, codes, or QR data.
    notification = (await connection.execute(insert(im.notifications).values(
        id=uuid4(), user_id=user_id, event=event).returning(im.notifications))).mappings().one()
    await enqueue_notification(connection, settings, notification)


async def flush_security_notifications(request, user_id):
    """Local-only post-commit fast path. The separate worker performs SMTP."""
    await flush_local(identity_engine(request), request.app.state.settings, user_id)


async def throttle(request, discriminator, maximum=10):
    engine = identity_engine(request)
    window = int(time.time()) // 60
    client_ip = request.client.host if request.client else "unknown"
    buckets = [(digest("ip:"+client_ip), 60), (digest(discriminator), maximum)]
    async with engine.begin() as connection:
        for bucket, limit in buckets:
            statement = pg_insert(im.rates).values(bucket=bucket, window=window, count=1)
            count = await connection.scalar(statement.on_conflict_do_update(
                index_elements=[im.rates.c.bucket, im.rates.c.window],
                set_={"count": im.rates.c.count+1}).returning(im.rates.c.count))
            if count > limit:
                # Commit rejected attempts too; exceptions outside transaction boundary.
                await connection.commit()
                raise HTTPException(429, "identity_rate_limited", headers={"Retry-After": "60"})


async def verify_password(encoded, plain):
    async with password_budget:
        try:
            return await asyncio.to_thread(hasher.verify, encoded, plain)
        except (VerificationError, InvalidHashError):
            return False


async def hash_password(plain):
    async with password_budget:
        return await asyncio.to_thread(hasher.hash, plain)


async def audit(connection, action, user_id=None):
    await connection.execute(insert(im.audit).values(id=uuid4(), user_id=user_id, action=action))


def mail_available(request):
    try:
        require_identity_mail(request.app.state.settings)
    except MailDeliveryError:
        raise HTTPException(503, "email_delivery_not_configured")


async def issue_token(connection, user_id, purpose):
    # All identity mutations lock the credential before any session/token row.
    # This serializes reset requests even when no previous token exists yet.
    await connection.execute(select(im.credentials.c.user_id).where(
        im.credentials.c.user_id==user_id).with_for_update())
    token_id = uuid4()
    token = f"{token_id.hex}.{secrets.token_urlsafe(32)}"
    await connection.execute(update(im.tokens).where(im.tokens.c.user_id==user_id,
        im.tokens.c.purpose==purpose, im.tokens.c.used_at.is_(None)).values(used_at=utcnow()))
    await connection.execute(insert(im.tokens).values(id=token_id, user_id=user_id, purpose=purpose,
        verifier=digest(token), expires_at=utcnow()+timedelta(minutes=30)))
    return token


async def consume_token(connection, supplied, purpose):
    try:
        token_id = UUID(hex=supplied.split(".", 1)[0])
    except (ValueError, IndexError):
        raise HTTPException(400, "identity_token_invalid") from None
    user_id = await connection.scalar(select(im.tokens.c.user_id).where(im.tokens.c.id==token_id))
    if user_id is None:
        raise HTTPException(400, "identity_token_invalid")
    await connection.execute(select(im.credentials.c.user_id).where(
        im.credentials.c.user_id==user_id).with_for_update())
    token = (await connection.execute(select(im.tokens).where(im.tokens.c.id==token_id)
                .with_for_update())).mappings().first()
    if (not token or token["purpose"]!=purpose or token["used_at"] or token["expires_at"]<=utcnow()
            or not hmac.compare_digest(token["verifier"], digest(supplied))):
        raise HTTPException(400, "identity_token_invalid")
    await connection.execute(update(im.tokens).where(im.tokens.c.id==token_id).values(used_at=utcnow()))
    return token["user_id"]


def otp_counter(secret, otp, last):
    if not otp:
        return None
    now = int(time.time()) // 30
    totp = pyotp.TOTP(secret)
    for counter in (now-1, now, now+1):
        if counter > last and hmac.compare_digest(totp.at(counter*30), otp):
            return counter
    return None


async def lock_current_identity(connection, user):
    """Recheck authorization under the same lock used by reset and session minting.

    The request dependency has already checked the cookie and CSRF. It cannot
    authorize a later identity mutation after another request revokes that session.
    """
    credential = (await connection.execute(select(im.credentials).where(
        im.credentials.c.user_id==user["id"]).with_for_update())).mappings().first()
    session = (await connection.execute(select(im.sessions).where(
        im.sessions.c.id==user["session_id"], im.sessions.c.user_id==user["id"])
        .with_for_update())).mappings().first()
    now = utcnow()
    if (not credential or not credential["verified_at"] or not session or session["revoked_at"]
            or session["expires_at"]<=now or session["last_seen_at"]+timedelta(minutes=30)<=now):
        raise HTTPException(401, "session_invalid")
    return credential, session


async def current_user(request: Request):
    engine = identity_engine(request)
    settings = request.app.state.settings
    supplied = request.cookies.get(cookie_name(settings), "")
    if not 50 <= len(supplied) <= 150:
        raise HTTPException(401, "session_invalid")
    try:
        session_id = UUID(hex=supplied.split(".", 1)[0])
    except ValueError:
        raise HTTPException(401, "session_invalid") from None
    async with engine.begin() as connection:
        # Touching last_seen_at can wait behind logout/reset. Lock before reading
        # the authority snapshot so a completed revocation is never overwritten
        # using a valid row read before that wait. No credential lock is taken
        # here; identity mutations retain their credential -> session order.
        row = (await connection.execute(select(im.sessions).where(im.sessions.c.id==session_id)
            .with_for_update())).mappings().first()
        now = await connection.scalar(select(func.clock_timestamp()))
        if (not row or row["revoked_at"] or row["expires_at"]<=now
                or row["last_seen_at"]+timedelta(minutes=30)<=now
                or not hmac.compare_digest(row["verifier"], digest(supplied))):
            raise HTTPException(401, "session_invalid")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            require_origin(request)
            csrf = request.headers.get("x-csrf-token", "")
            if len(csrf)>128 or not hmac.compare_digest(row["csrf_verifier"], digest(csrf)):
                raise HTTPException(403, "csrf_invalid")
        user = (await connection.execute(select(m.users.c.id, m.users.c.email, im.credentials.c.locale,
            im.credentials.c.timezone, im.credentials.c.verified_at, im.credentials.c.totp_secret_ciphertext,
            im.credentials.c.pending_totp_ciphertext, im.credentials.c.pending_totp_expires_at,
            im.credentials.c.user_id, im.credentials.c.mfa_generation, im.credentials.c.recovery_generation)
            .join(im.credentials, im.credentials.c.user_id==m.users.c.id).where(m.users.c.id==row["user_id"]))).mappings().one()
        if not user["verified_at"]:
            raise HTTPException(403, "email_not_verified")
        recovery = await recovery_view(connection, user, row)
        now = await connection.scalar(select(func.clock_timestamp()))
        if row["expires_at"] <= now or row["last_seen_at"] + timedelta(minutes=30) <= now:
            raise HTTPException(401, "session_invalid")
        # Automatic Inbox invalidations/watchdogs must not keep an unattended
        # login alive. Automatic read acknowledgements also use this header;
        # POST still passes the ordinary Origin and CSRF checks above.
        background = request.headers.get("x-mp-background") == "1"
        if not background:
            await connection.execute(update(im.sessions).where(im.sessions.c.id==session_id).values(last_seen_at=now))
    return {"id":user["id"],"email":user["email"],"locale":user["locale"],"timezone":user["timezone"],
            "session_id":session_id, **mfa_view(user, row["mfa_verified"]), **recovery,
            "authenticated_at":row["created_at"]}


async def stream_cookie_user(request: Request, original=None):
    """Validate a fixed stream identity without extending the login idle timer.

    Credential then session SHARE locks follow identity mutation ordering. They
    are released before the caller waits for or writes a network frame.
    """
    supplied = request.cookies.get(cookie_name(request.app.state.settings), "")
    if not 50 <= len(supplied) <= 150:
        raise HTTPException(401, "session_invalid")
    try:
        session_id = UUID(hex=supplied.split(".", 1)[0])
    except ValueError:
        raise HTTPException(401, "session_invalid") from None
    verifier = digest(supplied)
    if original is not None and (
            original["session_id"] != session_id
            or not hmac.compare_digest(original["_cookie_digest"], verifier)):
        raise HTTPException(401, "session_invalid")
    async with identity_engine(request).begin() as connection:
        user_id = await connection.scalar(select(im.sessions.c.user_id).where(im.sessions.c.id == session_id))
        if user_id is None:
            raise HTTPException(401, "session_invalid")
        credential = (await connection.execute(select(im.credentials.c.user_id,
            im.credentials.c.verified_at, im.credentials.c.mfa_generation, im.credentials.c.recovery_generation)
            .where(im.credentials.c.user_id == user_id).with_for_update(read=True))).mappings().first()
        row = (await connection.execute(select(im.sessions).where(im.sessions.c.id == session_id,
            im.sessions.c.user_id == user_id).with_for_update(read=True))).mappings().first()
        now = await connection.scalar(select(func.clock_timestamp()))
        if (not credential or not credential["verified_at"] or not row or row["revoked_at"]
                or row["expires_at"] <= now or row["last_seen_at"] + timedelta(minutes=30) <= now
                or not hmac.compare_digest(row["verifier"], verifier)):
            raise HTTPException(401, "session_invalid")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            require_origin(request)
            csrf = request.headers.get("x-csrf-token", "")
            if len(csrf) > 128 or not hmac.compare_digest(row["csrf_verifier"], digest(csrf)):
                raise HTTPException(403, "csrf_invalid")
        result = {"id": user_id, "session_id": session_id, "mfa_verified": row["mfa_verified"],
            "mfa_generation": credential["mfa_generation"],
            "recovery_generation": credential["recovery_generation"],
            "authenticated_at": row["created_at"], "session_expires_at": row["expires_at"],
            "session_idle_expires_at": row["last_seen_at"] + timedelta(minutes=30),
            "_cookie_digest": verifier}
        if original is not None and any(result[key] != original[key] for key in (
                "id", "session_id", "mfa_generation", "recovery_generation")):
            raise HTTPException(401, "session_invalid")
        return result


async def stream_session_authority(request: Request, snapshots):
    """Return current eligible presence sessions without cookies or idle touches.

    Input comes only from durable leases created after cookie verification. The
    result deliberately excludes identity credentials and contact information.
    """
    if len(snapshots) > 1000:
        raise ValueError("stream_session_batch_limit")
    if not snapshots:
        return {}
    users = sorted({item["user_id"] for item in snapshots}, key=str)
    session_ids = sorted({item["session_id"] for item in snapshots}, key=str)
    async with identity_engine(request).begin() as connection:
        credentials = {row["user_id"]: row for row in (await connection.execute(select(
            im.credentials.c.user_id, im.credentials.c.verified_at, im.credentials.c.mfa_generation,
            im.credentials.c.recovery_generation).where(im.credentials.c.user_id.in_(users))
            .order_by(im.credentials.c.user_id).with_for_update(read=True))).mappings()}
        sessions = {row["id"]: row for row in (await connection.execute(select(im.sessions.c.id,
            im.sessions.c.user_id, im.sessions.c.revoked_at, im.sessions.c.expires_at,
            im.sessions.c.last_seen_at, im.sessions.c.mfa_verified).where(im.sessions.c.id.in_(session_ids))
            .order_by(im.sessions.c.id).with_for_update(read=True))).mappings()}
        now = await connection.scalar(select(func.clock_timestamp()))
        result = {}
        for item in snapshots:
            credential = credentials.get(item["user_id"])
            row = sessions.get(item["session_id"])
            if (not credential or not credential["verified_at"] or not row
                    or row["user_id"] != item["user_id"] or row["revoked_at"]
                    or row["expires_at"] <= now or row["last_seen_at"] + timedelta(minutes=30) <= now
                    or any(credential[key] != item[key] for key in ("mfa_generation", "recovery_generation"))):
                continue
            result[row["id"]] = {"user_id": row["user_id"], "mfa_verified": row["mfa_verified"],
                "mfa_generation": credential["mfa_generation"], "recovery_generation": credential["recovery_generation"]}
        return result


async def issue_session(request, response, connection, user_id, mfa_verified=False, authentication_method=None):
    settings = request.app.state.settings
    if not settings.encryption_key:
        raise HTTPException(503, "identity_encryption_not_configured")
    session_id = uuid4()
    secret = f"{session_id.hex}.{secrets.token_urlsafe(32)}"
    csrf = secrets.token_urlsafe(32)
    now = utcnow()
    method = authentication_method or ("totp" if mfa_verified else "password")
    await connection.execute(insert(im.sessions).values(id=session_id, user_id=user_id,
        verifier=digest(secret), csrf_verifier=digest(csrf),
        csrf_ciphertext=encrypt_secret(csrf, settings.encryption_key), created_at=now,
        last_seen_at=now, expires_at=now+timedelta(hours=12), mfa_verified=mfa_verified,
        authentication_method=method))
    response.set_cookie(cookie_name(settings), secret, httponly=True,
        secure=settings.environment not in ("development", "test"), samesite="strict", max_age=43200, path="/")
    credential = (await connection.execute(select(im.credentials).where(
        im.credentials.c.user_id == user_id))).mappings().one()
    recovery = await recovery_view(connection, credential, {"id": session_id, "created_at": now,
        "mfa_verified": mfa_verified, "authentication_method": method})
    return {"session_id":str(session_id), "csrf_token":csrf, **mfa_view(credential, mfa_verified),
            **recovery, "expires_at":(now+timedelta(hours=12)).isoformat()}


async def bootstrap_user(request: Request):
    require_bootstrap_origin(request)
    return await current_user(request)


def router():
    routes = APIRouter(prefix="/v1/auth", tags=["User authentication"])

    @routes.post("/register", status_code=202)
    async def register(body: Signup, request: Request):
        require_origin(request)
        mail_available(request)
        email = str(body.email).lower()
        await throttle(request,"register:"+email,5)
        encoded = await hash_password(body.password.get_secret_value())
        engine = identity_engine(request)
        async with engine.begin() as connection:
            user_id = uuid4()
            result = await connection.execute(pg_insert(m.users).values(id=user_id,email=email)
                .on_conflict_do_nothing(index_elements=[m.users.c.email]).returning(m.users.c.id))
            if result.scalar_one_or_none() is None:
                return {"status":"verification_requested"}
            await connection.execute(insert(im.credentials).values(user_id=user_id,password_hash=encoded))
            token = await issue_token(connection,user_id,"verify_email")
            await enqueue_token(connection,request.app.state.settings,email,"verify_email",token)
            await audit(connection,"registration.requested",user_id)
        await flush_security_notifications(request, user_id)
        return {"status":"verification_requested"}

    @routes.post("/verify-email")
    async def verify_email(body: Token, request: Request):
        require_origin(request)
        await throttle(request,"verify:"+digest(body.token.get_secret_value()),5)
        async with identity_engine(request).begin() as connection:
            user_id = await consume_token(connection,body.token.get_secret_value(),"verify_email")
            await connection.execute(update(im.credentials).where(im.credentials.c.user_id==user_id).values(verified_at=utcnow()))
            await audit(connection,"email.verified",user_id)
        return {"status":"verified"}

    @routes.post("/verification-request",status_code=202)
    async def verification_request(body: Email,request: Request):
        require_origin(request)
        mail_available(request)
        email=str(body.email).lower()
        await throttle(request,"verification-request:"+email,5)
        async with identity_engine(request).begin() as connection:
            user_id=await connection.scalar(select(m.users.c.id).join(im.credentials,
                im.credentials.c.user_id==m.users.c.id).where(m.users.c.email==email,
                im.credentials.c.verified_at.is_(None)))
            if user_id:
                # Issuance uses the same credential lock as verification/reset.
                await connection.execute(select(im.credentials.c.user_id).where(
                    im.credentials.c.user_id==user_id).with_for_update())
                verified=await connection.scalar(select(im.credentials.c.verified_at).where(
                    im.credentials.c.user_id==user_id))
                if not verified:
                    token=await issue_token(connection,user_id,"verify_email")
                    await enqueue_token(connection,request.app.state.settings,email,"verify_email",token)
                    await audit(connection,"email.verification_requested",user_id)
        if user_id:
            await flush_security_notifications(request, user_id)
        return {"status":"verification_requested"}

    @routes.post("/login")
    async def login(body: Login, request: Request, response: Response):
        require_origin(request)
        email = str(body.email).lower()
        await throttle(request,"login:"+email,10)
        engine = identity_engine(request)
        async with engine.begin() as connection:
            row = (await connection.execute(select(m.users.c.id, im.credentials).join(im.credentials,
                im.credentials.c.user_id==m.users.c.id).where(m.users.c.email==email))).mappings().first()
        valid = await verify_password(row["password_hash"] if row else DUMMY_HASH,body.password.get_secret_value())
        if not row or not valid:
            raise HTTPException(401,"invalid_credentials")
        if not row["verified_at"]:
            raise HTTPException(403,"email_not_verified")
        async with engine.begin() as connection:
            current = (await connection.execute(select(im.credentials).where(im.credentials.c.user_id==row["id"])
                .with_for_update())).mappings().one()
            if current["password_hash"]!=row["password_hash"]:
                raise HTTPException(401,"invalid_credentials")
            method = "password"
            if current["totp_secret_ciphertext"]:
                method = await accept_factor(connection, current, body, request.app.state.settings)
                if method == "recovery_code":
                    await connection.execute(update(im.sessions).where(im.sessions.c.user_id == row["id"])
                        .values(revoked_at=utcnow()))
                    await cancel_replacements(connection, row["id"])
                    await audit(connection, "mfa.recovery_login", row["id"])
                    await notify_security(connection, row["id"], "mfa.recovery_login", request.app.state.settings)
            elif body.otp is not None or body.recovery_code is not None:
                raise HTTPException(401, "mfa_required_or_invalid")
            await audit(connection,"session.created",row["id"])
            result = await issue_session(request,response,connection,row["id"],method != "password",method)
        await flush_security_notifications(request, row["id"])
        return result

    @routes.get("/me")
    async def me(user=Depends(current_user)):
        return {**user,"id":str(user["id"]),"session_id":str(user["session_id"])}

    @routes.get("/session")
    async def bootstrap(request: Request, user=Depends(bootstrap_user)):
        # Serialize against logout, password reset, and MFA's session replacement.
        async with identity_engine(request).begin() as connection:
            credential, session = await lock_current_identity(connection, user)
            if not session["csrf_ciphertext"]:
                raise HTTPException(409, "session_reauthentication_required")
            encryption_key = request.app.state.settings.encryption_key
            if not encryption_key:
                raise HTTPException(503, "identity_encryption_not_configured")
            try:
                csrf = decrypt_secret(session["csrf_ciphertext"], encryption_key)
            except (InvalidToken, ValueError):
                raise HTTPException(503, "session_bootstrap_unavailable") from None
            if not hmac.compare_digest(session["csrf_verifier"], digest(csrf)):
                raise HTTPException(503, "session_bootstrap_unavailable")
            return {"id": str(user["id"]), "email": user["email"], "locale": credential["locale"],
                    "timezone": credential["timezone"], "session_id": str(session["id"]),
                    "csrf_token": csrf, "expires_at": session["expires_at"].isoformat(),
                    "authenticated_at": session["created_at"].isoformat(),
                    **mfa_view(credential, session["mfa_verified"]),
                    **await recovery_view(connection, credential, session)}

    @routes.post("/logout",status_code=204)
    async def logout(request: Request,response: Response,user=Depends(current_user)):
        async with identity_engine(request).begin() as connection:
            await lock_current_identity(connection,user)
            await connection.execute(update(im.sessions).where(im.sessions.c.id==user["session_id"]).values(revoked_at=utcnow()))
            await cancel_replacements(connection, user["id"], session_id=user["session_id"])
            await audit(connection,"session.revoked",user["id"])
        response.delete_cookie(cookie_name(request.app.state.settings),path="/")

    @routes.get("/sessions")
    async def list_sessions(request: Request,user=Depends(current_user)):
        async with identity_engine(request).connect() as connection:
            rows=(await connection.execute(select(im.sessions.c.id,im.sessions.c.created_at,im.sessions.c.expires_at,
                im.sessions.c.last_seen_at).where(im.sessions.c.user_id==user["id"],im.sessions.c.revoked_at.is_(None),
                im.sessions.c.expires_at>utcnow()))).mappings().all()
        return {"items":[dict(row) for row in rows]}

    @routes.delete("/sessions/{session_id}",status_code=204)
    async def revoke_session(session_id: UUID,request: Request,user=Depends(current_user)):
        async with identity_engine(request).begin() as connection:
            await lock_current_identity(connection,user)
            found=await connection.scalar(update(im.sessions).where(im.sessions.c.id==session_id,
                im.sessions.c.user_id==user["id"]).values(revoked_at=utcnow()).returning(im.sessions.c.id))
            if not found:
                raise HTTPException(404,"not_found")
            await cancel_replacements(connection, user["id"], session_id=session_id)
            await audit(connection,"session.revoked",user["id"])

    @routes.post("/password-reset",status_code=202)
    async def reset_request(body: Email,request: Request):
        require_origin(request)
        mail_available(request)
        email=str(body.email).lower()
        await throttle(request,"reset:"+email,5)
        async with identity_engine(request).begin() as connection:
            user_id=await connection.scalar(select(m.users.c.id).join(im.credentials,im.credentials.c.user_id==m.users.c.id)
                .where(m.users.c.email==email))
            if user_id:
                token=await issue_token(connection,user_id,"reset_password")
                await enqueue_token(connection,request.app.state.settings,email,"reset_password",token)
                await audit(connection,"password_reset.requested",user_id)
        if user_id:
            await flush_security_notifications(request, user_id)
        return {"status":"reset_requested"}

    @routes.post("/password-reset/complete")
    async def reset_complete(body: Reset,request: Request):
        require_origin(request)
        await throttle(request,"reset-complete:"+digest(body.token.get_secret_value()),5)
        encoded=await hash_password(body.password.get_secret_value())
        async with identity_engine(request).begin() as connection:
            user_id=await consume_token(connection,body.token.get_secret_value(),"reset_password")
            await connection.execute(update(im.credentials).where(im.credentials.c.user_id==user_id).values(
                password_hash=encoded,pending_totp_ciphertext=None,pending_totp_expires_at=None))
            await connection.execute(update(im.tokens).where(im.tokens.c.user_id==user_id,
                im.tokens.c.purpose=="reset_password",im.tokens.c.used_at.is_(None)).values(used_at=utcnow()))
            await connection.execute(update(im.sessions).where(im.sessions.c.user_id==user_id).values(revoked_at=utcnow()))
            await cancel_replacements(connection, user_id)
            await audit(connection,"password_reset.completed",user_id)
            await notify_security(connection, user_id, "password_reset.completed", request.app.state.settings)
        await flush_security_notifications(request, user_id)
        return {"status":"password_changed","sessions_revoked":True}

    @routes.post("/mfa/enroll")
    async def enroll(request: Request,user=Depends(current_user)):
        settings=request.app.state.settings
        if not settings.encryption_key:
            raise HTTPException(503,"identity_encryption_not_configured")
        await throttle(request,"mfa:"+str(user["id"]),5)
        secret=pyotp.random_base32()
        async with identity_engine(request).begin() as connection:
            credential,session=await lock_current_identity(connection,user)
            if session["created_at"]+timedelta(minutes=10)<=utcnow():
                raise HTTPException(403,"recent_login_required")
            if credential["totp_secret_ciphertext"]:
                raise HTTPException(409,"mfa_already_enrolled")
            await connection.execute(update(im.credentials).where(im.credentials.c.user_id==user["id"]).values(
                pending_totp_ciphertext=encrypt_secret(secret,settings.encryption_key),pending_totp_expires_at=utcnow()+timedelta(minutes=5)))
            await audit(connection,"mfa.enrollment_started",user["id"])
        return {"provisioning_uri":pyotp.TOTP(secret).provisioning_uri(name=user["email"],issuer_name="Messenger Platform"),"expires_in":300}

    @routes.post("/mfa/confirm")
    async def confirm(body: OTP,request: Request,response: Response,user=Depends(current_user)):
        await throttle(request,"mfa:"+str(user["id"]),10)
        async with identity_engine(request).begin() as connection:
            credential,_=await lock_current_identity(connection,user)
            if not credential["pending_totp_ciphertext"] or credential["pending_totp_expires_at"]<=utcnow():
                raise HTTPException(409,"mfa_enrollment_expired")
            secret=decrypt_secret(credential["pending_totp_ciphertext"],request.app.state.settings.encryption_key)
            counter=otp_counter(secret,body.otp,-1)
            if counter is None:
                raise HTTPException(400,"mfa_code_invalid")
            await connection.execute(update(im.credentials).where(im.credentials.c.user_id==user["id"]).values(
                totp_secret_ciphertext=credential["pending_totp_ciphertext"],pending_totp_ciphertext=None,
                pending_totp_expires_at=None,last_totp_counter=counter,mfa_generation=credential["mfa_generation"]+1))
            await connection.execute(update(im.sessions).where(im.sessions.c.user_id==user["id"]).values(revoked_at=utcnow()))
            await cancel_replacements(connection, user["id"])
            codes = await replace_recovery_codes(connection, credential)
            await audit(connection,"mfa.enrolled",user["id"])
            await notify_security(connection, user["id"], "mfa.enrolled", request.app.state.settings)
            result = {**await issue_session(request,response,connection,user["id"],True),
                "recovery_codes": codes["recovery_codes"]}
        await flush_security_notifications(request, user["id"])
        return result

    @routes.get("/mfa/recovery-codes")
    async def list_recovery_codes(request: Request, user=Depends(current_user)):
        async with identity_engine(request).begin() as connection:
            credential, _ = await lock_current_identity(connection, user)
            generation = im.recovery_codes.c.generation == credential["recovery_generation"]
            query = select(func.count()).select_from(im.recovery_codes).where(
                im.recovery_codes.c.user_id == user["id"], generation,
                im.recovery_codes.c.used_at.is_(None), im.recovery_codes.c.revoked_at.is_(None))
            remaining = await connection.scalar(query)
            generated = await connection.scalar(select(func.max(im.recovery_codes.c.created_at)).where(
                im.recovery_codes.c.user_id == user["id"], generation))
            return {"remaining": remaining, "total": 10, "generated_at": generated.isoformat() if generated else None}

    @routes.post("/mfa/recovery-codes/rotate")
    async def rotate_codes(body: FreshFactor, request: Request, user=Depends(current_user)):
        await throttle(request, "mfa-rotate:" + str(user["id"]), 5)
        encoded = await fresh_password(request, user, body.password)
        async with identity_engine(request).begin() as connection:
            credential, _ = await lock_current_identity(connection, user)
            if credential["password_hash"] != encoded:
                raise HTTPException(401, "reauthentication_failed")
            if body.otp is None and body.recovery_code is None:
                raise HTTPException(403, "mfa_factor_required")
            await accept_factor(connection, credential, body, request.app.state.settings)
            await cancel_replacements(connection, user["id"])
            result = await replace_recovery_codes(connection, credential)
            await audit(connection, "mfa.recovery_codes_rotated", user["id"])
            await notify_security(connection, user["id"], "mfa.recovery_codes_rotated", request.app.state.settings)
        await flush_security_notifications(request, user["id"])
        return result

    @routes.post("/mfa/replacement/start")
    async def start_replacement(body: FreshFactor, request: Request, user=Depends(current_user)):
        await throttle(request, "mfa-replace:" + str(user["id"]), 5)
        encoded = await fresh_password(request, user, body.password)
        settings = request.app.state.settings
        if not settings.encryption_key:
            raise HTTPException(503, "identity_encryption_not_configured")
        async with identity_engine(request).begin() as connection:
            credential, session = await lock_current_identity(connection, user)
            if credential["password_hash"] != encoded:
                raise HTTPException(401, "reauthentication_failed")
            if not credential["totp_secret_ciphertext"]:
                raise HTTPException(409, "mfa_not_enrolled")
            if body.otp is not None or body.recovery_code is not None:
                await accept_factor(connection, credential, body, settings)
            elif recovery_deadline(session) is None:
                raise HTTPException(403, "mfa_factor_required")
            # The password is freshly verified. A recovery-login session holds
            # a five-minute, purpose-limited replacement allowance so the last
            # saved code cannot strand its owner. It never authorizes code rotation.
            await cancel_replacements(connection, user["id"])
            replacement_id, secret, expires = uuid4(), pyotp.random_base32(), utcnow()+timedelta(minutes=5)
            await connection.execute(insert(im.replacements).values(id=replacement_id, user_id=user["id"],
                session_id=session["id"], mfa_generation=credential["mfa_generation"],
                secret_ciphertext=encrypt_secret(secret, settings.encryption_key), state="pending", expires_at=expires))
            await audit(connection, "mfa.replacement_started", user["id"])
            await notify_security(connection, user["id"], "mfa.replacement_started", request.app.state.settings)
        await flush_security_notifications(request, user["id"])
        return {"replacement_id": str(replacement_id), "provisioning_uri": pyotp.TOTP(secret).provisioning_uri(
            name=user["email"], issuer_name="Messenger Platform"), "expires_in": 300, "expires_at": expires.isoformat(),
            "mfa_replacement": {"id": str(replacement_id), "expires_at": expires.isoformat()}}

    @routes.post("/mfa/replacement/confirm")
    async def confirm_replacement(body: ReplacementConfirmation, request: Request, response: Response, user=Depends(current_user)):
        await throttle(request, "mfa-replace-confirm:" + str(user["id"]), 10)
        failure = None
        async with identity_engine(request).begin() as connection:
            credential, session = await lock_current_identity(connection, user)
            attempt = (await connection.execute(select(im.replacements).where(im.replacements.c.id == body.replacement_id,
                im.replacements.c.user_id == user["id"], im.replacements.c.session_id == session["id"])
                .with_for_update())).mappings().first()
            if not attempt or attempt["state"] != "pending":
                raise HTTPException(404, "mfa_replacement_not_found")
            if attempt["expires_at"] <= utcnow():
                await cancel_replacements(connection, user["id"], session_id=session["id"], state="expired")
                failure = "mfa_replacement_expired"
            elif attempt["mfa_generation"] != credential["mfa_generation"]:
                await cancel_replacements(connection, user["id"], session_id=session["id"])
                failure = "mfa_replacement_superseded"
            else:
                secret = decrypt_secret(attempt["secret_ciphertext"], request.app.state.settings.encryption_key)
                counter = otp_counter(secret, body.otp, -1)
                if counter is None:
                    raise HTTPException(400, "mfa_code_invalid")
                await connection.execute(update(im.credentials).where(im.credentials.c.user_id == user["id"]).values(
                    totp_secret_ciphertext=attempt["secret_ciphertext"], last_totp_counter=counter,
                    mfa_generation=credential["mfa_generation"]+1, pending_totp_ciphertext=None, pending_totp_expires_at=None))
                await connection.execute(update(im.replacements).where(im.replacements.c.id == attempt["id"])
                    .values(state="confirmed", secret_ciphertext=None, finished_at=utcnow()))
                await connection.execute(update(im.sessions).where(im.sessions.c.user_id == user["id"]).values(revoked_at=utcnow()))
                codes = await replace_recovery_codes(connection, credential)
                await audit(connection, "mfa.replaced", user["id"])
                await notify_security(connection, user["id"], "mfa.replaced", request.app.state.settings)
                result = {**await issue_session(request, response, connection, user["id"], True),
                    "recovery_codes": codes["recovery_codes"]}
        if failure:
            raise HTTPException(409, failure)
        await flush_security_notifications(request, user["id"])
        return result

    @routes.post("/mfa/replacement/cancel", status_code=204)
    async def cancel_replacement(body: ReplacementID, request: Request, user=Depends(current_user)):
        async with identity_engine(request).begin() as connection:
            _, session = await lock_current_identity(connection, user)
            attempt = (await connection.execute(select(im.replacements).where(im.replacements.c.id == body.replacement_id,
                im.replacements.c.user_id == user["id"], im.replacements.c.session_id == session["id"])
                .with_for_update())).mappings().first()
            if not attempt:
                raise HTTPException(404, "mfa_replacement_not_found")
            if attempt["state"] == "pending":
                await cancel_replacements(connection, user["id"], session_id=session["id"])
                await audit(connection, "mfa.replacement_cancelled", user["id"])

    return routes
