"""Unified branded email service for ShefaGuide AI.

All outgoing platform emails share one bank-grade visual identity: a centered
high-resolution logo, clean bilingual (Arabic/English) structure, a ``Reply-To``
header and a polite support footer.

Transport reuses the existing Mailjet HTTP API with an SMTP fallback (and local
logging when neither is configured), mirroring ``app.api.auth`` so the password
reset OTP flow keeps working exactly as before.

Nothing here stores PHI beyond what a caller explicitly passes in; senders are
best-effort and never raise, so a delivery failure cannot break a request.
"""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage

import httpx

from app.core.config import settings

logger = logging.getLogger("shefaguide.email")

LOGO_URL: str = "https://shefa-guide-ai.vercel.app/email-logo.png"
SUPPORT_EMAIL: str = "shefaguide.ai@gmail.com"
DEFAULT_SENDER_NAME: str = "ShefaGuide AI"
DEFAULT_SENDER_EMAIL: str = "shefaguide.ai@gmail.com"

_SUPPORT_FOOTER_AR: str = (
    "إذا لم تطلب هذا الرمز، يمكنك تجاهل هذه الرسالة بأمان. "
    f"للدعم: {SUPPORT_EMAIL}"
)
_SUPPORT_FOOTER_EN: str = (
    "If you did not request this code, you can safely ignore this email. "
    f"Support: {SUPPORT_EMAIL}"
)
_GENERIC_FOOTER_EN: str = (
    "You are receiving this email because you have a ShefaGuide AI account. "
    f"Support: {SUPPORT_EMAIL}"
)


def _resolve_sender() -> str:
    return (
        (settings.SMTP_FROM or os.getenv("SMTP_FROM", "")).strip()
        or DEFAULT_SENDER_EMAIL
    )


def _wrap_body(heading: str, inner_html: str, *, footer_html: str) -> str:
    """Wrap inner content in the shared branded card layout (RTL)."""
    return f"""
        <div dir="rtl" style="font-family: Arial, sans-serif; max-width: 520px; margin: 0 auto; padding: 20px; border: 1px solid #e2e8f0; border-radius: 12px;">
          <img src="{LOGO_URL}" alt="ShefaGuide AI" width="68" height="68" style="display:block; margin:0 auto 12px auto; border-radius:14px;" />
          <h2 style="color: #0D9488; margin-top: 0;">{heading}</h2>
          {inner_html}
          <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 16px 0;" />
          <p style="color: #64748b; font-size: 12px; margin: 0;">{_SUPPORT_FOOTER_AR}</p>
          <p dir="ltr" style="color: #64748b; font-size: 12px; margin: 6px 0 0 0;">{footer_html}</p>
        </div>
        """


def _otp_inner_html(otp: str, expire_minutes: int) -> str:
    return f"""
          <p style="color: #334155; font-size: 15px;">استخدم رمز التحقق التالي لإتمام العملية:</p>
          <div style="background: #f0fdfa; border: 1px dashed #0D9488; border-radius: 10px; padding: 14px; text-align: center; font-size: 28px; font-weight: bold; letter-spacing: 6px; color: #0f172a; direction: ltr;">
            {otp}
          </div>
          <p style="color: #64748b; font-size: 13px; margin-top: 14px;">الرمز صالح لمدة {expire_minutes} دقائق فقط.</p>
          <p dir="ltr" style="color: #475569; font-size: 13px;">Your verification code is <strong>{otp}</strong> (valid for {expire_minutes} minutes).</p>
        """


def build_verification_email(otp: str, expire_minutes: int) -> tuple[str, str, str]:
    """Build (subject, text_body, html_body) for the account email verification OTP."""
    subject = "ShefaGuide AI — رمز تأكيد تفعيل الحساب"
    text_body = (
        f"مرحباً،\n\n"
        f"رمز التحقق لتفعيل حسابك في شفاء جايد (ShefaGuide AI) هو: {otp}\n"
        f"هذا الرمز صالح لمدة {expire_minutes} دقائق فقط.\n\n"
        f"Hello,\n"
        f"Your ShefaGuide AI account verification code is: {otp}\n"
        f"This code expires in {expire_minutes} minutes.\n\n"
        f"{_SUPPORT_FOOTER_AR}\n"
        f"{_SUPPORT_FOOTER_EN}\n"
    )
    html_body = _wrap_body(
        "شفاء جايد AI — تأكيد تفعيل الحساب",
        _otp_inner_html(otp, expire_minutes),
        footer_html=_SUPPORT_FOOTER_EN,
    )
    return subject, text_body, html_body


def build_welcome_email() -> tuple[str, str, str]:
    """Build (subject, text_body, html_body) for the post-verification welcome email."""
    subject = "مرحباً بك في شفاء جايد AI — تم تفعيل حسابك بنجاح"
    inner_html = """
          <p style="color: #334155; font-size: 15px;">تم تفعيل حسابك بنجاح! يمكنك الآن الاستفادة من مساعد الفرز الطبي الأولي والإرشاد الصحي.</p>
          <ul style="color: #334155; font-size: 14px; line-height: 1.9;">
            <li>احصل على فرز أولي باللهجة المصرية ودرجة أولوية واضحة.</li>
            <li>اعرف التخصص الطبي المناسب وأقرب المستشفيات حسب موقعك.</li>
            <li>احفظ ملفك الطبي وسجلك الصحي عبر الأجهزة.</li>
          </ul>
          <p dir="ltr" style="color: #475569; font-size: 13px;">Your account is now active. You can start a preliminary medical triage, get guidance, and find the right specialty and nearby hospitals.</p>
          <p style="color: #64748b; font-size: 12px;">تنبيه: التوجيه أولي وإرشادي فقط ولا يغني عن استشارة الطبيب المختص.</p>
        """
    text_body = (
        "مرحباً بك في شفاء جايد AI — تم تفعيل حسابك بنجاح!\n\n"
        "يمكنك الآن الحصول على فرز طبي أولي باللهجة المصرية، ومعرفة التخصص المناسب "
        "وأقرب المستشفيات، وحفظ ملفك الطبي. تنبيه: التوجيه أولي ولا يغني عن استشارة الطبيب.\n\n"
        "Welcome to ShefaGuide AI — your account is now active.\n\n"
        f"{_GENERIC_FOOTER_EN}\n"
    )
    html_body = _wrap_body(
        "مرحباً بك في شفاء جايد AI",
        inner_html,
        footer_html=_GENERIC_FOOTER_EN,
    )
    return subject, text_body, html_body


def _format_follow_up(follow_up: dict[str, object] | None) -> str:
    if not isinstance(follow_up, dict):
        return ""
    parts: list[str] = []
    note = str(follow_up.get("note") or "").strip()
    when = str(follow_up.get("remind_at") or "").strip()
    if when:
        parts.append(f"موعد المتابعة: {when}")
    if note:
        parts.append(f"ملاحظة المتابعة: {note}")
    return " — ".join(parts)


def build_triage_summary_email(
    triage: dict[str, object], follow_up: dict[str, object] | None = None
) -> tuple[str, str, str]:
    """Build (subject, text_body, html_body) with a triage/guidance summary.

    The medical disclaimer is always retained so the email can never read as a diagnosis.
    """
    subject = "ShefaGuide AI — نسخة من تقرير الفرز والإرشاد الصحي"
    urgency = str(triage.get("urgency_level", "")).strip()
    specialty = str(triage.get("recommended_specialty") or "").strip()
    rationale = str(triage.get("rationale_ar") or "").strip()
    disclaimer = str(triage.get("disclaimer_ar") or "").strip()
    follow_up_line = _format_follow_up(follow_up)

    inner_rows = ""
    if specialty:
        inner_rows += (
            '<p style="color: #334155; font-size: 14px;"><strong>التخصص/التوجيه:</strong> '
            f"{specialty}</p>"
        )
    if rationale:
        inner_rows += (
            '<p style="color: #334155; font-size: 14px; line-height: 1.9;">'
            f"{rationale}</p>"
        )
    if follow_up_line:
        inner_rows += (
            '<div style="background: #f0fdfa; border: 1px dashed #0D9488; border-radius: 10px; '
            'padding: 12px; margin-top: 12px;">'
            f'<p style="color: #0f172a; font-size: 13px; margin: 0;">🔔 {follow_up_line}</p>'
            "</div>"
        )
    if disclaimer:
        inner_rows += (
            '<p style="color: #b45309; font-size: 12px; margin-top: 14px;">'
            f"{disclaimer}</p>"
        )
    inner_html = f"""
          <p style="color: #334155; font-size: 15px;">إليك نسخة من تقرير الفرز الأولي والإرشاد الصحي الخاص بك:</p>
          {inner_rows}
          <p dir="ltr" style="color: #475569; font-size: 13px; margin-top: 12px;">Here is a copy of your preliminary triage and guidance report. This is not a medical diagnosis.</p>
        """

    text_lines = [
        "مرحباً،",
        "",
        "إليك نسخة من تقرير الفرز الأولي والإرشاد الصحي:",
        f"درجة الأولوية: {urgency}" if urgency else "",
        f"التخصص/التوجيه: {specialty}" if specialty else "",
        rationale,
        follow_up_line,
        disclaimer,
        "",
        "Here is a copy of your preliminary triage report (not a medical diagnosis).",
        "",
        _GENERIC_FOOTER_EN,
    ]
    text_body = "\n".join(line for line in text_lines if line is not None)
    html_body = _wrap_body(
        "نسخة من تقرير الفرز والإرشاد الصحي",
        inner_html,
        footer_html=_GENERIC_FOOTER_EN,
    )
    return subject, text_body, html_body


# --------------------------------------------------------------------------- transport


def send_email(
    recipient_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    *,
    reply_to: str | None = None,
) -> None:
    """Send an email via Mailjet, falling back to SMTP or local logging. Never raises."""
    try:
        _send_email_sync(recipient_email, subject, text_body, html_body, reply_to=reply_to)
    except Exception as exc:  # noqa: BLE001 - delivery is best-effort
        logger.warning("Failed to send email: %s", type(exc).__name__)


def _send_email_sync(
    recipient_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    *,
    reply_to: str | None = None,
) -> None:
    mailjet_api_key = os.getenv("MAILJET_API_KEY", "").strip()
    mailjet_secret_key = os.getenv("MAILJET_SECRET_KEY", "").strip()
    sender_email = _resolve_sender()
    reply_to_email = (reply_to or sender_email).strip() or sender_email

    if mailjet_api_key and mailjet_secret_key:
        message: dict[str, object] = {
            "From": {"Email": sender_email, "Name": DEFAULT_SENDER_NAME},
            "Reply-To": reply_to_email,
            "To": [{"Email": recipient_email}],
            "Subject": subject,
            "TextPart": text_body,
            "HTMLPart": html_body,
        }
        response = httpx.post(
            "https://api.mailjet.com/v3.1/send",
            auth=(mailjet_api_key, mailjet_secret_key),
            json={"Messages": [message]},
            timeout=15.0,
        )
        response.raise_for_status()
        return

    smtp_host = (settings.SMTP_HOST or "").strip()
    smtp_user = (settings.SMTP_USER or "").strip()
    smtp_pass = (settings.SMTP_PASS or "").strip()
    smtp_from = (settings.SMTP_FROM or "").strip() or smtp_user
    smtp_port = int(settings.SMTP_PORT or 587)

    if not smtp_host or not smtp_user or not smtp_pass:
        logger.info(
            "SMTP credentials not configured; email to %s not sent (subject=%s).",
            recipient_email,
            subject,
        )
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_from
    msg["To"] = recipient_email
    msg["Reply-To"] = reply_to_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)


__all__ = [
    "LOGO_URL",
    "SUPPORT_EMAIL",
    "build_triage_summary_email",
    "build_verification_email",
    "build_welcome_email",
    "send_email",
]