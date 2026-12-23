import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import settings

logger = logging.getLogger("uvicorn.error")

# How often in a row the mail server could not be used. A refused address does not count.
failures_in_a_row = 0


def _send(message: EmailMessage) -> None:
    assert settings.smtp_host
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password or "")
        smtp.send_message(message)


async def send_email(to: str, subject: str, body: str) -> bool:
    global failures_in_a_row
    if not settings.smtp_host:
        logger.info("Development email to %s: %s\n%s", to, subject, body)
        return True
    message = EmailMessage()
    message["From"] = settings.mail_from
    message["To"] = to
    # A line break in a header is refused, and names typed by people can contain one.
    message["Subject"] = " ".join(subject.split())
    message.set_content(body)
    try:
        await asyncio.to_thread(_send, message)
    except smtplib.SMTPRecipientsRefused:
        failures_in_a_row = 0
        logger.warning("The mail server refused an address")
        return False
    except (OSError, ValueError, smtplib.SMTPException):
        failures_in_a_row += 1
        # The subject can name a child, so it stays out of the log.
        logger.exception("Could not send an email")
        return False
    failures_in_a_row = 0
    return True


async def send_invite(to: str, place: str, token: str) -> bool:
    # The token is in the fragment so it never reaches server logs or a Referer header.
    return await send_email(
        to,
        f"Your invitation to {place}",
        f"You have been invited to {place} on EduSmart AI.\n\n"
        f"Accept the invitation: {settings.app_url}/accept-invite#{token}\n\n"
        f"The link works once and expires in {settings.invite_days} days.",
    )


async def send_password_reset(to: str, token: str) -> bool:
    return await send_email(
        to,
        "Reset your EduSmart AI password",
        f"Reset your password: {settings.app_url}/reset-password#{token}\n\n"
        f"The link works once and expires in {settings.reset_minutes} minutes. "
        "If you did not ask for this, ignore this email.",
    )
