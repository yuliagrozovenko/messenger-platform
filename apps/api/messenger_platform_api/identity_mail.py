"""Encrypted identity outbox and explicit local/SMTPS transports.

No SMTP configuration is accepted from an API request. Transport classes know
nothing about database roles and can also serve separately scoped outboxes.
"""
import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from email.headerregistry import Address
from email.message import EmailMessage
import json
import os
from pathlib import Path
import random
import re
import smtplib
import socket
import ssl
import time
from uuid import UUID, uuid4

from sqlalchemy import and_, func, insert, or_, select, update
from sqlalchemy.exc import DBAPIError

from . import identity_models as im, models as m
from .security import decrypt_secret, encrypt_secret, utcnow

MAX_ATTEMPTS = 6
CLAIM_SECONDS = 120


class MailDeliveryError(Exception):
    """Safe fixed code only; never carry SMTP text, credentials, or recipients."""
    def __init__(self, code, *, retryable=True, uncertain=False):
        super().__init__(code)
        self.code, self.retryable, self.uncertain = code, retryable, uncertain


def encrypt_mail_payload(payload, context, key):
    raw = json.dumps({"context": context, "payload": payload}, sort_keys=True, separators=(",", ":"))
    if len(raw.encode()) > 16384:
        raise ValueError("identity_mail_payload_invalid")
    return encrypt_secret(raw, key)


def decrypt_mail_payload(ciphertext, context, key):
    try:
        raw = decrypt_secret(ciphertext, key)
        if len(raw.encode()) > 16384:
            raise ValueError
        envelope = json.loads(raw)
        if envelope["context"] != context or not isinstance(envelope["payload"], dict):
            raise ValueError
        return envelope["payload"]
    except Exception:
        raise MailDeliveryError("identity_mail_payload_invalid", retryable=False) from None


def mail_context(row):
    return {"mail_id": str(row["id"]), "user_id": str(row["user_id"]), "purpose": row["purpose"],
        "token_id": str(row["token_id"]) if row["token_id"] else None,
        "notification_id": str(row["notification_id"]) if row["notification_id"] else None}


def require_identity_mail(settings):
    if not settings.encryption_key:
        raise MailDeliveryError("identity_encryption_not_configured", retryable=False)
    if settings.identity_mail_transport == "local":
        if settings.environment not in ("development", "test") or not settings.development_mail_dir:
            raise MailDeliveryError("email_delivery_not_configured", retryable=False)
    elif settings.identity_mail_transport != "smtp" or not settings.allow_smtp_identity_email:
        raise MailDeliveryError("email_delivery_not_configured", retryable=False)


async def enqueue_token(connection, settings, recipient, purpose, supplied):
    require_identity_mail(settings)
    token_id = UUID(hex=supplied.split(".", 1)[0])
    token = (await connection.execute(select(im.tokens).where(im.tokens.c.id == token_id,
        im.tokens.c.purpose == purpose))).mappings().one()
    row = {"id": uuid4(), "user_id": token["user_id"], "purpose": purpose,
        "token_id": token_id, "notification_id": None, "expires_at": token["expires_at"]}
    payload = {"recipient": recipient, "purpose": purpose, "token": supplied,
        "expires_at": token["expires_at"].isoformat()}
    await connection.execute(insert(im.email_outbox).values(**row,
        payload_ciphertext=encrypt_mail_payload(payload, mail_context(row), settings.encryption_key)))
    return token["user_id"]


async def enqueue_notification(connection, settings, notification):
    recipient = await connection.scalar(select(m.users.c.email).where(m.users.c.id == notification["user_id"]))
    row = {"id": notification["id"], "user_id": notification["user_id"], "purpose": "security_notification",
        "token_id": None, "notification_id": notification["id"],
        "expires_at": notification["created_at"] + timedelta(days=7)}
    payload = {"recipient": recipient, "purpose": "security_notification", "event": notification["event"],
        "occurred_at": notification["created_at"].isoformat(), "notification_id": str(notification["id"])}
    await connection.execute(insert(im.email_outbox).values(**row,
        payload_ciphertext=encrypt_mail_payload(payload, mail_context(row), settings.encryption_key)))


async def adopt_pending_notifications(engine, settings, user_id=None):
    """Forward-compatible bridge for pre-0011 non-secret security intents."""
    async with engine.begin() as connection:
        query = select(im.notifications).where(im.notifications.c.local_delivered_at.is_(None),
            ~select(im.email_outbox.c.id).where(im.email_outbox.c.notification_id == im.notifications.c.id).exists())
        if user_id is not None:
            query = query.where(im.notifications.c.user_id == user_id)
        rows = (await connection.execute(query.limit(20).with_for_update(skip_locked=True))).mappings().all()
        for row in rows:
            await enqueue_notification(connection, settings, row)


class LocalMailTransport:
    def __init__(self, folder, environment):
        if environment not in ("development", "test") or not folder:
            raise MailDeliveryError("local_mail_not_allowed", retryable=False)
        self.folder = Path(folder).resolve()

    async def send(self, mail_id, payload):
        # Atomic link publishes a fully fsynced file without replacing a prior
        # delivery. Repeated attempts for the same mail ID are locally idempotent.
        identifier = str(UUID(str(mail_id)))
        filename = f"security-{identifier}.json" if payload["purpose"] == "security_notification" else f"{identifier}.json"
        body = {**payload, "synthetic_delivery": True}
        raw = json.dumps(body, sort_keys=True).encode("utf-8")
        if len(raw) > 16384:
            raise MailDeliveryError("identity_mail_payload_invalid", retryable=False)
        target, temporary = self.folder / filename, self.folder / f".{identifier}.{uuid4().hex}.tmp"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with temporary.open("xb") as file:
                temporary.chmod(0o600)
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                with target.open("rb") as file:
                    existing = file.read(16385)
                if len(existing) > 16384 or json.loads(existing) != body:
                    raise MailDeliveryError("local_mail_file_conflict", retryable=False) from None
        except MailDeliveryError:
            raise
        except (OSError, ValueError):
            raise MailDeliveryError("local_mail_unavailable") from None
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


@dataclass(frozen=True)
class SMTPConfig:
    host: str
    mail_from: str
    port: int = 465
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    timeout_seconds: float = 20
    ca_file: str | None = None

    @classmethod
    def from_env(cls):
        return cls(host=os.getenv("IDENTITY_SMTP_HOST", ""), mail_from=os.getenv("IDENTITY_SMTP_FROM", ""),
            port=int(os.getenv("IDENTITY_SMTP_PORT", "465")), username=os.getenv("IDENTITY_SMTP_USERNAME", ""),
            password=os.getenv("IDENTITY_SMTP_PASSWORD", ""),
            timeout_seconds=float(os.getenv("IDENTITY_SMTP_TIMEOUT_SECONDS", "20")),
            ca_file=os.getenv("IDENTITY_SMTP_CA_FILE") or None)


class _DeadlineSMTP(smtplib.SMTP_SSL):
    def __init__(self, *args, budget, **kwargs):
        self.deadline, self.data_started = time.monotonic() + budget, False
        super().__init__(*args, timeout=budget, **kwargs)

    def budget(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("smtp_deadline")
        if self.sock:
            self.sock.settimeout(remaining)
        return remaining

    def _get_socket(self, host, port, timeout):
        # Python's system resolver is not cancelable. Check the same deadline
        # after it returns, then bound *all* addresses and TLS by the remaining
        # budget rather than granting each address another full timeout.
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        last_error = None
        for family, kind, protocol, _, address in addresses:
            connection = socket.socket(family, kind, protocol)
            try:
                connection.settimeout(self.budget())
                connection.connect(address)
                connection.settimeout(self.budget())
                return self.context.wrap_socket(connection, server_hostname=self._host)
            except OSError as exc:
                connection.close()
                last_error = exc
        if last_error:
            raise last_error
        raise OSError("smtp_address_unavailable")

    def getreply(self):
        # Checking once before file.readline is insufficient: a peer could drip
        # continuation lines indefinitely while each socket read stays timely.
        # Replies are small; bound bytes/lines and check the absolute deadline
        # before every read, including a partial line.
        responses, total, response_code = [], 0, None
        for _ in range(32):
            line = bytearray()
            while len(line) <= 2048:
                self.budget()
                chunk = self.sock.recv(1)
                if not chunk:
                    raise smtplib.SMTPServerDisconnected("smtp_peer_closed")
                line.extend(chunk)
                total += 1
                if total > 16384:
                    raise smtplib.SMTPServerDisconnected("smtp_reply_limit")
                if chunk == b"\n":
                    break
            else:
                raise smtplib.SMTPServerDisconnected("smtp_reply_limit")
            if len(line) < 4 or not line[:3].isdigit() or line[3:4] not in (b" ", b"-"):
                raise smtplib.SMTPServerDisconnected("smtp_reply_invalid")
            code = int(line[:3])
            if response_code is not None and code != response_code:
                raise smtplib.SMTPServerDisconnected("smtp_reply_invalid")
            response_code = code
            responses.append(bytes(line[4:]).strip())
            if line[3:4] == b" ":
                return code, b"\n".join(responses)
        raise smtplib.SMTPServerDisconnected("smtp_reply_limit")

    def send(self, data):
        self.budget()
        return super().send(data)

    def data(self, msg):
        self.putcmd("data")
        code, reply = self.getreply()
        if code != 354:
            raise smtplib.SMTPDataError(code, reply)
        if isinstance(msg, str):
            msg = re.sub(r"\r\n|\n|\r", "\r\n", msg).encode("ascii")
        wire = re.sub(br"(?m)^\.", b"..", msg)
        if not wire.endswith(b"\r\n"):
            wire += b"\r\n"
        wire += b".\r\n"
        if len(wire) > 65536:
            raise ValueError("smtp_message_limit")
        # Set immediately before the first byte of message data can leave.
        # A refused DATA command itself cannot have accepted a message.
        self.data_started = True
        self.send(wire)
        return self.getreply()


class SMTPMailTransport:
    """Operator-configured implicit TLS only; disabled unless explicitly enabled."""
    def __init__(self, config, *, enabled=False, ssl_context=None):
        if not enabled:
            raise MailDeliveryError("smtp_disabled", retryable=False)
        try:
            if (not re.fullmatch(r"[A-Za-z0-9.-]+", config.host) or not 1 <= config.port <= 65535
                    or not 0 < config.timeout_seconds <= 30 or bool(config.username) != bool(config.password)
                    or len(config.username) > 1024 or len(config.password) > 1024):
                raise ValueError
            sender = Address(addr_spec=config.mail_from)
            if not sender.username or not sender.domain or not config.mail_from.isascii():
                raise ValueError
            context = ssl_context or ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            if ssl_context is None:
                context.load_default_certs()
                if config.ca_file:
                    context.load_verify_locations(cafile=config.ca_file)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
            if (not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED
                    or context.keylog_filename or context.minimum_version < ssl.TLSVersion.TLSv1_2):
                raise ValueError
        except (OSError, ValueError, ssl.SSLError):
            raise MailDeliveryError("smtp_configuration_invalid", retryable=False) from None
        self.config, self.context = config, context

    async def send(self, mail_id, payload):
        # One awaited thread per worker turn. Do not cancel just the awaiting
        # coroutine on a timeout and then start overlapping SMTP threads.
        task = asyncio.create_task(asyncio.to_thread(self._send, mail_id, payload))
        cancelled = False
        while True:
            try:
                await asyncio.shield(task)
                break
            except asyncio.CancelledError:
                cancelled = True
                if task.cancelled():
                    break
                # Assignment changes/shutdown may cancel more than once. Keep
                # the caller's concurrency slot until the physical SMTP thread
                # finishes, including after a repeated cancellation.
            except BaseException:
                if cancelled:
                    raise asyncio.CancelledError from None
                raise
        if cancelled:
            raise asyncio.CancelledError

    def _send(self, mail_id, payload):
        client = None
        try:
            config = self.config
            purpose = payload["purpose"]
            subject = {"verify_email": "Verify your email", "reset_password": "Password reset",
                "security_notification": "Account security notification", "workspace_invitation": "Workspace invitation",
                "inbox_follow_mail": "New messages in Inbox"}[purpose]
            if purpose == "inbox_follow_mail" and payload["locale"] == "ru":
                subject = "Новые сообщения в Inbox"
            message = EmailMessage()
            message["From"], message["To"], message["Subject"] = config.mail_from, payload["recipient"], subject
            message["Message-ID"] = f"<{UUID(str(mail_id))}@{Address(addr_spec=config.mail_from).domain}>"
            if purpose == "security_notification":
                body = f"Security event: {payload['event']}\nTime: {payload['occurred_at']}\nIf this was not you, secure your account."
            elif purpose == "inbox_follow_mail":
                summary = ("Есть новые непросмотренные сообщения в диалогах по подписке."
                           if payload["locale"] == "ru" else "Followed conversations have new unseen messages.")
                body = f"{summary}\n\n{payload['inbox_url']}"
            else:
                body = f"{subject}\nPaste this code into Messenger Platform:\n{payload['token']}\nExpires: {payload.get('expires_at', 'see account screen')}"
            message.set_content(body)
            client = _DeadlineSMTP(config.host, config.port, local_hostname="messenger-platform.invalid",
                context=self.context, budget=config.timeout_seconds)
            client.set_debuglevel(0)
            if config.username:
                client.login(config.username, config.password)
            client.send_message(message, from_addr=config.mail_from, to_addrs=[payload["recipient"]])
            # A failed QUIT after DATA acceptance must not turn acceptance into
            # a retry. Closing the TLS connection is sufficient here.
        except smtplib.SMTPRecipientsRefused as exc:
            retryable = any(400 <= value[0] < 500 for value in exc.recipients.values())
            raise MailDeliveryError("smtp_recipient_rejected", retryable=retryable) from None
        except smtplib.SMTPResponseException as exc:
            raise MailDeliveryError("smtp_request_rejected", retryable=400 <= exc.smtp_code < 500) from None
        except (ssl.SSLCertVerificationError, smtplib.SMTPNotSupportedError, ValueError, KeyError):
            raise MailDeliveryError("smtp_configuration_invalid", retryable=False) from None
        except (OSError, smtplib.SMTPException):
            raise MailDeliveryError("smtp_transport_error", uncertain=bool(client and client.data_started)) from None
        finally:
            if client is not None:
                try:
                    client.close()
                except OSError:
                    pass


def build_transport(settings):
    require_identity_mail(settings)
    if settings.identity_mail_transport == "local":
        return LocalMailTransport(settings.development_mail_dir, settings.environment)
    try:
        config = SMTPConfig.from_env()
    except ValueError:
        raise MailDeliveryError("smtp_configuration_invalid", retryable=False) from None
    return SMTPMailTransport(config, enabled=settings.allow_smtp_identity_email)


async def actionable(connection, row, now):
    if row["expires_at"] <= now:
        return False
    if row["token_id"]:
        token = (await connection.execute(select(im.tokens).where(im.tokens.c.id == row["token_id"],
            im.tokens.c.user_id == row["user_id"], im.tokens.c.purpose == row["purpose"]))).mappings().first()
        return bool(token and token["used_at"] is None and token["expires_at"] > now)
    return True


def terminal(state, error=None):
    return dict(state=state, last_error=error, finished_at=utcnow(), payload_ciphertext=None,
        attempt_token=None, claim_expires_at=None)


class IdentityMailDispatcher:
    def __init__(self, engine, settings, transport):
        self.engine, self.settings, self.transport = engine, settings, transport

    async def claim(self, *, user_id=None):
        async with self.engine.begin() as connection:
            # PostgreSQL also supplies next_attempt_at defaults. On Windows its
            # wall clock can be a few milliseconds ahead of Python datetime;
            # compare due times in the same clock domain for immediate flush.
            now = await connection.scalar(select(func.clock_timestamp()))
            query = select(im.email_outbox).where(or_(and_(im.email_outbox.c.state == "pending",
                im.email_outbox.c.next_attempt_at <= now), and_(im.email_outbox.c.state == "delivering",
                im.email_outbox.c.claim_expires_at <= now)))
            if user_id is not None:
                query = query.where(im.email_outbox.c.user_id == user_id)
            row = (await connection.execute(query.order_by(im.email_outbox.c.created_at, im.email_outbox.c.id)
                .with_for_update(skip_locked=True).limit(1))).mappings().first()
            if not row:
                return None
            if not await actionable(connection, row, now):
                await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == row["id"])
                    .values(**terminal("expired", "identity_token_inactive_or_expired")))
                return {"terminal": True}
            if row["attempts"] >= MAX_ATTEMPTS:
                await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == row["id"])
                    .values(**terminal("dead_letter", "identity_mail_retry_budget_exhausted")))
                return {"terminal": True}
            attempt = uuid4()
            await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == row["id"])
                .values(state="delivering", attempts=row["attempts"]+1, attempt_token=attempt,
                    claim_expires_at=now+timedelta(seconds=CLAIM_SECONDS)))
            return {"id": row["id"], "attempt_token": attempt}

    async def _active(self, connection, claim):
        row = (await connection.execute(select(im.email_outbox).where(im.email_outbox.c.id == claim["id"])
            .with_for_update())).mappings().first()
        now = await connection.scalar(select(func.clock_timestamp()))
        if (not row or row["state"] != "delivering" or row["attempt_token"] != claim["attempt_token"]
                or row["claim_expires_at"] <= now):
            return None
        return row

    async def send_claim(self, claim):
        if claim.get("terminal"):
            return
        # Recheck after claim commit and immediately before transport I/O. A
        # consumed/superseded token or stale worker claim is never dispatched.
        async with self.engine.begin() as connection:
            row = await self._active(connection, claim)
            if not row:
                return
            if not await actionable(connection, row, await connection.scalar(select(func.clock_timestamp()))):
                await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == row["id"])
                    .values(**terminal("expired", "identity_token_inactive_or_expired")))
                return
            row = dict(row)
        error = None
        try:
            payload = decrypt_mail_payload(row["payload_ciphertext"], mail_context(row), self.settings.encryption_key)
            await self.transport.send(row["id"], payload)
        except MailDeliveryError as exc:
            error = exc
        except Exception:
            error = MailDeliveryError("identity_mail_configuration_error", retryable=False)
        await self.finish(claim, error)

    async def finish(self, claim, error=None):
        async with self.engine.begin() as connection:
            active = await self._active(connection, claim)
            if not active:
                return
            if not await actionable(connection, active, await connection.scalar(select(func.clock_timestamp()))):
                values = terminal("expired", "identity_token_inactive_or_expired")
            elif error is None:
                values = terminal("delivered")
                if active["notification_id"] and isinstance(self.transport, LocalMailTransport):
                    await connection.execute(update(im.notifications).where(im.notifications.c.id == active["notification_id"])
                        .values(local_delivered_at=utcnow()))
            elif not error.retryable or active["attempts"] >= MAX_ATTEMPTS:
                values = terminal("dead_letter", error.code)
            else:
                delay = min(300, 2**active["attempts"]) + random.uniform(0, 1)
                values = dict(state="pending", next_attempt_at=utcnow()+timedelta(seconds=delay),
                    attempt_token=None, claim_expires_at=None,
                    last_error="smtp_outcome_uncertain" if error.uncertain else error.code)
            await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == active["id"]).values(**values))

    async def deliver_one(self, *, user_id=None):
        claim = await self.claim(user_id=user_id)
        if claim is None:
            return False
        await self.send_claim(claim)
        return True


async def deliver_one(engine, settings, transport, *, user_id=None):
    return await IdentityMailDispatcher(engine, settings, transport).deliver_one(user_id=user_id)


async def flush_local(engine, settings, user_id):
    """API fast path never opens SMTP; dedicated worker handles retries/configured SMTP."""
    if settings.identity_mail_transport != "local":
        return
    try:
        transport = build_transport(settings)
        await adopt_pending_notifications(engine, settings, user_id)
        for _ in range(20):
            if not await deliver_one(engine, settings, transport, user_id=user_id):
                break
    except (MailDeliveryError, OSError, DBAPIError):
        # Token/action/outbox already committed. A local delivery outage cannot
        # turn the committed identity operation into an error acknowledgement.
        return
