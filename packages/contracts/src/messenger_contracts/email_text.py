"""Bounded RFC 5322 plain-text messages for the synthetic Email channel."""
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

MAX_EMAIL_BYTES = 65536
MAX_SUBJECT = 200
_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_LOCAL = re.compile(rf"{_ATOM}(?:\.{_ATOM})*", flags=re.ASCII)
_DOMAIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
_EXAMPLE_DOMAINS = {"example.com", "example.net", "example.org"}


class EmailContractError(ValueError):
    """Fixed error codes exclude address and message data."""


@dataclass(frozen=True)
class EmailText:
    sender: str
    mailbox: str
    message_id: str
    reply_to: str | None
    subject: str
    occurred_at: datetime
    text: str


def _address(value):
    local, separator, domain = value.rpartition("@")
    domain = domain.lower()
    if (not separator or len(local) > 64 or len(value) > 254 or not _LOCAL.fullmatch(local)
            or not _DOMAIN.fullmatch(domain)
            or not (domain in _EXAMPLE_DOMAINS or domain.endswith((".test", ".example")))):
        raise EmailContractError("invalid_email_address")
    return f"{local}@{domain}"


def _message_id(value):
    if not value.startswith("<") or not value.endswith(">") or len(value) > 250:
        raise EmailContractError("invalid_email_message_id")
    try:
        return "<" + _address(value[1:-1]) + ">"
    except EmailContractError:
        raise EmailContractError("invalid_email_message_id") from None


def thread_destination(sender, message_id):
    return f"email:{_address(sender)}:{_message_id(message_id)}"


def thread_parts(value):
    parts = value.split(":")
    if len(parts) != 3 or parts[0] != "email" or thread_destination(*parts[1:]) != value:
        raise EmailContractError("invalid_email_destination")
    return parts[1], parts[2]


def _header(message, name, *, required=False):
    items = message.get_all(name, [])
    if len(items) > 1 or (not items and required) or (items and items[0].defects):
        raise EmailContractError("invalid_email_headers")
    return items[0] if items else None


def _mailbox(message, name):
    header = _header(message, name, required=True)
    if len(header.addresses) != 1 or any(group.display_name is not None for group in header.groups):
        raise EmailContractError("invalid_email_address")
    address = header.addresses[0]
    return _address(f"{address.username}@{address.domain}")


def plain_text(value):
    value = value.replace("\r\n", "\n").rstrip("\n")
    if len(value) > 4000 or not value.strip() or any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise EmailContractError("invalid_email_text")
    return value


def read_email(raw):
    if not 0 < len(raw) <= MAX_EMAIL_BYTES:
        raise EmailContractError("invalid_email_size")
    try:
        message = BytesParser(policy=policy.default).parsebytes(raw)
        for header in ("Content-Type", "Content-Transfer-Encoding", "Content-Disposition", "MIME-Version"):
            _header(message, header)
        if (message.is_multipart() or message.get_content_type() != "text/plain"
                or message.get_content_disposition() not in {None, "inline"} or message.get_filename() is not None):
            raise EmailContractError("email_plain_text_required")
        payload = message.get_payload(decode=True)
        transfer = str(_header(message, "Content-Transfer-Encoding") or "7bit").strip().lower()
        if message.defects or payload is None or transfer not in {"7bit", "8bit", "base64", "quoted-printable"}:
            raise EmailContractError("invalid_email_message")
        charset = (message.get_content_charset() or "ascii").lower()
        if charset not in {"ascii", "us-ascii", "utf-8", "iso-8859-1", "windows-1252"}:
            raise EmailContractError("invalid_email_text")
        subject = str(_header(message, "Subject") or "").strip()
        if len(subject) > MAX_SUBJECT or any(ord(char) < 32 or ord(char) == 127 for char in subject):
            raise EmailContractError("invalid_email_subject")
        dates = _header(message, "Date", required=True).datetime
        if dates is None or dates.tzinfo is None:
            raise EmailContractError("invalid_email_date")
        reply = _header(message, "In-Reply-To")
        return EmailText(_mailbox(message, "From"), _mailbox(message, "To"),
            _message_id(str(_header(message, "Message-ID", required=True))),
            _message_id(str(reply).strip()) if reply is not None else None, subject,
            dates.astimezone(timezone.utc), plain_text(payload.decode(charset, errors="strict")))
    except EmailContractError:
        raise
    except (AttributeError, LookupError, ValueError, OverflowError, TypeError, RecursionError):
        raise EmailContractError("invalid_email_message") from None


def encode_reply(*, mailbox, recipient, message_id, parent, subject, text, occurred_at):
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = _address(mailbox)
    message["To"] = _address(recipient)
    message["Message-ID"] = _message_id(message_id)
    message["In-Reply-To"] = _message_id(parent)
    message["Date"] = occurred_at
    if subject:
        reply_subject = subject if subject.casefold().startswith("re:") else f"Re: {subject}"
        message["Subject"] = reply_subject[:MAX_SUBJECT]
    message.set_content(plain_text(text), charset="utf-8", cte="quoted-printable")
    return message.as_bytes()
