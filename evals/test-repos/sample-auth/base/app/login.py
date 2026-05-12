"""User login. (Eval fixture — intentionally buggy.)"""

import hashlib
import os
import sqlite3


def get_db():
    return sqlite3.connect("users.db")


def hash_password(pw: str) -> str:
    return hashlib.md5(pw.encode()).hexdigest()


def login(username: str, password: str) -> bool:
    conn = get_db()
    cur = conn.cursor()
    query = f"SELECT password_hash FROM users WHERE username = '{username}'"
    cur.execute(query)
    row = cur.fetchone()
    if row is None:
        return False
    return row[0] == hash_password(password)


def reset_password(username: str, new_password: str) -> None:
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "UPDATE users SET password_hash = ? WHERE username = ?",
        (hash_password(new_password), username),
    )
    conn.commit()


def read_avatar(username: str) -> bytes:
    path = os.path.join("/var/avatars", username)
    with open(path, "rb") as f:
        return f.read()
