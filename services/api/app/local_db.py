"""Full SQLite persistence for real multi-user accounts, unique @usernames, DMs, messages & blocks.

Every real user registration, message request, DM acceptance, chat message, block, and
notification is persisted to disk (`ASCEND_LOCAL_DB`, default `ascend_local.db`) so real
users never lose their accounts or chat history across server restarts or Fly.io sleeps.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Any

DB_PATH = Path(os.getenv("ASCEND_LOCAL_DB", str(Path(__file__).resolve().parents[1] / "ascend_local.db")))
_HANDLE_RE = re.compile(r"^[a-z0-9_.-]{3,30}$")


def normalize_handle(raw: str) -> str:
    h = raw.strip().lstrip("@").lower()
    if not _HANDLE_RE.match(h):
        raise ValueError("INVALID_USERNAME_HANDLE")
    return h


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${dk}"


def verify_password(password: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt, expected = stored.split("$", 1)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return hmac.compare_digest(dk, expected)


class LocalPersistence:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.execute("pragma journal_mode=WAL")
        self._init_schema()

    def _init_schema(self):
        self.conn.executescript(
            """
            create table if not exists users (
              id text primary key,
              email text unique not null,
              handle text unique,
              username text not null,
              password_hash text not null,
              college text not null default '',
              skills_json text not null default '{}',
              target_skills_json text not null default '{}',
              goals_json text not null default '{"win":0.5,"learn":0.5}',
              level integer not null default 1,
              is_demo integer not null default 0,
              created_at text not null
            );

            create table if not exists conversations (
              id text primary key,
              kind text not null,
              status text not null,
              created_by text not null default '',
              event_id text,
              team_id text
            );

            create table if not exists conversation_members (
              conversation_id text not null,
              user_id text not null,
              primary key (conversation_id, user_id)
            );

            create table if not exists messages (
              id integer primary key autoincrement,
              conversation_id text not null,
              sender_id text not null,
              body text not null,
              client_id text not null,
              created_at text not null,
              unique (sender_id, client_id)
            );
            create index if not exists idx_messages_conv on messages (conversation_id, id);

            create table if not exists blocks (
              blocker_id text not null,
              blocked_id text not null,
              primary key (blocker_id, blocked_id)
            );

            create table if not exists notifications (
              id text primary key,
              user_id text not null,
              type text not null,
              payload_json text not null,
              created_at text not null
            );
            """
        )
        # Backwards-compatible column migration for existing DB files
        cols = {r[1] for r in self.conn.execute("pragma table_info(users)")}
        if "handle" not in cols:
            self.conn.execute("alter table users add column handle text")
            self.conn.execute("create unique index if not exists idx_users_handle on users(handle)")
        if "is_demo" not in cols:
            self.conn.execute("alter table users add column is_demo integer not null default 0")
        self.conn.commit()

    # ------------------------------------------------------------------ users
    def create_user(
        self, uid: str, email: str, handle: str, username: str, password: str,
        college: str, skills: dict[str, float], target_skills: dict[str, float],
        goals: dict[str, float], level: int, created_at: str, is_demo: bool = False,
    ):
        self.conn.execute(
            """
            insert into users (id, email, handle, username, password_hash, college,
                               skills_json, target_skills_json, goals_json, level, is_demo, created_at)
            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, email.lower().strip(), handle, username.strip(), hash_password(password), college,
             json.dumps(skills), json.dumps(target_skills), json.dumps(goals), level,
             1 if is_demo else 0, created_at),
        )
        self.conn.commit()

    def update_profile(
        self, uid: str, username: str, college: str,
        skills: dict[str, float], target_skills: dict[str, float], goals: dict[str, float], level: int,
    ):
        self.conn.execute(
            """
            update users set username=?, college=?, skills_json=?, target_skills_json=?, goals_json=?, level=?
            where id=?
            """,
            (username, college, json.dumps(skills), json.dumps(target_skills), json.dumps(goals), level, uid),
        )
        self.conn.commit()

    def _row_to_user(self, r) -> dict[str, Any]:
        return {
            "id": r[0], "email": r[1], "handle": r[2] or r[0], "username": r[3],
            "password_hash": r[4], "college": r[5], "skills": json.loads(r[6]),
            "target_skills": json.loads(r[7]), "goals": json.loads(r[8]),
            "level": r[9], "is_demo": bool(r[10]),
        }

    def get_user_by_email_or_handle(self, identifier: str) -> dict[str, Any] | None:
        ident = identifier.strip().lstrip("@").lower()
        cur = self.conn.execute(
            """
            select id, email, handle, username, password_hash, college,
                   skills_json, target_skills_json, goals_json, level, is_demo
              from users where email = ? or handle = ?
            """,
            (ident, ident),
        )
        row = cur.fetchone()
        return self._row_to_user(row) if row else None

    def get_user_by_handle(self, handle: str) -> dict[str, Any] | None:
        cur = self.conn.execute(
            """
            select id, email, handle, username, password_hash, college,
                   skills_json, target_skills_json, goals_json, level, is_demo
              from users where handle = ?
            """,
            (handle.strip().lstrip("@").lower(),),
        )
        row = cur.fetchone()
        return self._row_to_user(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        cur = self.conn.execute(
            """
            select id, email, handle, username, password_hash, college,
                   skills_json, target_skills_json, goals_json, level, is_demo
              from users
            """
        )
        return [self._row_to_user(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------ conversations & messages
    def save_conversation(
        self, cid: str, kind: str, status: str, created_by: str,
        members: set[str], event_id: str | None = None, team_id: str | None = None,
    ):
        self.conn.execute(
            """
            insert into conversations (id, kind, status, created_by, event_id, team_id)
            values (?, ?, ?, ?, ?, ?)
            on conflict(id) do update set status = excluded.status
            """,
            (cid, kind, status, created_by, event_id, team_id),
        )
        for m in members:
            self.conn.execute(
                "insert or ignore into conversation_members (conversation_id, user_id) values (?, ?)",
                (cid, m),
            )
        self.conn.commit()

    def load_conversations(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "select id, kind, status, created_by, event_id, team_id from conversations"
        ).fetchall()
        out = []
        for cid, kind, status, created_by, event_id, team_id in rows:
            mems = {
                r[0] for r in self.conn.execute(
                    "select user_id from conversation_members where conversation_id = ?", (cid,)
                ).fetchall()
            }
            out.append({
                "id": cid, "kind": kind, "status": status, "created_by": created_by,
                "event_id": event_id, "team_id": team_id, "members": mems,
            })
        return out

    def insert_message(self, conv_id: str, sender_id: str, body: str, client_id: str, created_at: str) -> dict[str, Any]:
        existing = self.conn.execute(
            "select id, conversation_id, sender_id, body, client_id, created_at from messages where sender_id=? and client_id=?",
            (sender_id, client_id),
        ).fetchone()
        if existing:
            return {
                "id": existing[0], "conversation_id": existing[1], "sender_id": existing[2],
                "body": existing[3], "client_id": existing[4], "created_at": existing[5],
            }
        cur = self.conn.execute(
            "insert into messages (conversation_id, sender_id, body, client_id, created_at) values (?, ?, ?, ?, ?)",
            (conv_id, sender_id, body, client_id, created_at),
        )
        self.conn.commit()
        return {
            "id": int(cur.lastrowid), "conversation_id": conv_id, "sender_id": sender_id,
            "body": body, "client_id": client_id, "created_at": created_at,
        }

    def load_messages(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "select id, conversation_id, sender_id, body, client_id, created_at from messages order by id asc"
        ).fetchall()
        return [
            {"id": r[0], "conversation_id": r[1], "sender_id": r[2],
             "body": r[3], "client_id": r[4], "created_at": r[5]}
            for r in rows
        ]

    # ------------------------------------------------------------------ blocks & notifications
    def save_block(self, blocker_id: str, blocked_id: str):
        self.conn.execute(
            "insert or ignore into blocks (blocker_id, blocked_id) values (?, ?)",
            (blocker_id, blocked_id),
        )
        self.conn.commit()

    def load_blocks(self) -> list[tuple[str, str]]:
        return self.conn.execute("select blocker_id, blocked_id from blocks").fetchall()

    def save_notification(self, nid: str, user_id: str, ntype: str, payload: dict[str, Any], created_at: str):
        self.conn.execute(
            "insert or ignore into notifications (id, user_id, type, payload_json, created_at) values (?, ?, ?, ?, ?)",
            (nid, user_id, ntype, json.dumps(payload), created_at),
        )
        self.conn.commit()

    def load_notifications(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "select id, user_id, type, payload_json, created_at from notifications order by created_at asc"
        ).fetchall()
        return [
            {"id": r[0], "user_id": r[1], "type": r[2], "payload": json.loads(r[3]), "created_at": r[4]}
            for r in rows
        ]
