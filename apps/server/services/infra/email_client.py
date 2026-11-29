"""
Email service using Resend API for verification codes and Pro renewal reminders.
"""
import asyncio
import os
from datetime import date
from html import escape

import resend
from email_validator import validate_email
from resend.exceptions import ValidationError

from config.branding import BRAND_NAME, SUPPORT_EMAIL
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)


class InvalidRecipientError(Exception):
    """The provider explicitly rejected the recipient, rather than the sender/configuration."""

# Initialize Resend with API key
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
RESEND_FROM_EMAIL = os.getenv("RESEND_FROM_EMAIL", "noreply@zenstory.ai")

if RESEND_API_KEY:
    resend.api_key = RESEND_API_KEY


def _resend_timeout_seconds() -> int:
    raw = os.getenv("RESEND_TIMEOUT_SECONDS", "").strip()
    try:
        value = int(raw) if raw else 8
    except ValueError:
        value = 8
    # Keep within 5-10s: long enough for Resend's API, short enough that a
    # stuck call fails registration fast instead of holding a worker thread.
    return min(10, max(5, value))


RESEND_TIMEOUT_SECONDS = _resend_timeout_seconds()

# The SDK's default requests client waits 30s. Replace it with the same
# client and a short timeout when this SDK version exposes the hook.
if hasattr(resend, "RequestsClient") and hasattr(resend, "default_http_client"):
    resend.default_http_client = resend.RequestsClient(timeout=RESEND_TIMEOUT_SECONDS)


EMAIL_PURPOSE_REGISTRATION = "registration"
EMAIL_PURPOSE_PASSWORD_RESET = "password_reset"

_EMAIL_CONTENT: dict[str, dict[str, dict[str, str]]] = {
    EMAIL_PURPOSE_REGISTRATION: {
        "en": {
            "title": "Verify Your Email",
            "greeting": "Hi there,",
            "instruction": f"Thanks for signing up for {BRAND_NAME}. Please enter the verification code below to complete your registration:",
            "warning": "This code will expire in {expiry} minutes. If you didn't request this code, you can safely ignore this email.",
            "support": f"Need help? Email {SUPPORT_EMAIL}.",
            "footer": f"© 2026 {BRAND_NAME}",
            "unsubscribe": f"You're receiving this email because you signed up for {BRAND_NAME}.",
        },
        "zh": {
            "title": "验证您的邮箱",
            "greeting": "您好，",
            "instruction": f"感谢您注册 {BRAND_NAME}。请输入下方的验证码完成注册流程：",
            "warning": "此验证码将在 {expiry} 分钟后过期。如果您没有请求此验证码，请忽略此邮件。",
            "support": f"需要帮助？发邮件给 {SUPPORT_EMAIL}。",
            "footer": f"© 2026 {BRAND_NAME}",
            "unsubscribe": f"您收到此邮件是因为您注册了 {BRAND_NAME} 账号。",
        },
    },
    EMAIL_PURPOSE_PASSWORD_RESET: {
        "en": {
            "title": f"Reset your {BRAND_NAME} password",
            "greeting": "Hi there,",
            "instruction": f"Someone asked to reset the password for this {BRAND_NAME} account. Enter this code on the reset page to set a new password:",
            "warning": "The code expires in {expiry} minutes and works once. If this wasn't you, just ignore this email. Your password stays the same.",
            "support": f"Need help? Email {SUPPORT_EMAIL}.",
            "footer": f"© 2026 {BRAND_NAME}",
            "unsubscribe": f"You're receiving this email because a password reset was requested for your {BRAND_NAME} account.",
        },
        "zh": {
            "title": f"重设你的 {BRAND_NAME} 密码",
            "greeting": "你好，",
            "instruction": f"有人申请重设这个 {BRAND_NAME} 账号的密码。在重设页面输入下面的验证码，就可以设置新密码：",
            "warning": "验证码 {expiry} 分钟内有效，只能用一次。如果不是你本人操作，忽略这封邮件即可，密码不会改变。",
            "support": f"需要帮助？发邮件给 {SUPPORT_EMAIL}。",
            "footer": f"© 2026 {BRAND_NAME}",
            "unsubscribe": f"你收到这封邮件，是因为有人为你的 {BRAND_NAME} 账号申请了重设密码。",
        },
    },
}


async def send_verification_email(
    email: str,
    code: str,
    expiry_minutes: int = 5,
    language: str = "zh",
    purpose: str = EMAIL_PURPOSE_REGISTRATION,
) -> bool:
    """
    Send a verification code email to the user.

    Args:
        email: Recipient email address
        code: 6-digit verification code (never logged)
        expiry_minutes: Expiry time in minutes (default: 5)
        language: Email language ('zh' or 'en', default: 'zh')
        purpose: 'registration' (default) or 'password_reset'; picks subject and body

    Returns:
        bool: True if successful, False otherwise
    """
    try:
        if not RESEND_API_KEY:
            log_with_context(
                logger,
                30,  # WARNING
                "Resend API key not configured",
            )
            return False

        # Purpose- and language-specific content
        content_by_language = _EMAIL_CONTENT.get(purpose, _EMAIL_CONTENT[EMAIL_PURPOSE_REGISTRATION])
        email_content = content_by_language["en" if language == "en" else "zh"]

        # Create HTML email content (minimal, clean design inspired by Linear/Notion)
        html_content = f"""
        <!DOCTYPE html>
        <html lang="{'en' if language == 'en' else 'zh-CN'}">
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>{email_content['title']}</title>
        </head>
        <body style="margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;background-color:#ffffff;color:#1a1a1a;line-height:1.6;">
            <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color:#ffffff;">
                <tr>
                    <td style="padding:48px 24px;">
                        <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="max-width:480px;margin:0 auto;">
                            <!-- Logo -->
                            <tr>
                                <td style="padding-bottom:40px;">
                                    <span style="font-size:20px;font-weight:600;color:#1a1a1a;letter-spacing:-0.3px;">{BRAND_NAME}</span>
                                </td>
                            </tr>

                            <!-- Greeting -->
                            <tr>
                                <td style="padding-bottom:24px;">
                                    <p style="margin:0;font-size:15px;color:#1a1a1a;">{email_content['greeting']}</p>
                                </td>
                            </tr>

                            <!-- Instruction -->
                            <tr>
                                <td style="padding-bottom:32px;">
                                    <p style="margin:0;font-size:15px;color:#666666;line-height:1.7;">{email_content['instruction']}</p>
                                </td>
                            </tr>

                            <!-- Verification Code -->
                            <tr>
                                <td style="padding-bottom:32px;">
                                    <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%">
                                        <tr>
                                            <td style="background-color:#f7f7f8;border-radius:12px;padding:28px 24px;text-align:center;">
                                                <span style="font-family:'SF Mono',Monaco,Consolas,monospace;font-size:32px;font-weight:600;letter-spacing:8px;color:#1a1a1a;">{code}</span>
                                            </td>
                                        </tr>
                                    </table>
                                </td>
                            </tr>

                            <!-- Warning -->
                            <tr>
                                <td style="padding-bottom:40px;">
                                    <p style="margin:0;font-size:14px;color:#999999;line-height:1.6;">{email_content['warning'].format(expiry=expiry_minutes)}</p>
                                </td>
                            </tr>

                            <!-- Divider -->
                            <tr>
                                <td style="padding-bottom:24px;">
                                    <div style="height:1px;background-color:#eeeeee;"></div>
                                </td>
                            </tr>

                            <!-- Footer -->
                            <tr>
                                <td>
                                    <p style="margin:0 0 8px 0;font-size:13px;color:#999999;">{email_content['footer']}</p>
                                    <p style="margin:0;font-size:12px;color:#cccccc;">{email_content['unsubscribe']}</p>
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>
            </table>
        </body>
        </html>
        """

        # Send email using Resend
        params = {
            "from": f"{BRAND_NAME} <{RESEND_FROM_EMAIL}>",
            "reply_to": SUPPORT_EMAIL,
            "to": [validate_email(email, check_deliverability=False).ascii_email or email],
            "subject": email_content['title'],
            "html": html_content,
        }

        # The SDK call is blocking HTTP; run it in a worker thread.
        r = await asyncio.to_thread(resend.Emails.send, params)  # type: ignore[arg-type]

        if r.get("id"):
            log_with_context(
                logger,
                20,  # INFO
                "Verification email sent successfully",
                email=email,
                language=language,
                purpose=purpose,
            )
            return True
        else:
            log_with_context(
                logger,
                40,  # ERROR
                "Failed to send verification email",
                email=email,
                language=language,
                purpose=purpose,
                error=str(r),  # type: ignore[attr-defined]
            )
            return False

    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error sending verification email",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        if (
            isinstance(e, ValidationError)
            and purpose == EMAIL_PURPOSE_REGISTRATION
            and str(e.code) in {"400", "422"}
            and e.error_type == "validation_error"
            and e.message.lower().startswith("invalid `to` field")
        ):
            raise InvalidRecipientError("Recipient address was rejected") from e
        return False


RENEWAL_STAGE_BEFORE_EXPIRY = "before_expiry"
RENEWAL_STAGE_AFTER_EXPIRY = "after_expiry"
RENEWAL_REPLY_TO = os.getenv("RENEWAL_REPLY_TO_EMAIL", SUPPORT_EMAIL)

# Only subscription facts go into these emails: never project names, word
# counts or anything else the author wrote.
_RENEWAL_CONTENT: dict[str, dict[str, dict[str, str]]] = {
    RENEWAL_STAGE_BEFORE_EXPIRY: {
        "en": {
            "subject": f"Your {BRAND_NAME} Pro ends on {{date}}",
            "body": f"Your {BRAND_NAME} Pro ends on {{date}}. After that, Free plan limits apply. Your existing projects and files stay available to open and edit.",
            "renewal": "If you renew before then, the new 30 days start on {date}.",
            "action": "Renew Pro",
        },
        "zh": {
            "subject": f"你的 {BRAND_NAME} Pro 将在{{date}}到期",
            "body": f"你的 {BRAND_NAME} Pro 将在{{date}}到期。到期后适用免费版额度，已有作品和文件都会保留，照常可以打开和编辑。",
            "renewal": "到期前续费，新的 30 天从{date}接着算。",
            "action": "续费 Pro",
        },
    },
    RENEWAL_STAGE_AFTER_EXPIRY: {
        "en": {
            "subject": f"Your {BRAND_NAME} Pro has ended",
            "body": f"Your {BRAND_NAME} Pro ended on {{date}}. Free plan limits now apply. Your existing projects and files stay available to open and edit.",
            "renewal": "If you renew, Pro runs for 30 days from the day you pay.",
            "action": "Renew Pro",
        },
        "zh": {
            "subject": f"你的 {BRAND_NAME} Pro 已到期",
            "body": f"你的 {BRAND_NAME} Pro 已在{{date}}到期。现在适用免费版额度，作品和文件都还在，照常可以打开和编辑。",
            "renewal": "重新开通后，Pro 从付款当天起算 30 天。",
            "action": "重新开通 Pro",
        },
    },
}

_RENEWAL_SHARED: dict[str, dict[str, str]] = {
    "en": {
        "greeting": "Hi there,",
        "reason": f"You're receiving this email because your {BRAND_NAME} account has Pro.",
    },
    "zh": {
        "greeting": "你好，",
        "reason": f"你收到这封邮件，是因为你的 {BRAND_NAME} 账号开通了 Pro。",
    },
}


def _format_renewal_date(value: date, language: str) -> str:
    if language == "en":
        return f"{value.strftime('%B')} {value.day}"
    return f"{value.month}月{value.day}日"


def send_renewal_reminder_email(
    *,
    email: str,
    stage: str,
    expires_on: date,
    renew_url: str,
    language: str,
    user_id: str,
) -> bool:
    """Send a Pro renewal reminder. Returns True when Resend accepted it.

    Logs carry the user id only, never the address.
    """
    if not RESEND_API_KEY:
        log_with_context(logger, 30, "Resend API key not configured", user_id=user_id)
        return False

    language = "en" if language == "en" else "zh"
    content = _RENEWAL_CONTENT[stage][language]
    shared = _RENEWAL_SHARED[language]
    shown_date = _format_renewal_date(expires_on, language)
    subject = content["subject"].format(date=shown_date)
    paragraph = 'style="margin:0;font-size:15px;color:#444444;line-height:1.7;"'

    html_content = f"""
    <!DOCTYPE html>
    <html lang="{'en' if language == 'en' else 'zh-CN'}">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>{escape(subject)}</title>
    </head>
    <body style="margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;background-color:#ffffff;color:#1a1a1a;line-height:1.6;">
        <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color:#ffffff;">
            <tr>
                <td style="padding:48px 24px;">
                    <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="max-width:480px;margin:0 auto;">
                        <tr><td style="padding-bottom:40px;"><span style="font-size:20px;font-weight:600;color:#1a1a1a;letter-spacing:-0.3px;">{BRAND_NAME}</span></td></tr>
                        <tr><td style="padding-bottom:24px;"><p style="margin:0;font-size:15px;color:#1a1a1a;">{escape(shared['greeting'])}</p></td></tr>
                        <tr><td style="padding-bottom:16px;"><p {paragraph}>{escape(content['body'].format(date=shown_date))}</p></td></tr>
                        <tr><td style="padding-bottom:32px;"><p {paragraph}>{escape(content['renewal'].format(date=shown_date))}</p></td></tr>
                        <tr>
                            <td style="padding-bottom:40px;">
                                <a href="{escape(renew_url)}" style="display:inline-block;background-color:#1a1a1a;color:#ffffff;text-decoration:none;font-size:15px;font-weight:600;padding:12px 24px;border-radius:8px;">{escape(content['action'])}</a>
                            </td>
                        </tr>
                        <tr><td style="padding-bottom:24px;"><div style="height:1px;background-color:#eeeeee;"></div></td></tr>
                        <tr>
                            <td>
                                <p style="margin:0 0 8px 0;font-size:13px;color:#999999;">© 2026 {BRAND_NAME}</p>
                                <p style="margin:0;font-size:12px;color:#cccccc;">{escape(shared['reason'])}</p>
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>
    </body>
    </html>
    """

    params = {
        "from": f"{BRAND_NAME} <{RESEND_FROM_EMAIL}>",
        "to": [validate_email(email, check_deliverability=False).ascii_email or email],
        "reply_to": RENEWAL_REPLY_TO,
        "subject": subject,
        "html": html_content,
    }
    try:
        r = resend.Emails.send(params)  # type: ignore[arg-type]
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error sending renewal reminder email",
            user_id=user_id,
            stage=stage,
            error_type=type(e).__name__,
        )
        return False

    if r.get("id"):
        log_with_context(logger, 20, "Renewal reminder email sent", user_id=user_id, stage=stage)
        return True
    log_with_context(logger, 40, "Renewal reminder email was not accepted", user_id=user_id, stage=stage)
    return False
