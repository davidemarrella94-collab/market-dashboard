"""Turns saved briefs (docs/briefs/<edition>-<date>.md) into HTML for the dashboard and emails them in full.

Run by .github/workflows/brief-mail.yml with the changed markdown files as arguments.
Mail settings come from repository secrets: MAIL_USERNAME, MAIL_PASSWORD, MAIL_TO (optional MAIL_SMTP_HOST, default Gmail).
"""
import datetime as dt
import html
import json
import os
import re
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import markdown

CSS = """body{font:15px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#1b1f24;max-width:760px;margin:0 auto;padding:16px}
h1,h2,h3{font-size:15px;margin:22px 0 6px;color:#9a5b00;text-transform:uppercase;letter-spacing:.04em}
table{border-collapse:collapse;margin:8px 0;font-size:13.5px}th,td{border:1px solid #d5dae0;padding:4px 8px;text-align:right}
th:first-child,td:first-child{text-align:left}th{background:#f3f5f7}ul{padding-left:20px;margin:6px 0}li{margin:3px 0}a{color:#0b62c4}
p{margin:8px 0}code{font-size:13px}"""


def render(md_text: str, title: str) -> str:
    body = markdown.markdown(md_text, extensions=["tables", "sane_lists"])
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><base target="_blank"><title>{html.escape(title)}</title>'
            f"<style>{CSS}</style></head><body>{body}</body></html>")


def send(subject: str, text: str, page: str) -> str:
    user, pw, to = (os.environ.get(k, "").strip() for k in ("MAIL_USERNAME", "MAIL_PASSWORD", "MAIL_TO"))
    if not (user and pw and to):
        return "mail secrets not set, nothing sent"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, f"Market brief <{user}>", to
    msg.set_content(text)
    msg.add_alternative(page, subtype="html")
    with smtplib.SMTP_SSL(os.environ.get("MAIL_SMTP_HOST") or "smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, pw.replace(" ", ""))
        s.send_message(msg)
    return "sent"


def main(paths):
    today = dt.datetime.now(ZoneInfo("Europe/Rome")).date().isoformat()
    failed = False
    for p in map(Path, paths):
        m = re.match(r"(eu|us)-(\d{4}-\d{2}-\d{2})\.md$", p.name)
        if not m or not p.exists():
            print("skip", p)
            continue
        edition, date = m.groups()
        text = p.read_text(encoding="utf-8").strip()
        subject = re.sub(r"[#*_`]", "", text.splitlines()[0]).strip()[:150] or f"{edition.upper()} morning brief {date}"
        page = render(text, subject)
        (p.parent / f"latest-{edition}.html").write_text(page, encoding="utf-8")
        if date != today:
            print(p.name, "is not today's brief, not mailed")
            continue
        try:
            result = send(subject, text, page)
        except Exception as e:  # noqa: BLE001  never print credentials
            failed = True
            result = f"MAIL FAILED: {type(e).__name__}: {str(e)[:200]}"
        print(p.name, result)
        # visible result of the last send, shown on the dashboard's Status tab
        (p.parent / f"mail-status-{edition}.json").write_text(json.dumps(
            {"edition": edition, "file": p.name, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "result": result}))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main(sys.argv[1:])
