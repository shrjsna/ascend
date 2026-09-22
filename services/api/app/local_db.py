"""Lightweight SQLite persistence for local multi-user mode (zero external setup).

Stores registered users (salted PBKDF2 password hashes), profiles, events, RSVPs, teams,
join requests, conversations, messages, blocks, consents, work markers, and notifications
so real users keep their accounts and chats across restarts. When DATABASE_URL is set,
Supabase Postgres + RLS takes over.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from pathlib import Path
from typing import Any

DB_PATH = Path(os.getenv("ASCEND_LOCAL_DB", str(Path(__file__).resolve().parents[1] / "ascend_local.db")))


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
    def __init__(self, path: Path = DB_PATH):
        self.path = path
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.execute(
            """
            create table if not exists users (
              id text primary key,
              email text unique not null,
              username text not null,
              password_hash text not null,
              college text not null default '',
              skills_json text not null default '{}',
              target_skills_json text not null default '{}',
              goals_json text not null default '{"win":0.5,"learn":0.5}',
              level integer not null default 1,
              created_at text not null
            )
            """
        )
        self.conn.execute(
            """
            create table if not exists kv_snapshots (
              key text primary key,
              value_json text not null
            )
            """
        )
        self.conn.commit()

    def create_user(
        self, uid: str, email: str, username: str, password: str,
        college: str, skills: dict[str, float], target_skills: dict[str, float],
        goals: dict[str, float], level: int, created_at: str,
    ):
        self.conn.execute(
            """
            insert into users (id, email, username, password_hash, college, skills_json, target_skills_json, goals_json, level, created_at)
            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, email.lower().strip(), username.strip(), hash_password(password), college,
             json.dumps(skills), json.dumps(target_skills), json.dumps(goals), level, created_at),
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

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        cur = self.conn.execute(
            "select id, email, username, password_hash, college, skills_json, target_skills_json, goals_json, level from users where email=?",
            (email.lower().strip(),),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {
            "id": row[0], "email": row[1], "username": row[2], "password_hash": row[3],
            "college": row[4], "skills": json.loads(row[5]), "target_skills": json.loads(row[6]),
            "goals": json.loads(row[7]), "level": row[8],
        }

    def list_users(self) -> list[dict[str, Any]]:
        cur = self.conn.execute(
            "select id, email, username, college, skills_json, target_skills_json, goals_json, level from users"
        )
        return [
            {
                "id": r[0], "email": r[1], "username": r[2], "college": r[3],
                "skills": json.loads(r[4]), "target_skills": json.loads(r[5]),
                "goals": json.loads(r[6]), "level": r[7],
            }
            for r in cur.fetchall()
        ]
