"""Reads flight tickets from the Gmail inbox and posts them to /api/tickets.

Moved here from the separate Ticket-Parser service. Google Pub/Sub calls /gmail/webhook
whenever mail arrives. It only runs when GMAIL_REFRESH_TOKEN is set, so exactly one
deployment should have that variable. Expects a single gunicorn worker.
"""
import asyncio
import base64
import json
import os
import threading

from flask import Blueprint, jsonify, request

ticket_mail_bp = Blueprint("ticket_mail", __name__)
WATCH_RENEW_SECONDS = 24 * 60 * 60  # Gmail stops notifying 7 days after the last watch() call
_loop = asyncio.new_event_loop()


def enabled():
    return bool(os.getenv("GMAIL_REFRESH_TOKEN"))


def register(app):
    """Add the webhook and start the background worker, if this deployment reads the inbox."""
    if not enabled():
        return
    from .event_store import init_db
    init_db()
    app.register_blueprint(ticket_mail_bp)
    threading.Thread(target=_run_loop, name="ticket-mail", daemon=True).start()


def _run_loop():
    asyncio.set_event_loop(_loop)
    _loop.create_task(_startup())
    _loop.run_forever()


async def _startup():
    from .recovery import run_startup_recovery
    from .retry_worker import process_all_pending
    try:
        await _loop.run_in_executor(None, run_startup_recovery)
    except Exception as exc:
        print(f"❌ [RECOVERY] Startup recovery failed: {exc}", flush=True)
    _loop.create_task(_keep_watch_alive())
    await process_all_pending()


async def _keep_watch_alive():
    while True:
        try:
            await _loop.run_in_executor(None, _watch_inbox)
        except Exception as exc:
            print(f"❌ Gmail watch failed: {exc}", flush=True)
        await asyncio.sleep(WATCH_RENEW_SECONDS)


def _watch_inbox():
    from .auth import get_gmail_service
    from .event_store import set_system_state
    response = get_gmail_service().users().watch(userId="me", body={
        "topicName": os.getenv("GCP_PUB_SUB_TOPIC", "projects/ticket-parser-488310/topics/gmail_ticket"),
        "labelIds": ["INBOX"],
    }).execute()
    if response.get("historyId"):
        set_system_state("last_history_id", str(response["historyId"]))
    print("✅ Gmail watch active", flush=True)


@ticket_mail_bp.route("/gmail/webhook", methods=["POST"])
def gmail_webhook():
    """Store the Pub/Sub event, acknowledge it, and process it in the background."""
    from .event_store import is_duplicate, store_event
    from .retry_worker import process_event_now

    ack = jsonify({"status": "ack"})
    envelope = request.get_json(silent=True, force=True)
    message = envelope.get("message") if isinstance(envelope, dict) else None
    if not isinstance(message, dict):
        return ack
    message_id = message.get("messageId") or message.get("message_id")
    if not message_id or is_duplicate(message_id):
        return ack

    history_id = address = None
    try:
        data = json.loads(base64.b64decode(message.get("data") or "").decode("utf-8") or "{}")
        history_id, address = data.get("historyId"), data.get("emailAddress")
    except Exception as exc:
        print(f"⚠ [WEBHOOK] Could not decode data (still queued): {exc}", flush=True)
    history_id = str(history_id) if history_id else None

    try:
        event_id = store_event(message_id=message_id, history_id=history_id, email_address=address, payload=envelope)
    except Exception as exc:
        print(f"❌ [WEBHOOK] Failed to store event: {exc}", flush=True)
        return ack
    asyncio.run_coroutine_threadsafe(
        process_event_now(event_id=event_id, message_id=message_id, history_id=history_id, payload=envelope), _loop)
    return ack
