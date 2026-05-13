#!/usr/bin/env python3
"""Morning communications brief — emails, texts, and Slack triaged by Claude."""

import os, sys, email, plistlib, sqlite3, json, subprocess, glob, re, shutil
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.utils import parsedate_to_datetime
from pathlib import Path

MAIL_ROOT        = Path.home() / "Library/Mail/V10"
MESSAGES_DB      = Path.home() / "Library/Messages/chat.db"
CONFIG           = Path.home() / ".config/photoproc/.env"
SLACK_TOKEN_FILE = Path.home() / ".config/photoproc/slack_token"
args             = [a for a in sys.argv[1:] if not a.startswith("--")]
HOURS_BACK       = int(args[0]) if args else 24
APPLE_EPOCH_OFFSET = 978307200
FLAG_READ        = 1

SLACK_PRIORITIES_FILE = Path.home() / ".config/photoproc/slack_priorities.json"

def load_slack_priorities():
    """Load priority channels and users from local config (not committed to repo)."""
    if SLACK_PRIORITIES_FILE.exists():
        try:
            data = json.loads(SLACK_PRIORITIES_FILE.read_text())
            channels = data.get("priority_channels", {})
            users = set(data.get("priority_users", []))
            return channels, users
        except Exception as e:
            print(f"  [slack_priorities.json unreadable: {e}]", file=sys.stderr)
    return {}, set()

PRIORITY_SLACK_CHANNELS, PRIORITY_SLACK_USERS = load_slack_priorities()

_slack_user_cache: dict = {}


def load_env():
    if CONFIG.exists():
        for line in CONFIG.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def decode_str(value):
    if not value:
        return ""
    parts = decode_header(value)
    result = []
    for part, charset in parts:
        if isinstance(part, bytes):
            result.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            result.append(part)
    return "".join(result)


def html_to_text(html):
    text = re.sub(r"<[^>]+>", " ", html)
    for ent, rep in [("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                     ("&#39;", "'"), ("&quot;", '"')]:
        text = text.replace(ent, rep)
    return re.sub(r"\s+", " ", text).strip()


def extract_body(msg, max_chars=400):
    plain, html = "", ""
    if msg.is_multipart():
        for part in msg.walk():
            ct = part.get_content_type()
            if ct == "text/plain" and not plain:
                try:
                    plain = part.get_payload(decode=True).decode(
                        part.get_content_charset() or "utf-8", errors="replace"
                    ).strip()
                except Exception:
                    pass
            elif ct == "text/html" and not html:
                try:
                    html = part.get_payload(decode=True).decode(
                        part.get_content_charset() or "utf-8", errors="replace"
                    )
                except Exception:
                    pass
    else:
        try:
            payload = msg.get_payload(decode=True)
            if payload:
                decoded = payload.decode(msg.get_content_charset() or "utf-8", errors="replace").strip()
                if msg.get_content_type() == "text/html":
                    html = decoded
                else:
                    plain = decoded
        except Exception:
            pass
    body = plain or html_to_text(html)
    return body[:max_chars] if body else ""


# ── CONTACTS ──────────────────────────────────────────────────────────────────

def build_phone_to_name():
    """Read Apple AddressBook SQLite to map digit-normalized phone → display name."""
    mapping = {}
    db_paths = glob.glob(str(
        Path.home() / "Library/Application Support/AddressBook/Sources/*/AddressBook-v22.abcddb"
    ))
    for db_path in db_paths:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            cur = conn.cursor()
            cur.execute("""
                SELECT p.ZFULLNUMBER, r.ZFIRSTNAME, r.ZLASTNAME
                FROM ZABCDPHONENUMBER p
                JOIN ZABCDRECORD r ON r.Z_PK = p.ZOWNER
                WHERE p.ZFULLNUMBER IS NOT NULL
            """)
            for phone, first, last in cur.fetchall():
                digits = re.sub(r"\D", "", phone or "")
                if len(digits) == 10:
                    digits = "1" + digits
                name_parts = [n for n in [first, last] if n]
                if digits and name_parts:
                    mapping[digits] = " ".join(name_parts)
            conn.close()
        except Exception:
            continue
    return mapping


# ── EMAIL ─────────────────────────────────────────────────────────────────────

def get_sent_thread_ids():
    sent_ids = set()
    for sent_mbox in MAIL_ROOT.glob("*/Sent Items.mbox"):
        for emlx in sent_mbox.rglob("*.emlx"):
            if emlx.name.startswith("."):
                continue
            mtime = datetime.fromtimestamp(emlx.stat().st_mtime, tz=timezone.utc)
            if mtime < datetime.now(timezone.utc) - timedelta(days=30):
                continue
            try:
                raw = emlx.read_bytes()
                newline = raw.index(b"\n")
                msg_len = int(raw[:newline].strip())
                msg_bytes = raw[newline + 1: newline + 1 + msg_len]
                msg = email.message_from_bytes(msg_bytes)
                for header in ("Message-ID", "References", "In-Reply-To"):
                    for part in (msg.get(header) or "").split():
                        part = part.strip()
                        if part:
                            sent_ids.add(part)
            except Exception:
                continue
    return sent_ids


def get_emails(cutoff):
    sent_ids = get_sent_thread_ids()
    results = []
    for inbox in MAIL_ROOT.glob("*/Inbox.mbox"):
        for emlx in inbox.rglob("*.emlx"):
            if emlx.name.startswith("."):
                continue
            mtime = datetime.fromtimestamp(emlx.stat().st_mtime, tz=timezone.utc)
            if mtime < cutoff - timedelta(days=1):
                continue
            try:
                raw = emlx.read_bytes()
                newline = raw.index(b"\n")
                msg_len = int(raw[:newline].strip())
                msg_bytes = raw[newline + 1: newline + 1 + msg_len]
                plist_bytes = raw[newline + 1 + msg_len:]
                msg = email.message_from_bytes(msg_bytes)
                is_unread = True
                if plist_bytes.strip():
                    try:
                        meta = plistlib.loads(plist_bytes)
                        is_unread = not bool(meta.get("flags", 0) & FLAG_READ)
                    except Exception:
                        pass
                if not is_unread:
                    continue
                try:
                    date_str = msg.get("Date") or ""
                    msg_date = parsedate_to_datetime(date_str)
                    if msg_date.tzinfo is None:
                        msg_date = msg_date.replace(tzinfo=timezone.utc)
                except Exception:
                    msg_date = mtime
                if msg_date < cutoff:
                    continue
                thread_refs = set()
                for header in ("Message-ID", "References", "In-Reply-To"):
                    for part in (msg.get(header) or "").split():
                        part = part.strip()
                        if part:
                            thread_refs.add(part)
                in_replied_thread = bool(thread_refs & sent_ids)
                results.append({
                    "source": "email",
                    "from": decode_str(msg.get("From", "")),
                    "subject": decode_str(msg.get("Subject", "(no subject)")),
                    "date": msg_date,
                    "preview": extract_body(msg),
                    "priority": "high" if in_replied_thread else "normal",
                    "priority_reason": "replied thread" if in_replied_thread else "",
                })
            except Exception:
                continue
    results.sort(key=lambda x: x["date"], reverse=True)
    return results


# ── TEXTS ─────────────────────────────────────────────────────────────────────

def get_texts(cutoff):
    if not MESSAGES_DB.exists():
        return []
    phone_to_name = build_phone_to_name()
    results = []
    cutoff_apple = cutoff.timestamp() - APPLE_EPOCH_OFFSET
    try:
        conn = sqlite3.connect(str(MESSAGES_DB))
        cur = conn.cursor()
        cur.execute("""
            SELECT chat_id FROM chat_handle_join
            GROUP BY chat_id HAVING COUNT(*) > 1
        """)
        group_chat_ids = {row[0] for row in cur.fetchall()}
        cur.execute("""
            SELECT m.text, m.date / 1000000000.0, h.id, cmj.chat_id
            FROM message m
            LEFT JOIN handle h ON m.handle_id = h.rowid
            LEFT JOIN chat_message_join cmj ON cmj.message_id = m.rowid
            WHERE m.date / 1000000000.0 > ?
            AND m.text IS NOT NULL
            AND m.is_from_me = 0
            AND m.text NOT LIKE 'Loved%'
            AND m.text NOT LIKE 'Liked%'
            AND m.text NOT LIKE 'Emphasized%'
            AND m.text NOT LIKE 'Reacted%'
            AND m.text NOT LIKE 'Disliked%'
            ORDER BY m.date DESC
        """, (cutoff_apple,))
        for text, ts, sender, chat_id in cur.fetchall():
            dt = datetime.fromtimestamp(ts + APPLE_EPOCH_OFFSET, tz=timezone.utc)
            is_group = chat_id in group_chat_ids
            digits = re.sub(r"\D", "", sender or "")
            if len(digits) == 10:
                digits = "1" + digits
            display_name = phone_to_name.get(digits, sender or "Unknown")
            results.append({
                "source": "text-group" if is_group else "text-dm",
                "from": display_name,
                "subject": text[:120],
                "date": dt,
                "preview": "",
                "priority": "low" if is_group else "high",
                "priority_reason": "group chat" if is_group else "direct message",
            })
        conn.close()
    except Exception as e:
        print(f"  [texts unavailable: {e}]", file=sys.stderr)
    return results


# ── SLACK ─────────────────────────────────────────────────────────────────────

def slack_api(token, endpoint, **params):
    qs = urllib.parse.urlencode(params)
    url = f"https://slack.com/api/{endpoint}?{qs}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def resolve_slack_user(token, user_id):
    if not user_id:
        return "?"
    if user_id in _slack_user_cache:
        return _slack_user_cache[user_id]
    try:
        data = slack_api(token, "users.info", user=user_id)
        if data.get("ok"):
            u = data["user"]
            name = u.get("real_name") or u.get("name") or user_id
            _slack_user_cache[user_id] = name
            return name
    except Exception:
        pass
    _slack_user_cache[user_id] = user_id
    return user_id


def fetch_channel_history(token, channel_id, oldest, results, priority, reason, source_name):
    """Fetch messages from a channel via conversations.history and append to results."""
    try:
        data = slack_api(token, "conversations.history",
                         channel=channel_id, oldest=oldest, limit=50)
        if not data.get("ok"):
            return False, data.get("error", "unknown")
        _noise_subtypes = {"channel_join", "channel_leave", "bot_message",
                           "app_message", "file_share", "channel_topic", "channel_purpose"}
        for m in data.get("messages", []):
            if m.get("subtype") in _noise_subtypes:
                continue
            if not m.get("text"):
                continue
            ts = float(m.get("ts", 0))
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
            user_id = m.get("user", "")
            display_name = resolve_slack_user(token, user_id) if user_id else m.get("username", "?")
            results.append({
                "source": source_name,
                "from": display_name,
                "subject": m.get("text", "")[:120],
                "date": dt,
                "preview": "",
                "priority": priority,
                "priority_reason": reason,
            })
        return True, None
    except Exception as e:
        return False, str(e)


def get_slack(cutoff):
    if not SLACK_TOKEN_FILE.exists():
        return [], "Slack not configured — run: python3 ~/scripts/morning-brief.py --setup-slack"
    token = SLACK_TOKEN_FILE.read_text().strip()
    results = []
    errors = []
    oldest = str(cutoff.timestamp())

    # Fetch directly from each priority channel (guaranteed to surface them)
    for channel_id, channel_name in PRIORITY_SLACK_CHANNELS.items():
        ok, err = fetch_channel_history(
            token, channel_id, oldest, results,
            priority="high",
            reason=f"priority channel {channel_name}",
            source_name=f"slack {channel_name}",
        )
        if not ok:
            errors.append(f"{channel_name}: {err}")

    # Fetch 1:1 DMs — resolve name only for channels that have recent messages
    try:
        data = slack_api(token, "conversations.list",
                         types="im", exclude_archived="true", limit=50)
        if data.get("ok"):
            for ch in data.get("channels", []):
                channel_id = ch.get("id")
                if not channel_id:
                    continue
                user_id = ch.get("user", "")
                pre_len = len(results)
                ok, err = fetch_channel_history(
                    token, channel_id, oldest, results,
                    priority="high",
                    reason="direct message",
                    source_name="slack-dm",
                )
                if not ok:
                    errors.append(f"DM {channel_id}: {err}")
                elif len(results) > pre_len and user_id:
                    display_name = resolve_slack_user(token, user_id)
                    for item in results[pre_len:]:
                        item["source"] = f"slack-dm ({display_name})"
        else:
            errors.append(f"DM list: {data.get('error', 'unknown')}")
    except Exception as e:
        errors.append(f"DM list: {e}")

    err_str = None
    if errors:
        if any("missing_scope" in e for e in errors):
            n = sum(1 for e in errors if "missing_scope" in e)
            err_str = f"Slack: token missing required scopes ({n} channel(s) skipped) — re-run --setup-slack"
        else:
            err_str = "Slack partial: " + "; ".join(errors)

    return results, err_str


# ── TRIAGE ────────────────────────────────────────────────────────────────────

def triage_with_claude(items):
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None

    lines = []
    for i, item in enumerate(items, 1):
        priority = item.get("priority", "normal")
        reason = item.get("priority_reason", "")
        priority_tag = (f" [PRIORITY: {reason}]" if priority == "high"
                        else (" [GROUP]" if priority == "low" else ""))
        preview = item.get("preview", "")
        body_line = f"\n     Body: {preview}" if preview else ""
        lines.append(
            f"{i}. [{item['source'].upper()}]{priority_tag} From: {item['from']} | "
            f"{item['subject']} | {item['date'].strftime('%b %d %H:%M')}"
            + body_line
        )

    prompt = (
        "You are a communications assistant for a golf media editor. "
        "Below are their unread messages from the last 24 hours across email, text, and Slack. "
        "Triage them into three groups:\n\n"
        "NEEDS ACTION — requires a response or decision today\n"
        "WORTH READING — relevant/interesting but no action needed\n"
        "CAN IGNORE — newsletters, automated alerts, reactions, noise\n\n"
        "Priority rules:\n"
        "- [PRIORITY: replied thread] — active email thread, treat as high priority\n"
        "- [PRIORITY: direct message] — 1-on-1 text or Slack DM, treat as high priority\n"
        "- [PRIORITY: priority channel ...] — key Slack channel/group, treat as high priority\n"
        "- [GROUP] — group text chain, deprioritize unless content is urgent\n\n"
        "Be brief. One line per item. Use the item number.\n\n"
        + "\n".join(lines)
    )

    payload = json.dumps({
        "model": "claude-haiku-4-5-20251001",
        "max_tokens": 1024,
        "messages": [{"role": "user", "content": prompt}]
    }).encode()

    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=payload,
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read())
            return result["content"][0]["text"]
    except Exception as e:
        return f"(triage unavailable: {e})"


def count_needs_action(triage_text):
    if not triage_text:
        return 0
    count = 0
    in_section = False
    for line in triage_text.split("\n"):
        stripped = line.strip()
        if re.search(r"NEEDS ACTION", stripped, re.IGNORECASE):
            in_section = True
            continue
        if re.search(r"WORTH READING|CAN IGNORE", stripped, re.IGNORECASE):
            in_section = False
        if in_section and stripped and stripped[0].isdigit():
            count += 1
    return count


# ── SLACK SETUP ───────────────────────────────────────────────────────────────

def setup_slack():
    print("Slack setup")
    print("-----------")
    print("1. Go to https://api.slack.com/apps")
    print("2. Click 'Create New App' → 'From scratch'")
    print("3. Under 'OAuth & Permissions', add these User Token scopes:")
    print("     channels:history  groups:history  im:history  im:read")
    print("     channels:read     users:read")
    print("4. Install the app to your workspace")
    print("5. Copy the 'User OAuth Token' (starts with xoxp-)")
    print()
    token = input("Paste your Slack user token: ").strip()
    SLACK_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    SLACK_TOKEN_FILE.write_text(token)
    os.chmod(SLACK_TOKEN_FILE, 0o600)
    print("Saved. Run morning-brief.py again to test.")
    sys.exit(0)


# ── MAIN ──────────────────────────────────────────────────────────────────────

def notify(title, message, open_file=None):
    # terminal-notifier supports click-to-open; install with: brew install terminal-notifier
    if open_file and shutil.which("terminal-notifier"):
        subprocess.run([
            "terminal-notifier",
            "-title", title,
            "-message", message,
            "-sound", "default",
            "-open", f"file://{open_file}",
        ], capture_output=True)
    else:
        safe_msg   = message.replace("\\", "\\\\").replace('"', '\\"')
        safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run([
            "osascript", "-e",
            f'display notification "{safe_msg}" with title "{safe_title}" sound name "default"'
        ], capture_output=True)
        if open_file:
            subprocess.run(["open", str(open_file)], capture_output=True)


def write_brief(content):
    briefs_dir = Path.home() / ".config/photoproc/briefs"
    briefs_dir.mkdir(parents=True, exist_ok=True)
    dated_file = briefs_dir / f"brief-{datetime.now().strftime('%Y-%m-%d')}.txt"
    dated_file.write_text(content)
    return dated_file


def main():
    if "--setup-slack" in sys.argv:
        setup_slack()

    if "--open" in sys.argv:
        briefs_dir = Path.home() / ".config/photoproc/briefs"
        today = f"brief-{datetime.now().strftime('%Y-%m-%d')}.txt"
        brief_file = briefs_dir / today
        if brief_file.exists():
            subprocess.run(["open", "-a", "TextEdit", str(brief_file)])
        else:
            print("No brief found for today yet.")
        sys.exit(0)

    load_env()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=HOURS_BACK)

    output_lines = []
    output_lines.append(f"Morning Brief — last {HOURS_BACK}h ({cutoff.strftime('%b %d %H:%M')} → now)\n")

    emails = get_emails(cutoff)
    texts = get_texts(cutoff)
    slack_items, slack_err = get_slack(cutoff)

    all_items = sorted(emails + texts + slack_items, key=lambda x: x["date"], reverse=True)

    if not all_items:
        print("Nothing new.")
        return

    output_lines.append(f"Found {len(emails)} email(s), {len(texts)} text(s), {len(slack_items)} Slack message(s)\n")

    if slack_err:
        output_lines.append(f"Note: {slack_err}\n")

    output_lines.append("─" * 60)
    for i, item in enumerate(all_items, 1):
        priority = item.get("priority", "normal")
        reason = item.get("priority_reason", "")
        badge = f" ★ {reason}" if priority == "high" else (" · group" if priority == "low" else "")
        output_lines.append(f"{i:>3}. [{item['source']}]{badge} {item['date'].strftime('%H:%M')} — {item['from']}")
        output_lines.append(f"     {item['subject']}")
        if item.get("preview"):
            preview_display = item["preview"][:150]
            if len(item["preview"]) > 150:
                preview_display += "…"
            output_lines.append(f"     ↳ {preview_display}")
        output_lines.append("")

    output_lines.append("─" * 60)
    output_lines.append("Triaging with Claude...\n")
    triage = triage_with_claude(all_items)
    if triage:
        output_lines.append(triage)
    else:
        output_lines.append("(Set ANTHROPIC_API_KEY in ~/.config/photoproc/.env to enable triage)")

    full_output = "\n".join(output_lines)
    print(full_output)

    brief_file = write_brief(full_output)

    needs_action = count_needs_action(triage)
    notify(
        "Morning Brief Ready",
        f"{needs_action} need action · {len(all_items)} total.",
        open_file=brief_file,
    )


if __name__ == "__main__":
    main()
