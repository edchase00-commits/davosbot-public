from hashlib import sha256
import unittest
from unittest.mock import patch

from davosbot import pattymas


class DestinationTests(unittest.TestCase):
    def setUp(self):
        self.identifier = "a" * 32
        members = ["one", "two", "three", "four"]
        self.rows = [(1, self.identifier, h) for h in members + ["owner"]]
        digest = sha256("\n".join(sorted(members)).encode()).hexdigest()
        self.enterContext(patch.object(pattymas, "_ROSTER", digest))

    def resolve(self, rows):
        return pattymas.match_thread(rows, "owner", str.lower)

    def test_unique_exact_membership(self):
        self.assertEqual(self.resolve(self.rows), self.identifier)

    def test_extra_missing_wrong_and_duplicate(self):
        duplicate = [(2, "b" * 32, h) for _, _, h in self.rows]
        for rows in [self.rows + [(1, self.identifier, "other")],
                     self.rows[:-1], self.rows[1:], self.rows + duplicate]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.resolve(rows)


class DeliveryTests(unittest.TestCase):
    def test_native_subscription_claim_and_replay(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE subscription(thread TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE edition(day INTEGER PRIMARY KEY, thread TEXT, receipt TEXT)")
        self.assertFalse(pattymas._claim(db, 8, "group"))
        db.execute("INSERT INTO subscription VALUES ('group')")
        self.assertFalse(pattymas._claim(db, 8, "other"))
        self.assertTrue(pattymas._claim(db, 8, "group"))
        self.assertFalse(pattymas._claim(db, 8, "group"))

    def test_receipts_require_exact_thread_content_and_success(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "chat.db"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE chat(chat_identifier TEXT, service_name TEXT);
                CREATE TABLE message(is_from_me INT, is_sent INT, error INT, text TEXT, attributedBody BLOB);
                CREATE TABLE chat_message_join(chat_id INT, message_id INT);
                CREATE TABLE attachment(filename TEXT, transfer_state INT);
                CREATE TABLE message_attachment_join(message_id INT, attachment_id INT);
                INSERT INTO chat VALUES ('group','iMessage'), ('other','iMessage');
                INSERT INTO message VALUES (1,1,0,'episode',NULL), (1,1,0,NULL,NULL), (1,1,25,'failed',NULL);
                INSERT INTO chat_message_join VALUES (1,1),(1,2),(1,3);
                INSERT INTO attachment VALUES ('/private/fresh-file.png',4);
                INSERT INTO message_attachment_join VALUES (2,1);
            """)
            db.close()
            with patch("davosbot.imessage", SimpleNamespace(_get_db=lambda: sqlite3.connect(path)), create=True), patch("time.sleep"):
                self.assertTrue(pattymas._confirmed("group", 0, filename="fresh-file.png"))
                self.assertTrue(pattymas._confirmed("group", 0, body="episode"))
                self.assertFalse(pattymas._confirmed("other", 0, filename="fresh-file.png"))
                self.assertFalse(pattymas._confirmed("group", 0, body="failed"))
                self.assertFalse(pattymas._confirmed("group", 1, body="episode"))
