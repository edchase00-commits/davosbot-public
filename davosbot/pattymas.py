"""Fixed owner-authorized Pattymas thread. Never send to a guessed identifier."""
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import re

# Digest of the four expected non-owner remote iMessage identities.
_ROSTER = "aa6b1f4eb1c51bdff311e45c955ecbabe9eb370fa8c8301cfd0e020554ed4e73"


def match_thread(rows, owner, normalize):
    rosters = defaultdict(set)
    for rowid, identifier, handle in rows:
        rosters[(rowid, identifier)].add(normalize(handle or ""))
    matches = []
    for (_, identifier), members in rosters.items():
        if owner not in members or len(members) != 5:
            continue
        roster = "\n".join(sorted(members - {owner})).encode()
        if sha256(roster).hexdigest() == _ROSTER:
            matches.append(identifier)
    if len(matches) != 1:
        raise ValueError("pattymas_roster_missing_or_ambiguous")
    identifier = matches[0]
    if not re.fullmatch(r"(?:chat)?[0-9a-f]{32}", identifier or ""):
        raise ValueError("pattymas_identifier_invalid")
    if sum(str(candidate or "").endswith(identifier) for _, candidate in rosters) != 1:
        raise ValueError("pattymas_identifier_ambiguous")
    return identifier


def destination(owner):
    from . import imessage
    from .config import normalize_handle
    from .work_actions_extra import _group_state_snapshot

    with closing(imessage._get_db()) as connection:
        rows = connection.execute("""
            SELECT c.rowid, c.chat_identifier, h.id
              FROM chat c JOIN chat_handle_join j ON j.chat_id = c.rowid
              JOIN handle h ON h.rowid = j.handle_id
             WHERE c.service_name = 'iMessage'
        """)
        identifier = match_thread(rows, owner, normalize_handle)
    if identifier not in _group_state_snapshot()["enabled_chats"]:
        raise ValueError("pattymas_group_disabled")
    return {"chat_id": identifier, "roster_verified": True, "enabled": True}


def _state():
    import sqlite3
    from .config import PROJECT_ROOT

    path = PROJECT_ROOT / ".work_bridge" / "pattymas-2026.sqlite"
    path.parent.mkdir(mode=0o700, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.execute("CREATE TABLE IF NOT EXISTS subscription (thread TEXT PRIMARY KEY)")
    db.execute("""CREATE TABLE IF NOT EXISTS edition (
        day INTEGER PRIMARY KEY, thread TEXT NOT NULL, receipt TEXT NOT NULL)""")
    return db


def set_group_subscription(sender, chat_id, enabled):
    from .permissions import is_owner
    from .config import OWNER_ID

    if not is_owner(sender):
        return None
    if enabled and destination(OWNER_ID)["chat_id"] != chat_id:
        return "This is not the verified Pattymas group."
    with closing(_state()) as db, db:
        if enabled:
            db.execute("INSERT OR IGNORE INTO subscription VALUES (?)", (chat_id,))
        else:
            db.execute("DELETE FROM subscription WHERE thread=?", (chat_id,))
    return ("Pattymas is enabled here through Christmas." if enabled else
            "Pattymas is stopped here.")


def receipt(day, thread):
    with closing(_state()) as db:
        subscribed = db.execute("SELECT 1 FROM subscription WHERE thread=?", (thread,)).fetchone()
        row = db.execute("SELECT receipt FROM edition WHERE day=? AND thread=?", (day, thread)).fetchone()
    return {"subscribed": bool(subscribed), "edition": row[0] if row else "unsent"}


def _claim(db, day, thread):
    with db:
        return db.execute("""INSERT OR IGNORE INTO edition
            SELECT ?, ?, 'claimed' WHERE EXISTS
            (SELECT 1 FROM subscription WHERE thread=?)""", (day, thread, thread)).rowcount == 1


def _confirmed(thread, start, *, filename=None, body=None):
    import time
    from . import imessage

    if filename:
        extra = """JOIN message_attachment_join ma ON ma.message_id=m.rowid
                   JOIN attachment a ON a.rowid=ma.attachment_id"""
        condition = "substr(a.filename, -length(?))=? AND coalesce(a.transfer_state,0) != 6"
        value = "/" + filename
    else:
        extra = ""
        condition = "(m.text=? OR (m.text IS NULL AND instr(m.attributedBody, cast(? as blob))>0))"
        value = body
    query = f"""SELECT 1 FROM chat c JOIN chat_message_join j ON j.chat_id=c.rowid
                JOIN message m ON m.rowid=j.message_id {extra}
                WHERE c.chat_identifier=? AND c.service_name='iMessage'
                  AND m.rowid>? AND m.is_from_me=1 AND m.is_sent=1
                  AND coalesce(m.error,0)=0 AND {condition} LIMIT 1"""
    for _ in range(24):
        with closing(imessage._get_db()) as connection:
            if connection.execute(query, (thread, start, value, value)).fetchone():
                return True
        time.sleep(.5)
    return False


def deliver(args, owner):
    from datetime import datetime
    from pathlib import Path
    import tempfile
    from uuid import uuid4
    from zoneinfo import ZoneInfo
    from . import imessage, work_image_input as images
    from .text_safety import normalize_bot_text

    day = args["day"]
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    if (today.year, today.month, today.day) != (2026, 12, day):
        raise ValueError("pattymas_wrong_day")
    body = normalize_bot_text(args["passage"])
    if not re.match(rf"^(?:🎄\s*)?PATTYMAS DAY {day}\b", body, re.I):
        raise ValueError("pattymas_title_required")
    thread = destination(owner)["chat_id"]
    status = receipt(day, thread)
    if not status["subscribed"]:
        raise ValueError("pattymas_native_group_subscription_required")
    if status["edition"] != "unsent":
        return status
    raw = images._blob_bytes(images._fetch_blob(args["image_blob_sha"]), args)
    pixels, _, _ = images._sanitize_image(raw, args["mime_type"], images._decoder())
    with tempfile.TemporaryDirectory(prefix="pattymas-") as temp, closing(_state()) as db:
        file = Path(temp) / f"Pattymas-{day}-{uuid4().hex}.png"
        file.write_bytes(pixels)
        start = imessage._latest_message_rowid()
        if destination(owner)["chat_id"] != thread or not _claim(db, day, thread):
            return receipt(day, thread)
        imessage.send_file(thread, str(file), is_group=True, recovery_mode="none")
        if not _confirmed(thread, start, filename=file.name):
            return receipt(day, thread)
        with db:
            db.execute("UPDATE edition SET receipt='image_sent' WHERE day=?", (day,))
        if destination(owner)["chat_id"] != thread or not receipt(day, thread)["subscribed"]:
            return receipt(day, thread)
        start = imessage._latest_message_rowid()
        imessage.send_message(thread, body, is_group=True, recovery_mode="none")
        if _confirmed(thread, start, body=body):
            with db:
                db.execute("UPDATE edition SET receipt='both_sent' WHERE day=?", (day,))
    return receipt(day, thread)
