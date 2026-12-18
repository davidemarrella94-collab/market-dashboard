"""Picks up the latest brief the scheduled Claude runs drop into a link-shared Google Drive folder,
publishes it to the dashboard's Brief tab and emails it in full. Run by the refresh workflow.

Files in the folder are named <edition>-brief-<YYYYMMDD>-<HHMM> (edition = eu or us, Europe/Rome time);
only the newest per edition is used and nothing but the rendered latest brief is kept in the repository.
"""
import datetime as dt
import hashlib
import html as htmllib
import json
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from mail_brief import render, send

ROOT = Path(__file__).resolve().parent.parent
FOLDER = "13q7ltxSWizWu9iW-G6PWflGRIC0cAdkZ"
OUT = ROOT / "docs" / "briefs"
STATE = ROOT / "data" / "brief_state.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    report = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "files": [], "notes": []}
    page = requests.get(f"https://drive.google.com/embeddedfolderview?id={FOLDER}#list", headers=UA, timeout=30)
    report["listing_status"] = page.status_code
    entries = re.findall(r'id="entry-([\w-]{20,})".*?flip-entry-title">([^<]*)<', page.text, re.S)
    report["files"] = [t for _, t in entries][:20]
    if not entries:
        report["notes"].append("no entries parsed; page starts: " + re.sub(r"\s+", " ", page.text[:200]))
    today = dt.datetime.now(ZoneInfo("Europe/Rome")).strftime("%Y%m%d")
    failed = False
    for ed in ("eu", "us"):
        mine = sorted((htmllib.unescape(t).strip(), i) for i, t in entries if re.match(rf"{ed}-brief-\d{{8}}-\d{{4}}$", htmllib.unescape(t).strip()))
        if not mine:
            continue
        title, fid = mine[-1]
        if state.get(ed, {}).get("id") == fid:
            continue
        r = requests.get(f"https://drive.google.com/uc?export=download&id={fid}", headers=UA, timeout=30)
        text = r.content.decode("utf-8", "replace").strip()
        head = re.sub(r"[#*_`]", "", text.splitlines()[0]).strip() if text else ""
        if r.status_code != 200 or not head.upper().startswith(f"{ed.upper()} MORNING BRIEF") or len(text) < 400:
            report["notes"].append(f"{title}: not a brief (status {r.status_code}, {len(text)} chars, starts {head[:40]!r})")
            continue
        page_html = render(text, head[:150])
        (OUT / f"latest-{ed}.html").write_text(page_html, encoding="utf-8")
        result = "not today's brief, published but not mailed"
        if title.split("-")[2] == today:
            try:
                result = send(head[:150], text, page_html)
            except Exception as e:  # noqa: BLE001  never print credentials
                failed, result = True, f"MAIL FAILED: {type(e).__name__}: {str(e)[:200]}"
        state[ed] = {"id": fid, "title": title, "sha": hashlib.sha256(text.encode()).hexdigest()[:16], "at": report["at"], "result": result}
        (OUT / f"mail-status-{ed}.json").write_text(json.dumps({"edition": ed, "file": title, "at": report["at"], "result": result}))
        report["notes"].append(f"{title}: {result}")
    STATE.write_text(json.dumps(state, indent=1))
    (ROOT / "data" / "brief_pull.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
