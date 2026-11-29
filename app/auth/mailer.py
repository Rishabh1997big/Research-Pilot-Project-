"""Account emails (verification, password reset, notices).

With SMTP_HOST set, mail is sent through that server (STARTTLS on SMTP_PORT, usually 587, with SMTP_USER and
SMTP_PASSWORD). Without it, every mail is saved as a .eml file in MAIL_OUTBOX (default data/outbox): the local test
mailbox. Open a file in any mail program or text editor; the server log names the file, never the link itself.

A failing send never fails the request that caused it (fail soft): it is logged and the person can ask again.
"""

from __future__ import annotations

import logging
import re
import smtplib
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

from app.config import Settings

logger = logging.getLogger(__name__)
_SAFE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class Mail:
    to: str
    subject: str
    text: str


class Mailer:
    """Sends through SMTP when configured, otherwise writes to the outbox folder. `sent` keeps the last mails."""

    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg
        self.sent: list[Mail] = []
        self._lock = threading.Lock()

    def send(self, to: str, subject: str, text: str) -> bool:
        mail = Mail(to=to, subject=subject, text=text)
        with self._lock:
            self.sent = [*self.sent[-49:], mail]
        try:
            if self.cfg.smtp_host.strip():
                self._smtp(mail)
            else:
                path = self._outbox(mail)
                logger.info("Account email to the test mailbox: %s", path)
            return True
        except Exception:
            logger.exception("Could not send the account email %r", subject)
            return False

    def _message(self, mail: Mail, readable: bool = False) -> EmailMessage:
        message = EmailMessage()
        message["From"] = self.cfg.mail_from
        message["To"] = mail.to
        message["Subject"] = mail.subject
        # the test mailbox keeps the text as it is, so its links can be read and clicked in any editor
        message.set_content(mail.text, cte="8bit") if readable else message.set_content(mail.text)
        return message

    def _smtp(self, mail: Mail) -> None:
        with smtplib.SMTP(self.cfg.smtp_host.strip(), self.cfg.smtp_port, timeout=15) as server:
            server.starttls()
            if self.cfg.smtp_user.strip():
                server.login(self.cfg.smtp_user.strip(), self.cfg.smtp_password)
            server.send_message(self._message(mail))

    def _outbox(self, mail: Mail) -> Path:
        folder = Path(self.cfg.mail_outbox)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        to, subject = _SAFE.sub("-", mail.to.lower())[:40], _SAFE.sub("-", mail.subject.lower())[:40]
        path = folder / f"{stamp}-{to}-{subject}.eml"
        path.write_bytes(bytes(self._message(mail, readable=True)))
        return path
