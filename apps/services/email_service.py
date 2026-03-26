import logging
import os
import smtplib
from email.message import EmailMessage
from html import escape

logger = logging.getLogger(__name__)


def _parse_bool(value: str | None, default: bool = True) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _smtp_config():
    host = (os.getenv("SMTP_HOST") or "").strip()
    port = int((os.getenv("SMTP_PORT") or "587").strip())
    username = (os.getenv("SMTP_USERNAME") or os.getenv("SMTP_USER") or "").strip()
    password = os.getenv("SMTP_PASSWORD") or os.getenv("SMTP_PASS") or ""
    from_email = (os.getenv("SMTP_FROM_EMAIL") or username or "").strip()
    from_name = (os.getenv("SMTP_FROM_NAME") or "WeAudit").strip()
    use_tls = _parse_bool(os.getenv("SMTP_USE_TLS"), True)
    use_ssl = _parse_bool(os.getenv("SMTP_USE_SSL"), False)

    return {
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "from_email": from_email,
        "from_name": from_name,
        "use_tls": use_tls,
        "use_ssl": use_ssl,
    }


def is_email_configured() -> bool:
    config = _smtp_config()
    return bool(config["host"] and config["from_email"])


def send_email(*, to_email: str, subject: str, text_body: str, html_body: str | None = None) -> bool:
    config = _smtp_config()
    if not config["host"] or not config["from_email"]:
        logger.warning("SMTP is not configured. Skipping email delivery for subject '%s'.", subject)
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = f"{config['from_name']} <{config['from_email']}>"
    message["To"] = to_email
    message.set_content(text_body)

    if html_body:
        message.add_alternative(html_body, subtype="html")

    server = None
    try:
        if config["use_ssl"]:
            server = smtplib.SMTP_SSL(config["host"], config["port"], timeout=20)
        else:
            server = smtplib.SMTP(config["host"], config["port"], timeout=20)
            server.ehlo()
            if config["use_tls"]:
                server.starttls()
                server.ehlo()

        if config["username"]:
            server.login(config["username"], config["password"])

        server.send_message(message)
        logger.info("Email sent successfully to %s with subject '%s'", to_email, subject)
        return True
    except Exception as exc:
        logger.error("Failed to send email to %s: %s", to_email, exc, exc_info=True)
        return False
    finally:
        if server:
            try:
                server.quit()
            except Exception:
                pass


def build_invitation_email(*, tenant_name: str, recipient_name: str, role: str, invite_link: str, expires_at_iso: str):
    """
    Returns (subject, text_body, html_body) for tenant invitations.
    Uses conservative, email-client-friendly HTML with inline styles.
    """
    safe_tenant = (tenant_name or '').strip() or 'your workspace'
    safe_name = (recipient_name or '').strip() or 'there'
    safe_role = (role or 'viewer').strip().lower()
    safe_link = (invite_link or '').strip()
    safe_expires = (expires_at_iso or '').strip()

    subject = f"You're invited to join {safe_tenant} on WinAudit"
    text_body = (
        f"Hello {safe_name},\n\n"
        f"You have been invited to join {safe_tenant} on WinAudit as {safe_role}.\n\n"
        f"Accept invitation:\n{safe_link}\n\n"
        f"This invitation expires on {safe_expires} UTC.\n\n"
        "If you were not expecting this invite, you can ignore this email."
    )

    # Premium HTML template (table-based, inline styles; no external assets).
    # Keep it Gmail-safe: avoid complex CSS, rely on tables + inline styles.
    html_body = f"""\
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <meta name="x-apple-disable-message-reformatting" />
    <title>WinAudit Invitation</title>
  </head>
  <body style="margin:0; padding:0; background:#070A12; color:#E9ECF5; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif;">
    <div style="display:none; max-height:0; overflow:hidden; opacity:0; color:transparent;">
      You’re invited to join {escape(safe_tenant)} on WinAudit. Accept your invitation to set a password and access the workspace.
    </div>
    <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="background:#070A12; padding:28px 12px;">
      <tr>
        <td align="center">
          <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="640" style="width:640px; max-width:640px;">
            <tr>
              <td style="padding:10px 6px 18px 6px;">
                <div style="display:flex; align-items:center; justify-content:space-between;">
                  <div style="font-weight:900; letter-spacing:0.8px; font-size:18px;">
                    <span style="color:#7C5CFF;">Win</span><span style="color:#E9ECF5;">Audit</span>
                  </div>
                  <div style="font-size:12px; color:#AAB4C5;">
                    Secure Workspace Access
                  </div>
                </div>
              </td>
            </tr>
            <tr>
              <td style="background: linear-gradient(135deg, rgba(124,92,255,0.22), rgba(0,212,255,0.12)); border:1px solid rgba(255,255,255,0.12); border-radius:18px; padding:24px;">
                <div style="font-size:12px; color:#AAB4C5; margin-bottom:12px; letter-spacing:0.4px; text-transform:uppercase;">
                  Invitation • Action Required
                </div>
                <div style="font-size:24px; font-weight:900; margin:0 0 10px 0; line-height:1.25;">
                  You’re invited to join <span style="color:#FFFFFF;">{escape(safe_tenant)}</span>
                </div>
                <div style="font-size:14px; color:#C9D2E3; line-height:1.7; margin-bottom:14px;">
                  Hello <span style="color:#FFFFFF; font-weight:700;">{escape(safe_name)}</span>,<br/>
                  You’ve been invited to access the workspace with the role:
                  <span style="display:inline-block; margin-left:6px; padding:4px 10px; border-radius:999px; background:rgba(255,255,255,0.10); border:1px solid rgba(255,255,255,0.16); color:#FFFFFF; font-weight:700; font-size:12px;">
                    {escape(safe_role)}
                  </span>
                </div>

                <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:20px 0 10px 0;">
                  <tr>
                    <td align="center" bgcolor="#7C5CFF" style="border-radius:14px; box-shadow: 0 12px 30px rgba(124,92,255,0.25);">
                      <a href="{escape(safe_link)}"
                         style="display:inline-block; padding:13px 20px; font-size:14px; font-weight:900; color:#FFFFFF; text-decoration:none; border-radius:14px;">
                        Accept invitation →
                      </a>
                    </td>
                  </tr>
                </table>

                <div style="font-size:12px; color:#AAB4C5; line-height:1.6; margin-top:10px;">
                  Expires on <span style="color:#FFFFFF; font-weight:800;">{escape(safe_expires)} UTC</span>.
                </div>

                <div style="margin-top:16px; padding:14px; border-radius:14px; border:1px solid rgba(255,255,255,0.10); background:rgba(7,10,18,0.62);">
                  <div style="font-size:12px; color:#AAB4C5; margin-bottom:6px;">Having trouble with the button?</div>
                  <div style="font-size:12px; color:#E9ECF5; word-break:break-all; line-height:1.55;">
                    Copy and paste this link into your browser:
                    <div style="height:8px;"></div>
                    <a href="{escape(safe_link)}" style="color:#00D4FF; text-decoration:none;">{escape(safe_link)}</a>
                  </div>
                </div>

                <div style="margin-top:18px; font-size:12px; color:#8D97AA; line-height:1.7;">
                  If you weren’t expecting this invitation, you can safely ignore this email. This link grants workspace access, so don’t forward it.
                </div>
              </td>
            </tr>
            <tr>
              <td style="padding:18px 6px; text-align:center; font-size:12px; color:#6F7A90;">
                © {escape(str(__import__('datetime').datetime.utcnow().year))} WinAudit. All rights reserved.
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""

    return subject, text_body, html_body

