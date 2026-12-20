"""通过 163 SMTP 发送每日摘要邮件"""

from contextlib import contextmanager
import smtplib
import ssl
from html import escape
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText


@contextmanager
def smtp_session(user: str, password: str):
    if user.count("@") != 1 or not user.lower().endswith("@163.com") or not user.split("@")[0]:
        raise ValueError("请将 EMAIL_USER 设置为完整的 163 邮箱地址。")
    if not password or any(c.isspace() or c in "'\"" for c in user + password):
        raise ValueError("检查 EMAIL_USER 和 EMAIL_PASSWORD 是否为空或包含空格、换行、引号。")
    with smtplib.SMTP_SSL("smtp.163.com", 465, timeout=30, context=ssl.create_default_context()) as server:
        try:
            server.login(user, password)
        except smtplib.SMTPAuthenticationError as exc:
            raise RuntimeError(
                f"163 SMTP 拒绝登录（{exc.smtp_code}）。请核对发件账号、SMTP 服务、授权码及邮箱安全提醒。"
            ) from None
        yield server


def send_email(
    summary_text: str,
    date: str,
    smtp_user: str,
    smtp_password: str,
    to_address: str,
    language: str = "zh",
) -> None:
    title_map = {
        "zh": f"每日 AI 摘要 {date}",
        "en": f"Daily AI Summary {date}",
        "bilingual": f"每日情报简报 / Intelligence Brief {date}",
    }
    subject = title_map.get(language, f"每日 AI 摘要 {date}")

    # 支持逗号分隔的多个收件人
    recipients = [addr.strip() for addr in to_address.split(",") if addr.strip()]

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = ", ".join(recipients)

    # 纯文本版本
    msg.attach(MIMEText(summary_text, "plain", "utf-8"))

    # HTML 版本：把 markdown 粗体/标题简单转换，方便手机阅读
    html_body = escape(summary_text)
    import re
    html_body = re.sub(r"^### (.+)$", r"<h3>\1</h3>", html_body, flags=re.MULTILINE)
    html_body = re.sub(r"^## (.+)$", r"<h2>\1</h2>", html_body, flags=re.MULTILINE)
    html_body = re.sub(r"^# (.+)$", r"<h1>\1</h1>", html_body, flags=re.MULTILINE)
    html_body = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html_body)
    # markdown 链接 [text](url) → <a href>
    html_body = re.sub(r"\[((?:[^\[\]\n]|\[[^\[\]\n]*\])+)\]\((https?://[^)]+)\)", r'<a href="\2" style="color:#1a73e8">\1</a>', html_body)
    html_body = html_body.replace("\n", "<br>\n")
    html_body = f"<html><body style='font-family:sans-serif;max-width:800px;margin:auto;padding:20px'>{html_body}</body></html>"
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtp_session(smtp_user, smtp_password) as server:
        refused = server.sendmail(smtp_user, recipients, msg.as_bytes())
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
