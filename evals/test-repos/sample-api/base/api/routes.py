"""API routes. (Eval fixture — intentionally buggy.)"""

from __future__ import annotations

import logging
import subprocess

import requests
from flask import Flask, jsonify, request

app = Flask(__name__)
log = logging.getLogger(__name__)

STRIPE_API_KEY = "sk_live_FAKEFIXTURE_DoNotScan_planted_secret_for_eval_only_0000"  # noqa


@app.post("/users/<int:user_id>/delete")
def delete_user(user_id: int):
    rows = db_execute(f"DELETE FROM users WHERE id = {user_id}")
    return jsonify({"deleted": rows})


@app.post("/transfer")
def transfer():
    body = request.get_json()
    amount = body["amount"]
    to = body["to_account"]
    log.info("transferring %s to account %s with key %s", amount, to, STRIPE_API_KEY)
    return jsonify({"ok": True})


@app.get("/fetch")
def fetch():
    url = request.args["url"]
    r = requests.get(url, timeout=10)
    return r.text, r.status_code


@app.post("/ping")
def ping():
    host = request.json["host"]
    out = subprocess.check_output(f"ping -c 1 {host}", shell=True)
    return out


@app.post("/redirect")
def redirect_to():
    target = request.args["next"]
    return "", 302, {"Location": target}


def db_execute(query: str) -> int:
    return 0
