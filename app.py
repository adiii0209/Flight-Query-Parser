import os
if os.name == "nt":
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "C:\\pw-browsers")
else:
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "0")
import gzip as gzip_lib
import json
import uuid
import requests
import base64
import io
import ssl
import smtplib
import subprocess
import sys
import tempfile
import time as time_module
from email.message import EmailMessage
from flask import Flask, request, jsonify, render_template, render_template_string, session, redirect, url_for, send_file, send_from_directory, Response, stream_with_context
from dotenv import load_dotenv
try:
    from flask_session import Session
except Exception:
    Session = None
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text, cast, String as SAString, func
from sqlalchemy.orm import defer, joinedload, load_only, selectinload
from sqlalchemy.orm.exc import StaleDataError
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import date, datetime, time, timedelta
from functools import wraps
from time import perf_counter
import hashlib
from query_parser import extract_flight, extract_multiple_flights
from models import (
    User, Customer, Itinerary, Ticket, TicketRead, Aggregator, LedgerEntry,
    TicketOperation, OperationLedgerLink, BookingGroup, FareRule,
    OwnershipTrip, OwnershipSubtask, OwnershipReminder, OwnershipTaskTemplate,
    OwnershipTaskTemplateItem, OwnershipEmployee, OwnershipSyncState, OwnershipRealtimeEvent,
    TicketProcessingBatch, PnrMergeDismissal,
)
from trip_compare import flight_differences
from extensions import db
from cache_backend import DashboardCache
try:
    from simple_websocket import Server as WebSocketServer, ConnectionClosed as WebSocketConnectionClosed
except Exception:
    WebSocketServer = None
    WebSocketConnectionClosed = Exception
    # Triggered reload

import gspread
from google.oauth2.service_account import Credentials
import re
import threading
import queue
import asyncio
import hashlib
import pytz
from collections import OrderedDict
from copy import deepcopy
from urllib.parse import urlparse
from werkzeug.utils import secure_filename
from flight_duration_validator import annotate_segments_with_duration_warnings
from mappings import AIRLINE_CODES, AIRPORT_CODES, AIRPORT_TZ_MAP, AIRPORT_GEO, CITY_ALIASES
from airport_matching import normalize_segment_airports

import pytesseract
try:
    import redis
except Exception:
    redis = None
try:
    import pdf417gen
except Exception:
    pdf417gen = None
try:
    from playwright.async_api import async_playwright
except Exception:
    async_playwright = None
try:
    from playwright.sync_api import sync_playwright
except Exception:
    sync_playwright = None

load_dotenv()
app = Flask(__name__)

from routes.auth import auth_bp, login_required, role_required, org_type_required, get_org_scope
from routes.rbac import rbac_bp


def _annotate_segment_duration_warnings(segments, clone=True):
    try:
        return annotate_segments_with_duration_warnings(
            segments,
            logger=app.logger,
            clone=clone,
        )
    except Exception:
        app.logger.exception("Failed to annotate segment duration warnings")
        return _clone_json(segments) if clone else (segments or [])

def _normalize_database_uri(database_url):
    if not database_url:
        return database_url
    database_url = database_url.strip()
    if database_url.startswith("postgres://"):
        database_url = "postgresql://" + database_url[len("postgres://"):]

    has_psycopg3 = False
    try:
        import psycopg  # noqa: F401
        has_psycopg3 = True
    except ImportError:
        pass

    has_psycopg2 = False
    try:
        import psycopg2  # noqa: F401
        has_psycopg2 = True
    except ImportError:
        pass

    if database_url.startswith("postgresql+psycopg://") or database_url.startswith("postgresql+psycopg3://"):
        prefix_len = len("postgresql+psycopg://") if database_url.startswith("postgresql+psycopg://") else len("postgresql+psycopg3://")
        rest = database_url[prefix_len:]
        if not has_psycopg3 and has_psycopg2:
            return "postgresql+psycopg2://" + rest
        return "postgresql+psycopg://" + rest

    if database_url.startswith("postgresql+psycopg2://"):
        rest = database_url[len("postgresql+psycopg2://"):]
        if not has_psycopg2 and has_psycopg3:
            return "postgresql+psycopg://" + rest
        return database_url

    if database_url.startswith("postgresql://"):
        rest = database_url[len("postgresql://"):]
        if not has_psycopg2 and has_psycopg3:
            return "postgresql+psycopg://" + rest
        return database_url

    return database_url


def _resolve_database_uri():
    database_url = (os.getenv("DATABASE_URL") or "").strip()
    if database_url:
        return _normalize_database_uri(database_url)

    railway_volume_path = (os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or os.getenv("DB_STORAGE_PATH") or "").strip()
    if railway_volume_path:
        os.makedirs(railway_volume_path, exist_ok=True)
        return f"sqlite:///{os.path.join(railway_volume_path, 'app.db').replace(os.sep, '/')}"

    instance_db_path = os.path.join(app.instance_path, "app.db")
    os.makedirs(app.instance_path, exist_ok=True)
    return f"sqlite:///{instance_db_path.replace(os.sep, '/')}"

app.config["SQLALCHEMY_DATABASE_URI"] = _resolve_database_uri()
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "pool_recycle": 300,
    "pool_size": 5,
    "max_overflow": 25,  # one worker now serves what two did (2 x 15 connections)
    "pool_timeout": 30
}
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "your-secret-key-change-in-production")
app.config["SESSION_PERMANENT"] = True
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=max(int(os.getenv("SESSION_LIFETIME_DAYS", "30") or 30), 1))
app.config["SESSION_USE_SIGNER"] = True
app.config["SESSION_KEY_PREFIX"] = os.getenv("SESSION_KEY_PREFIX", "flight-query-session:")
app.config["SESSION_COOKIE_NAME"] = os.getenv("SESSION_COOKIE_NAME", "flight_query_session")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = os.getenv("SESSION_COOKIE_SAMESITE", "Lax")
app.config["SESSION_COOKIE_SECURE"] = os.getenv("SESSION_COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes", "on"}
app.config["SESSION_REFRESH_EACH_REQUEST"] = True
# 🔐 Shared secret for ticket parser
API_KEY ="timetours@1978"

UPLOAD_FOLDER = "uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
RENDER_CACHE_FOLDER = os.path.join(UPLOAD_FOLDER, "render_cache")
os.makedirs(RENDER_CACHE_FOLDER, exist_ok=True)

db.init_app(app)


def _configure_server_side_session(flask_app):
    if Session is None:
        return

    redis_url = (os.getenv("REDIS_URL") or "").strip()
    redis_client = None
    if redis_url and redis is not None:
        try:
            redis_client = redis.Redis.from_url(
                redis_url,
                socket_connect_timeout=1,
                socket_timeout=1,
                retry_on_timeout=True,
                health_check_interval=30,
            )
            redis_client.ping()
        except Exception:
            redis_client = None

    if redis_client is not None:
        flask_app.config["SESSION_TYPE"] = "redis"
        flask_app.config["SESSION_REDIS"] = redis_client
    else:
        session_dir = os.path.join(tempfile.gettempdir(), "flight-query-parser-sessions")
        os.makedirs(session_dir, exist_ok=True)
        flask_app.config["SESSION_TYPE"] = "filesystem"
        flask_app.config["SESSION_FILE_DIR"] = session_dir
        flask_app.config["SESSION_FILE_THRESHOLD"] = 500

    Session(flask_app)


_configure_server_side_session(app)


@app.after_request
def _gzip_response(response):
    accept_encoding = (request.headers.get("Accept-Encoding") or "").lower()
    if "gzip" not in accept_encoding:
        return response
    if response.status_code < 200 or response.status_code >= 300:
        return response
    if response.direct_passthrough or response.is_streamed:
        return response
    if response.headers.get("Content-Encoding"):
        return response

    mimetype = (response.mimetype or "").lower()
    if mimetype not in {
        "application/json",
        "text/html",
        "text/plain",
        "text/css",
        "text/javascript",
        "application/javascript",
    }:
        return response

    payload = response.get_data()
    if not payload or len(payload) < _GZIP_MIN_BYTES:
        return response

    compressed = gzip_lib.compress(payload, compresslevel=6)
    if len(compressed) >= len(payload):
        return response

    response.set_data(compressed)
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Content-Length"] = str(len(compressed))
    vary = response.headers.get("Vary")
    response.headers["Vary"] = "Accept-Encoding" if not vary else f"{vary}, Accept-Encoding"
    return response

_playwright_runtime = None
_playwright_browser = None
_playwright_lock = threading.Lock()
_playwright_task_queue = queue.Queue(maxsize=12)
_playwright_worker_started = False
_playwright_install_attempted = False
_render_cache = OrderedDict()
_render_cache_lock = threading.Lock()
_render_cache_max = 20
_render_jobs = {}
_render_jobs_lock = threading.Lock()
_render_preview_store = {}
_render_preview_lock = threading.Lock()
_PLAYWRIGHT_RENDER_SCALE = 2
_PLAYWRIGHT_NAV_TIMEOUT_MS = 4500
_PLAYWRIGHT_READY_TIMEOUT_MS = 3000
_PLAYWRIGHT_ELEMENT_TIMEOUT_MS = 1800
_PLAYWRIGHT_QUEUE_WAIT_SECONDS = 6
_PLAYWRIGHT_RENDER_RETRIES = 2
_PLAYWRIGHT_EXTERNAL_ALLOWLIST = {"fonts.googleapis.com", "fonts.gstatic.com"}
_PLAYWRIGHT_ABORT_RESOURCE_TYPES = {"media", "websocket", "eventsource", "manifest"}
_PLAYWRIGHT_LAUNCH_ARGS = [
    "--headless=new",
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-zygote",
    "--single-process",
    "--disable-background-networking",
    "--disable-background-timer-throttling",
    "--disable-breakpad",
    "--disable-component-update",
    "--disable-default-apps",
    "--disable-extensions",
    "--disable-features=Translate,BackForwardCache,AcceptCHFrame,MediaRouter,OptimizationHints",
    "--disable-hang-monitor",
    "--disable-ipc-flooding-protection",
    "--disable-popup-blocking",
    "--disable-renderer-backgrounding",
    "--force-color-profile=srgb",
    "--metrics-recording-only",
    "--mute-audio",
    "--no-first-run",
    "--password-store=basic",
    "--use-mock-keychain",
    "--font-render-hinting=medium",
]
_TICKET_PROCESSING_TTL_SECONDS = 60 * 10
_TICKET_PROCESSING_MIN_VISIBLE_SECONDS = 6
_ticket_dashboard_streams = {}
_ticket_dashboard_streams_lock = threading.Lock()
_ticket_receive_lock = threading.Lock()
_dashboard_cache = DashboardCache(
    redis_url=os.getenv("REDIS_URL"),
    prefix=os.getenv("CACHE_PREFIX", "flight-query-parser"),
)
_TICKETS_LIST_CACHE_TTL_SECONDS = max(int(os.getenv("TICKETS_LIST_CACHE_TTL_SECONDS", "30") or 30), 1)
_TICKET_DETAIL_CACHE_TTL_SECONDS = max(int(os.getenv("TICKET_DETAIL_CACHE_TTL_SECONDS", "45") or 45), 1)
_TICKET_NOTIFICATIONS_CACHE_TTL_SECONDS = max(int(os.getenv("TICKET_NOTIFICATIONS_CACHE_TTL_SECONDS", "15") or 15), 1)
_GZIP_MIN_BYTES = max(int(os.getenv("GZIP_MIN_BYTES", "1024") or 1024), 256)


def _json_value(value, default=None):
    if value is None:
        return default() if callable(default) else default
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return default() if callable(default) else default
        try:
            return json.loads(stripped)
        except (TypeError, ValueError):
            return default() if callable(default) else default
    return value


def _json_list(value):
    parsed = _json_value(value, list)
    return parsed if isinstance(parsed, list) else []


def _json_dict(value):
    parsed = _json_value(value, dict)
    return parsed if isinstance(parsed, dict) else {}
_TICKETS_DUPLICATES_CACHE_TTL_SECONDS = max(int(os.getenv("TICKETS_DUPLICATES_CACHE_TTL_SECONDS", "20") or 20), 1)
_TICKETS_MERGED_HISTORY_CACHE_TTL_SECONDS = max(int(os.getenv("TICKETS_MERGED_HISTORY_CACHE_TTL_SECONDS", "30") or 30), 1)
_OWNERSHIP_CACHE_TTL_SECONDS = max(int(os.getenv("OWNERSHIP_CACHE_TTL_SECONDS", "120") or 120), 5)
_ownership_streams = set()
_ownership_streams_lock = threading.Lock()
_ownership_reminder_lock = threading.Lock()
_ownership_reminder_worker_start_lock = threading.Lock()
_ownership_reminder_thread_started = False
_OWNERSHIP_REMINDER_SCAN_SECONDS = max(int(os.getenv("OWNERSHIP_REMINDER_SCAN_SECONDS", "60") or 60), 10)
_OWNERSHIP_REMINDER_INITIAL_DELAY_SECONDS = max(int(os.getenv("OWNERSHIP_REMINDER_INITIAL_DELAY_SECONDS", "5") or 5), 0)
_OWNERSHIP_REDIS_CHANNEL = os.getenv("OWNERSHIP_REDIS_CHANNEL", "ownership-events")
_OWNERSHIP_SERVER_INSTANCE_ID = (os.getenv("OWNERSHIP_SERVER_INSTANCE_ID") or uuid.uuid4().hex).strip()
_OWNERSHIP_SMTP_HOST = (os.getenv("OWNERSHIP_SMTP_HOST") or "").strip()
_OWNERSHIP_SMTP_PORT = max(int(os.getenv("OWNERSHIP_SMTP_PORT", "587") or 587), 1)
_OWNERSHIP_SMTP_USERNAME = (os.getenv("OWNERSHIP_SMTP_USERNAME") or "").strip()
_OWNERSHIP_SMTP_PASSWORD = os.getenv("OWNERSHIP_SMTP_PASSWORD") or ""
_OWNERSHIP_SMTP_FROM = (os.getenv("OWNERSHIP_SMTP_FROM") or os.getenv("OWNERSHIP_SMTP_USERNAME") or "").strip()
_OWNERSHIP_SMTP_USE_TLS = (os.getenv("OWNERSHIP_SMTP_USE_TLS", "true") or "true").strip().lower() in {"1", "true", "yes", "on"}
_OWNERSHIP_SMTP_USE_SSL = (os.getenv("OWNERSHIP_SMTP_USE_SSL", "false") or "false").strip().lower() in {"1", "true", "yes", "on"}
_OWNERSHIP_SMTP_TIMEOUT = max(int(os.getenv("OWNERSHIP_SMTP_TIMEOUT", "10") or 10), 1)
_OWNERSHIP_REMINDER_RECIPIENTS = ["mail@timetours.in"] + [
    recipient.strip()
    for recipient in (os.getenv("OWNERSHIP_REMINDER_RECIPIENTS") or "").split(",")
    if recipient.strip() and recipient.strip().lower() != "mail@timetours.in"
]
_OWNERSHIP_EVENT_RETENTION_SECONDS = max(int(os.getenv("OWNERSHIP_EVENT_RETENTION_SECONDS", str(7 * 24 * 3600)) or (7 * 24 * 3600)), 3600)
_OWNERSHIP_EVENT_PRUNE_INTERVAL_SECONDS = max(int(os.getenv("OWNERSHIP_EVENT_PRUNE_INTERVAL_SECONDS", "300") or 300), 60)
_OWNERSHIP_EVENT_PRUNE_BATCH_SIZE = max(int(os.getenv("OWNERSHIP_EVENT_PRUNE_BATCH_SIZE", "2000") or 2000), 100)
_ownership_cache_version_state = {"value": None, "lock": threading.Lock(), "last_sync_at": 0.0}
_ownership_event_prune_state = {"last_prune_at": 0.0}

# Register API v2 Blueprint
# Register API v2 Blueprint
from routes_v2 import api_v2
from extensions_v2 import db_session, upgrade_itinerary_json_columns_for_postgres as upgrade_v2_itinerary_json_columns
from ocr import ocr_bp
app.register_blueprint(api_v2)
app.register_blueprint(ocr_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(rbac_bp)
from hotel_offers import hotel_offers_bp
app.register_blueprint(hotel_offers_bp)
from hr import hr_bp
app.register_blueprint(hr_bp)
from project_routes import projects_bp
app.register_blueprint(projects_bp)
import ticket_mail
ticket_mail.register(app)  # Gmail ticket inbox; does nothing without GMAIL_REFRESH_TOKEN
# elevate.timetours.in and reviews.timetours.in are served from this process too.
from sites import SiteRouter
app.wsgi_app = SiteRouter(app.wsgi_app)

@app.teardown_appcontext
def shutdown_session(exception=None):
    db_session.remove()


@app.before_request
def _keep_session_persistent():
    session.permanent = True
    _ensure_ownership_reminder_worker()

# ==================== AUTHENTICATION DECORATOR ====================



# ==================== ROUTES ====================

@app.route("/")
@login_required
def home():
    """Serve the main HTML page"""
    return render_template('index.html')


@app.route("/icons/<path:filename>")
def serve_icon_file(filename):
    return send_from_directory("icons", filename)


@app.route("/resort.png")
def serve_resort_image():
    return send_from_directory(os.path.dirname(os.path.abspath(__file__)), "resort.png")


def _render_log(level, message, **kwargs):
    details = " ".join(f"{key}={value}" for key, value in kwargs.items() if value is not None)
    suffix = f" {details}" if details else ""
    print(f"[{level}] {message}{suffix}")


def _should_abort_playwright_request(route, allowed_origin):
    pw_request = route.request
    if pw_request.resource_type in _PLAYWRIGHT_ABORT_RESOURCE_TYPES:
        return True

    parsed = urlparse(pw_request.url)
    request_origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    if not request_origin or request_origin == allowed_origin:
        return False
    if parsed.netloc in _PLAYWRIGHT_EXTERNAL_ALLOWLIST:
        return False
    return pw_request.resource_type not in {"document", "stylesheet", "image", "font"}


async def _get_playwright_browser():
    global _playwright_runtime, _playwright_browser
    if async_playwright is None:
        raise RuntimeError("Playwright async API is not installed on the server.")

    if _playwright_browser and _playwright_browser.is_connected():
        return _playwright_browser

    if _playwright_browser and not _playwright_browser.is_connected():
        _playwright_browser = None

    if _playwright_runtime is None:
        _playwright_runtime = await async_playwright().start()
        print("[INFO] Playwright browsers path:", os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""))

    try:
        _playwright_browser = await _playwright_runtime.chromium.launch(
            headless=True,
            args=_PLAYWRIGHT_LAUNCH_ARGS,
        )
    except Exception as exc:
        message = str(exc)
        if "Executable doesn't exist" in message and not _playwright_install_attempted:
            await _install_playwright_browsers()
            _playwright_browser = await _playwright_runtime.chromium.launch(
                headless=True,
                args=_PLAYWRIGHT_LAUNCH_ARGS,
            )
        else:
            raise

    def _handle_disconnect():
        global _playwright_browser
        _render_log("WARN", "Playwright browser disconnected. Clearing cached browser instance.")
        _playwright_browser = None

    _playwright_browser.on("disconnected", _handle_disconnect)
    return _playwright_browser


async def _reset_playwright_browser():
    global _playwright_browser, _playwright_runtime
    old_browser = _playwright_browser
    _playwright_browser = None
    if old_browser:
        try:
            await old_browser.close()
        except Exception:
            pass
    if _playwright_runtime:
        try:
            await _playwright_runtime.stop()
        except Exception:
            pass
        _playwright_runtime = None


async def _install_playwright_browsers():
    global _playwright_install_attempted
    if _playwright_install_attempted:
        return
    _playwright_install_attempted = True
    loop = asyncio.get_running_loop()
    cmd = [sys.executable, "-m", "playwright", "install", "chromium"]
    print("[INFO] Playwright browsers missing. Installing:", " ".join(cmd))

    def _run():
        return subprocess.run(cmd, capture_output=True, text=True)

    result = await loop.run_in_executor(None, _run)
    if result.stdout:
        print("[INFO] Playwright install stdout:", result.stdout.strip())
    if result.stderr:
        print("[WARN] Playwright install stderr:", result.stderr.strip())
    if result.returncode != 0:
        raise RuntimeError("Playwright install failed with exit code " + str(result.returncode))


async def _playwright_render_loop():
    loop = asyncio.get_running_loop()
    while True:
        task = await loop.run_in_executor(None, _playwright_task_queue.get)
        if task is None:
            _playwright_task_queue.task_done()
            break

        context = None
        page = None
        try:
            last_exc = None
            for render_attempt in range(_PLAYWRIGHT_RENDER_RETRIES):
                task_started_at = datetime.utcnow().timestamp()
                browser = await _get_playwright_browser()
                try:
                    context = await browser.new_context(
                        viewport={"width": task["viewport_width"], "height": task.get("viewport_height", 960)},
                        device_scale_factor=_PLAYWRIGHT_RENDER_SCALE,
                        color_scheme="light",
                        service_workers="block",
                        reduced_motion="reduce",
                    )
                except Exception as exc:
                    if "Target page, context or browser has been closed" not in str(exc):
                        raise
                    _render_log("WARN", "Browser context creation failed. Resetting Playwright browser and retrying once.")
                    await _reset_playwright_browser()
                    browser = await _get_playwright_browser()
                    context = await browser.new_context(
                        viewport={"width": task["viewport_width"], "height": task.get("viewport_height", 960)},
                        device_scale_factor=_PLAYWRIGHT_RENDER_SCALE,
                        color_scheme="light",
                        service_workers="block",
                        reduced_motion="reduce",
                    )
                try:
                    page = await context.new_page()
                    page.set_default_timeout(_PLAYWRIGHT_NAV_TIMEOUT_MS)
                    allowed_origin = "{uri.scheme}://{uri.netloc}".format(uri=urlparse(task["page_url"]))

                    async def _route_handler(route):
                        if _should_abort_playwright_request(route, allowed_origin):
                            await route.abort()
                        else:
                            await route.continue_()

                    await page.route("**/*", _route_handler)
                    await page.goto(task["page_url"], wait_until="domcontentloaded", timeout=_PLAYWRIGHT_NAV_TIMEOUT_MS)
                    await page.wait_for_function("window.__cardsRenderReady === true", timeout=_PLAYWRIGHT_READY_TIMEOUT_MS)
                    await page.locator(task.get("selector", "#cards")).wait_for(state="visible", timeout=_PLAYWRIGHT_ELEMENT_TIMEOUT_MS)
                    await page.wait_for_function(
                        """
                        (selector) => {
                          const el = document.querySelector(selector);
                          if (!el) return false;
                          const rect = el.getBoundingClientRect();
                          return rect.width > 0 && rect.height > 0;
                        }
                        """,
                        arg=task.get("selector", "#cards"),
                        timeout=_PLAYWRIGHT_ELEMENT_TIMEOUT_MS
                    )
                    await page.evaluate(
                        """
                        async () => {
                          if (document.fonts && document.fonts.ready) {
                            await document.fonts.ready;
                          }
                          await new Promise((resolve) => requestAnimationFrame(resolve));
                          const images = Array.from(document.images || []);
                          await Promise.all(images.map((img) => {
                            if (img.complete) return Promise.resolve();
                            return new Promise((resolve) => {
                              img.addEventListener('load', resolve, { once: true });
                              img.addEventListener('error', resolve, { once: true });
                            });
                          }));
                        }
                        """
                    )
                    image_bytes = await page.locator(task.get("selector", "#cards")).screenshot(
                        type="png",
                        animations="disabled"
                    )
                    task["result"]["image_bytes"] = image_bytes
                    task["result"].pop("error", None)
                    _render_log(
                        "INFO",
                        "Playwright card render succeeded",
                        cache_key=task.get("cache_key", "")[:8],
                        ms=int((datetime.utcnow().timestamp() - task_started_at) * 1000),
                        width=task["viewport_width"],
                        height=task.get("viewport_height", 960),
                    )
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    if render_attempt < (_PLAYWRIGHT_RENDER_RETRIES - 1):
                        _render_log("WARN", "Playwright render pass failed, retrying once", error=exc)
                        await _reset_playwright_browser()
                        continue
                    raise
                finally:
                    if page:
                        try:
                            await page.close()
                        except Exception:
                            pass
                        page = None
                    if context:
                        try:
                            await context.close()
                        except Exception:
                            pass
                        context = None
            if last_exc is not None:
                raise last_exc
        except Exception as exc:
            task["result"]["error"] = exc
        finally:
            try:
                if page:
                    try:
                        await page.close()
                    except Exception:
                        pass
                if context:
                    try:
                        await context.close()
                    except Exception:
                        pass
            finally:
                task["event"].set()
                _playwright_task_queue.task_done()


def _playwright_render_worker():
    try:
        asyncio.run(_playwright_render_loop())
    except Exception:
        print("[ERROR] Playwright render worker failed to start.")
        import traceback
        traceback.print_exc()


def _ensure_playwright_worker():
    global _playwright_worker_started
    with _playwright_lock:
        if _playwright_worker_started:
            return
        worker = threading.Thread(target=_playwright_render_worker, name="playwright-render-worker", daemon=True)
        worker.start()
        _playwright_worker_started = True


def _store_render_cache(cache_key, image_bytes):
    with _render_cache_lock:
        _render_cache[cache_key] = image_bytes
        _render_cache.move_to_end(cache_key)
        while len(_render_cache) > _render_cache_max:
            _render_cache.popitem(last=False)
    try:
        cache_path = os.path.join(RENDER_CACHE_FOLDER, f"{cache_key}.png")
        temp_path = f"{cache_path}.tmp"
        with open(temp_path, "wb") as cache_file:
            cache_file.write(image_bytes)
        os.replace(temp_path, cache_path)
    except Exception as exc:
        _render_log("WARN", "Failed to persist render cache", cache_key=cache_key[:8], error=exc)


def _get_persisted_render_cache(cache_key):
    cache_path = os.path.join(RENDER_CACHE_FOLDER, f"{cache_key}.png")
    if not os.path.exists(cache_path):
        return None
    try:
        with open(cache_path, "rb") as cache_file:
            image_bytes = cache_file.read()
        with _render_cache_lock:
            _render_cache[cache_key] = image_bytes
            _render_cache.move_to_end(cache_key)
            while len(_render_cache) > _render_cache_max:
                _render_cache.popitem(last=False)
        return image_bytes
    except Exception as exc:
        _render_log("WARN", "Failed to load persisted render cache", cache_key=cache_key[:8], error=exc)
        return None


def _store_render_preview(payload):
    token = uuid.uuid4().hex
    preview_payload = {
        "theme": (payload.get("theme") or "light").strip(),
        "cards_html": payload.get("cards_html") or "",
        "expanded_indices": payload.get("expanded_indices") or [],
        "created_at": datetime.utcnow().timestamp(),
    }
    with _render_preview_lock:
        _render_preview_store[token] = preview_payload
        cutoff = datetime.utcnow().timestamp() - 900
        expired_tokens = [key for key, value in _render_preview_store.items() if value.get("created_at", 0) < cutoff]
        for key in expired_tokens:
            _render_preview_store.pop(key, None)
    return token


def _get_render_preview(token):
    with _render_preview_lock:
        preview_payload = _render_preview_store.get(token)
    if not preview_payload:
        return None
    if preview_payload.get("created_at", 0) < datetime.utcnow().timestamp() - 900:
        with _render_preview_lock:
            _render_preview_store.pop(token, None)
        return None
    return preview_payload


def _resolve_processing_user_id(payload=None):
    payload = payload or {}
    requested_user_id = (payload.get("user_id") or "").strip() if isinstance(payload.get("user_id"), str) else payload.get("user_id")
    if requested_user_id:
        user = User.query.filter_by(id=requested_user_id).first()
        if user:
            return user.id

    username = (payload.get("username") or "").strip()
    if username:
        user = User.query.filter_by(username=username).first()
        if user:
            return user.id

    user = User.query.order_by(User.created_at.asc()).first()
    return user.id if user else None


def _register_ticket_processing_batch(payload):
    user_id = _resolve_processing_user_id(payload)
    if not user_id:
        raise ValueError("No target user found for processing notification.")

    batch_id = str((payload.get("batch_id") or "").strip())
    if not batch_id:
        raise ValueError("batch_id is required.")

    raw_count = payload.get("ticket_count", 0)
    try:
        ticket_count = int(raw_count)
    except (TypeError, ValueError):
        raise ValueError("ticket_count must be an integer.")
    if ticket_count <= 0:
        raise ValueError("ticket_count must be greater than 0.")

    now_ts = datetime.utcnow().timestamp()
    TicketProcessingBatch.query.filter(
        TicketProcessingBatch.updated_at_ts < now_ts - _TICKET_PROCESSING_TTL_SECONDS
    ).delete(synchronize_session=False)
    db.session.merge(TicketProcessingBatch(
        id=f"{user_id}:{batch_id}",
        user_id=str(user_id),
        batch_id=batch_id,
        source=(payload.get("source") or "email").strip() if isinstance(payload.get("source"), str) else "email",
        label=(payload.get("label") or "").strip() if isinstance(payload.get("label"), str) else "",
        ticket_count=ticket_count,
        received_count=0,
        created_at_ts=now_ts,
        updated_at_ts=now_ts,
        visible_until_ts=now_ts + _TICKET_PROCESSING_MIN_VISIBLE_SECONDS,
    ))
    db.session.commit()
    return user_id, batch_id


def _mark_ticket_processing_received(batch_id):
    if not batch_id:
        return
    now_ts = datetime.utcnow().timestamp()
    for batch in TicketProcessingBatch.query.filter_by(batch_id=str(batch_id)).all():
        batch.received_count = (batch.received_count or 0) + 1
        batch.updated_at_ts = now_ts
        batch.visible_until_ts = now_ts + _TICKET_PROCESSING_MIN_VISIBLE_SECONDS
    db.session.commit()


def _end_ticket_processing_batch(batch_id):
    """The parser gave up on this email. Returns the users who were waiting for it."""
    batches = TicketProcessingBatch.query.filter_by(batch_id=str(batch_id)).all()
    user_ids = [batch.user_id for batch in batches]
    for batch in batches:
        db.session.delete(batch)
    db.session.commit()
    return user_ids


def _get_user_ticket_processing_batches(user_id):
    now_ts = datetime.utcnow().timestamp()
    result = []
    rows = TicketProcessingBatch.query.filter(
        TicketProcessingBatch.user_id == str(user_id),
        TicketProcessingBatch.updated_at_ts >= now_ts - _TICKET_PROCESSING_TTL_SECONDS,
    ).order_by(TicketProcessingBatch.created_at_ts.desc()).all()
    for row in rows:
        pending = max(0, (row.ticket_count or 0) - (row.received_count or 0))
        if pending <= 0 and now_ts >= (row.visible_until_ts or 0):
            continue
        result.append({
            "batch_id": row.batch_id,
            "label": row.label,
            "ticket_count": row.ticket_count,
            "pending_count": pending,
            "display_count": pending or row.ticket_count,
            "visible_until_ts": row.visible_until_ts,
        })
    return result


def _dashboard_cache_version_key(user_id, kind):
    return f"ticket-dashboard:version:{kind}:{user_id}"


def _ticket_data_version():
    """Changes whenever a ticket in this organization is added, edited or removed."""
    count, latest = db.session.query(db.func.count(Ticket.id), db.func.max(Ticket.updated_at)).filter(
        Ticket.organization_id == session.get("organization_id")
    ).one()
    return f"{count}:{latest.isoformat() if hasattr(latest, 'isoformat') else latest}"


def _dashboard_cache_version(user_id, kind):
    version = _dashboard_cache.get_int(_dashboard_cache_version_key(user_id, kind), default=1)
    if getattr(_dashboard_cache, "_redis", None) is not None:
        return version
    # Without Redis each worker has its own cache, so key it on what the database holds.
    reads = db.session.query(db.func.count(TicketRead.id), db.func.max(TicketRead.created_at)).filter(
        TicketRead.user_id == user_id
    ).one()
    seen_at = db.session.query(User.last_ticket_seen_at).filter(User.id == user_id).scalar()
    dismissed = db.session.query(db.func.count(PnrMergeDismissal.id)).scalar()
    return f"{version}:{_ticket_data_version()}:{reads[0]}:{reads[1]}:{seen_at}:{dismissed}"


def _dashboard_cache_key(kind, user_id, version, **parts):
    normalized_parts = []
    for key in sorted(parts):
        normalized_parts.append(f"{key}={parts[key]}")
    suffix = ":".join(normalized_parts)
    base = f"ticket-dashboard:{kind}:user:{user_id}:v:{version}"
    return f"{base}:{suffix}" if suffix else base


def _dashboard_cache_get(kind, user_id, **parts):
    version = _dashboard_cache_version(user_id, kind)
    key = _dashboard_cache_key(kind, user_id, version, **parts)
    return _dashboard_cache.get_json(key), key


def _dashboard_cache_set(key, payload, ttl_seconds):
    _dashboard_cache.set_json(key, payload, ttl_seconds)


def _invalidate_ticket_dashboard_cache(user_id, kinds=None):
    if not user_id:
        return None
    target_kinds = list(kinds or [
        "tickets-list",
        "ticket-detail",
        "notifications",
        "duplicates",
        "merged-history",
    ])
    for kind in target_kinds:
        _dashboard_cache.incr(_dashboard_cache_version_key(user_id, kind))
    return True


def _jsonify_dashboard_cache_payload(payload, cache_status, cache_scope):
    response = jsonify(payload)
    response.headers["X-Cache"] = cache_status
    response.headers["X-Cache-Backend"] = _dashboard_cache.backend_name
    response.headers["X-Cache-Scope"] = cache_scope
    return response


def _ticket_notifications_payload(user_id):
    merge_groups = _build_pnr_merge_groups(user_id)
    pending_merges = [g for g in merge_groups if g["merged_ticket_count"] < g["ticket_count"]]
    dup_count = Ticket.query.filter_by(
        duplicate_status="pending",
        **get_org_scope()
    ).count()
    return _with_live_fields(user_id, {
        "merge_count": len(pending_merges),
        "merge_groups": pending_merges,
        "duplicate_count": dup_count,
    })


def _with_live_fields(user_id, payload):
    """Progress and the data version are never served from cache."""
    batches = _get_user_ticket_processing_batches(user_id)
    return {
        **payload,
        "processing_count": sum(batch["display_count"] for batch in batches),
        "processing_batches": batches,
        "version": _ticket_data_version(),
    }


def _ticket_dashboard_realtime_channel(user_id):
    return _dashboard_cache.namespaced(f"ticket-dashboard:realtime:{user_id}")


def _publish_ticket_dashboard_event(user_id, event_type="dashboard_refresh", cache_kinds=None, **payload):
    if not user_id:
        return
    _invalidate_ticket_dashboard_cache(user_id, kinds=cache_kinds)
    event_payload = {
        "eventId": uuid.uuid4().hex,
        "channel": "tickets",
        "event": event_type,
        "timestamp": datetime.utcnow().isoformat() + "Z",
        **payload,
    }
    with _ticket_dashboard_streams_lock:
        listeners = list(_ticket_dashboard_streams.get(user_id) or [])
    for listener in listeners:
        try:
            listener.put_nowait(event_payload)
        except queue.Full:
            continue
    redis_client = getattr(_dashboard_cache, "_redis", None)
    if redis_client is not None:
        try:
            redis_client.publish(_ticket_dashboard_realtime_channel(user_id), json.dumps(event_payload))
        except Exception:
            pass


def _build_render_request(payload):
    viewport_width = max(int(payload.get("viewport_width") or 1280), 320)
    requested_cards_width = payload.get("cards_width")
    cards_width = max(int(requested_cards_width), 1) if requested_cards_width else None
    requested_cards_height = payload.get("cards_height")
    cards_height = max(int(requested_cards_height), 1) if requested_cards_height else None
    cards_child_count = max(int(payload.get("cards_child_count") or 0), 0)
    cards_html = (payload.get("cards_html") or "").strip()
    if not cards_html:
        raise ValueError("No flight card snapshot to render")

    preview_state = {
        "theme": (payload.get("theme") or "light").strip(),
        "cards_html": cards_html,
        "expanded_indices": payload.get("expanded_indices") or [],
    }
    cache_payload = {
        "theme": preview_state["theme"],
        "cards_html": cards_html,
        "viewport_width": cards_width or min(viewport_width, 1400),
        "viewport_height": min(max((cards_height or 900) + 40, 240), 4000),
    }
    cache_key = hashlib.sha256(json.dumps(cache_payload, sort_keys=True).encode("utf-8")).hexdigest()
    preview_token = _store_render_preview(preview_state)
    return {
        "cache_key": cache_key,
        "page_url": f"{request.host_url}?render_preview_token={preview_token}",
        "viewport_width": cache_payload["viewport_width"],
        "viewport_height": cache_payload["viewport_height"],
        "selector": "#cards > :first-child" if cards_child_count == 1 else "#cards",
    }


def _queue_render_request(render_request):
    cache_key = render_request["cache_key"]
    with _render_cache_lock:
        if cache_key in _render_cache:
            return {"status": "cached", "event": None, "result": {"image_bytes": _render_cache[cache_key]}}
    persisted_image = _get_persisted_render_cache(cache_key)
    if persisted_image is not None:
        return {"status": "cached", "event": None, "result": {"image_bytes": persisted_image}}
    with _render_jobs_lock:
        existing_job = _render_jobs.get(cache_key)
        if existing_job:
            return {"status": "queued", "event": existing_job["event"], "result": existing_job["result"]}

        done_event = threading.Event()
        result = {}
        _render_jobs[cache_key] = {"event": done_event, "result": result}

    _ensure_playwright_worker()
    try:
        _playwright_task_queue.put_nowait({
            "cache_key": cache_key,
            "page_url": render_request["page_url"],
            "viewport_width": render_request["viewport_width"],
            "viewport_height": render_request["viewport_height"],
            "selector": render_request["selector"],
            "event": done_event,
            "result": result,
        })
    except queue.Full:
        with _render_jobs_lock:
            _render_jobs.pop(cache_key, None)
        raise RuntimeError("Render queue is busy. Please retry in a moment.")

    def _finalize():
        done_event.wait()
        try:
            if result.get("image_bytes"):
                _store_render_cache(cache_key, result["image_bytes"])
        finally:
            with _render_jobs_lock:
                _render_jobs.pop(cache_key, None)

    threading.Thread(target=_finalize, name=f"render-cache-{cache_key[:8]}", daemon=True).start()
    return {"status": "queued", "event": done_event, "result": result}


def _get_cached_render_bytes(cache_key):
    with _render_cache_lock:
        cached = _render_cache.get(cache_key)
        if cached:
            _render_cache.move_to_end(cache_key)
            return cached
    return _get_persisted_render_cache(cache_key)


def _render_request_bytes(render_request, timeout=_PLAYWRIGHT_QUEUE_WAIT_SECONDS):
    cache_key = render_request["cache_key"]
    cached = _get_cached_render_bytes(cache_key)
    if cached is not None:
        return cached

    job = _queue_render_request(render_request)
    if job["status"] == "cached":
        return job["result"]["image_bytes"]

    job["event"].wait(timeout=timeout)
    if not job["event"].is_set():
        raise RuntimeError("Timed out waiting for pre-rendered image")
    if job["result"].get("error"):
        raise job["result"]["error"]
    return job["result"]["image_bytes"]


def _render_saved_cabin_value(flight, segment=None):
    if segment is not None:
        if not segment.get("show_booking_class"):
            return ""
        return (segment.get("class_of_travel") or segment.get("cabin_class") or "").strip()
    if not flight.get("show_cabin_class"):
        return ""
    return (flight.get("class_of_travel") or flight.get("cabin_class") or "").strip()


def _build_cards_render_groups(flights, trip_type, unit_flights):
    trip_type = (trip_type or "one_way").strip().lower()
    flights = flights or []
    unit_flights = unit_flights or {}

    def build_flight_view(flight, part_label=""):
        segments = flight.get("segments") or []
        display_stops = flight.get("stops") or ("Direct" if len(segments) <= 1 else f"{max(0, len(segments) - 1)} Stop(s)")
        has_multi_segment = len(segments) > 1 and "direct" not in display_stops.lower() and "non-stop" not in display_stops.lower()
        airline_rows = []
        if has_multi_segment:
            for segment in segments:
                airline_rows.append({
                    "airline": segment.get("airline") or flight.get("airline") or "Airline",
                    "flight_number": segment.get("flight_number") or "",
                    "cabin": _render_saved_cabin_value(flight, segment),
                })
        else:
            airline_rows.append({
                "airline": flight.get("airline") or "Airline",
                "flight_number": flight.get("flight_number") or "",
                "cabin": _render_saved_cabin_value(flight),
            })

        return {
            "part_label": part_label,
            "airline_rows": airline_rows,
            "date": flight.get("departure_date") or "",
            "departure_time": flight.get("departure_time") or "--:--",
            "arrival_time": flight.get("arrival_time") or "--:--",
            "departure_city": flight.get("departure_city") or flight.get("departure_airport") or "",
            "arrival_city": flight.get("arrival_city") or flight.get("arrival_airport") or "",
            "departure_airport": flight.get("departure_airport") or "",
            "arrival_airport": flight.get("arrival_airport") or "",
            "duration": flight.get("duration") or "--",
            "stops": display_stops,
            "days_offset": flight.get("days_offset") or 0,
            "fares": flight.get("fares") or {},
        }

    groups = []
    if trip_type in ("round_trip", "multi_city") and unit_flights:
        for unit_id, indices in unit_flights.items():
            option_flights = [flights[idx] for idx in indices if 0 <= idx < len(flights)]
            if not option_flights:
                continue
            label_prefix = "Round Trip Option" if trip_type == "round_trip" else "Multi-City Option"
            flight_views = []
            for idx, flight in enumerate(option_flights):
                if trip_type == "round_trip":
                    part_label = "Outbound" if idx == 0 else "Return"
                else:
                    part_label = f"Flight {idx + 1}"
                flight_views.append(build_flight_view(flight, part_label))
            groups.append({
                "label": f"{label_prefix} {unit_id}",
                "flights": flight_views,
            })
    else:
        for idx, flight in enumerate(flights):
            groups.append({
                "label": f"Option {idx + 1}",
                "flights": [build_flight_view(flight)],
            })
    return groups

@app.route("/ownership")
@login_required
def ownership_page():
    """Serve the Ownership CRM dashboard"""
    from models import User
    user = User.query.get(session.get("user_id"))
    current_user_name = user.full_name or user.username if user else ""
    return render_template(
        'ownership.html',
        ownership_realtime_ws_enabled=WebSocketServer is not None,
        current_user_name=current_user_name
    )

@app.route("/ownership/employees")
@app.route("/ownership/employees/<employee_id>")
@login_required
def employees_page(employee_id=None):
    """Serve the Employees Workspace"""
    return render_template(
        'employees.html',
        initial_employee_id=employee_id or "",
        ownership_realtime_ws_enabled=WebSocketServer is not None,
    )

@app.route("/itineraries")
def itineraries_page():
    """Serve the itineraries management page"""
    return render_template('itineraries.html')

@app.route("/passengers")
def passengers_page():
    """Serve the passengers management page"""
    return render_template('passengers.html')

@app.route("/corporates")
def corporates_page():
    """Serve the corporates management page"""
    return render_template('corporates.html')

@app.route("/billing")
def billing_dashboard_page():
    """Serve the billing dashboard page"""
    return render_template('billing_dashboard.html')

@app.route("/ledger")
def ledger_page():
    """Serve the aggregator ledger dashboard"""
    return render_template('ledger.html')

@app.route("/fare-rules")
def fare_rules_page():
    """Serve the fare rules management page"""
    from mappings import AIRLINE_CODES
    return render_template('fare_rules.html', airline_codes=AIRLINE_CODES)

@app.route("/login")
@app.route("/register")
def login_page():
    """Serve the login/registration page"""
    token = request.args.get('token')
    invitation = None
    invalid_invite = False
    
    if token:
        import models_rbac
        invitation = models_rbac.OrgInvitation.query.filter_by(token=token).first()
        if not invitation:
            invalid_invite = True
            
    return render_template('login.html', invitation=invitation, invalid_invite=invalid_invite)

# ==================== AUTH ROUTES ====================

@app.route("/api/tickets/<ticket_id>/export-sheet", methods=["POST"])
@login_required
def export_ticket_to_sheet(ticket_id):
    """Export ticket to Google Sheet using logic from test.py"""
    try:
        data = request.get_json()
        booking_by = data.get('booking_by', 'AB')
        ticket_type = data.get('type', 'New')

        ticket = Ticket.query.get(ticket_id)
        if not ticket:
            return jsonify({"error": "Ticket not found"}), 404

        # Parse data
        passengers = _json_list(ticket.passengers_data)
        journey = _json_dict(ticket.journey_data)
        
        n_pax = len(passengers) if passengers else 1
        global_mu_single = float(journey.get('global_markup', 0))
        markup_total = global_mu_single * n_pax
        
        base_fare = 0.0
        k3_gst = 0.0
        other_taxes = 0.0 # Pure Other Taxes
        
        c_fare = journey.get('consolidated_fare')
        if c_fare:
            base_fare = float(c_fare.get('base_fare', 0))
            k3_gst = float(c_fare.get('k3_gst', 0))
            other_taxes = float(c_fare.get('other_taxes', 0))
        else:
            # Fallback to sum of individual passenger fares
            for p in passengers:
                f = p.get('fare', {})
                base_fare += float(f.get('base_fare', 0))
                k3_gst += float(f.get('k3_gst', 0))
                other_taxes += float(f.get('other_taxes', 0))

        # ---------- GOOGLE SHEETS LOGIC ----------
        scope = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if not os.path.exists("credentials.json"):
            return jsonify({"error": "credentials.json not found"}), 500
            
        creds = Credentials.from_service_account_file("credentials.json", scopes=scope)
        gc = gspread.authorize(creds)
        
        sheet_id = "1jfm16HEq0G2XeXiyqK2Q3xyNbcSkt1DPtsEV6_256sk"
        sheet = gc.open_by_key(sheet_id).sheet1
        
        all_values = sheet.get_all_values()
        month_label = datetime.now().strftime("%b %Y")
        month_row = None
        
        # 1. Find the current month section
        for i, row in enumerate(all_values):
            if month_label in row:
                month_row = i
                break
        
        if month_row is None:
            return jsonify({"error": f"Section for {month_label} not found"}), 400
            
        # 2. Find where the NEXT month starts (insertion point)
        month_pattern = re.compile(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s\d{4}")
        insert_row_idx = None
        for i in range(month_row + 1, len(all_values)):
            row_text = " ".join(all_values[i])
            if month_pattern.search(row_text) and month_label not in row_text:
                insert_row_idx = i
                break
        
        if insert_row_idx is None:
            insert_row_idx = len(all_values)
            
        # 3. Get previous balance from Col K (Index 10) of the row just before insertion
        try:
            prev_row = all_values[insert_row_idx - 1]
            prev_balance_str = prev_row[10].replace(',', '').strip() if len(prev_row) > 10 else "0"
            prev_balance = float(prev_balance_str) if prev_balance_str else 0.0
        except (ValueError, IndexError):
            prev_balance = 0.0
            
        # Calculations (Same as test.py)
        ticket_total = base_fare + k3_gst + other_taxes + markup_total
        indigo_total = ticket_total - markup_total
        running_balance = prev_balance - indigo_total
        
        # Build row
        # A:Invoice, B:Date, C:PNR, D:Basic, E:K3, F:Other, G:MU, H:Xxd, I:Total, J:Indigo, K:Balance, L:By, M:Type
        new_row = [
            "", # A: Invoice (empty as requested)
            datetime.now().strftime("%d-%b-%Y"), # B
            ticket.pnr or "—", # C
            base_fare, # D
            k3_gst, # E
            other_taxes, # F
            markup_total, # G
            "", # H: Xxd
            ticket_total, # I
            indigo_total, # J
            running_balance, # K
            booking_by, # L
            ticket_type, # M
            "", # N (blank as requested)
            "", "", "", "" # Padding
        ]
        
        # Insert row at the correct position (1-indexed for gspread)
        # Use USER_ENTERED to ensure numbers are treated as numbers, not dates
        sheet.insert_row(new_row, insert_row_idx + 1, value_input_option='USER_ENTERED')
        
        # Force Normal Weight (Not Bold) and Number Format for price columns (D to K)
        # Row index in gspread format is 1-indexed, matching insert_row_idx + 1
        r_idx = insert_row_idx + 1
        sheet.format(f"A{r_idx}:R{r_idx}", {
            "textFormat": {"bold": False},
            "horizontalAlignment": "CENTER"
        })
        # Format the numeric columns specifically to prevent "Date" misinterpretation
        # B: Date, D-G: Moneys, I-K: Moneys
        sheet.format(f"B{r_idx}", {"numberFormat": {"type": "DATE", "pattern": "dd-MMM-yyyy"}})
        sheet.format(f"D{r_idx}:G{r_idx}", {"numberFormat": {"type": "NUMBER", "pattern": "0"}})
        sheet.format(f"I{r_idx}:K{r_idx}", {"numberFormat": {"type": "NUMBER", "pattern": "0"}})
        
        # Mark as added to ledger
        fare_hash_data = f"{ticket.pnr}:{base_fare}:{k3_gst}:{other_taxes}:{markup_total}:{ticket_total}"
        ticket.ledger_hash = hashlib.sha256(fare_hash_data.encode()).hexdigest()
        db.session.commit()
        
        return jsonify({"message": f"Exported to {month_label} section", "pnr": ticket.pnr})
        
    except Exception as e:
        print(f"Export error: {str(e)}")
        return jsonify({"error": str(e)}), 500

def parseFloat(val):
    try:
        return float(val)
    except:
        return 0.0


def _round_money(value):
    return round(parseFloat(value), 2)


def _clone_json(value):
    return json.loads(json.dumps(value))


def _sync_segment_schedule_fields(segment):
    if not isinstance(segment, dict):
        return segment

    departure = segment.get("departure")
    if not isinstance(departure, dict):
        departure = {}
        segment["departure"] = departure

    arrival = segment.get("arrival")
    if not isinstance(arrival, dict):
        arrival = {}
        segment["arrival"] = arrival

    field_pairs = (
        ("airport", "departure_airport", departure),
        ("city", "departure_city", departure),
        ("date", "departure_date", departure),
        ("time", "departure_time", departure),
        ("terminal", "departure_terminal", departure),
        ("airport", "arrival_airport", arrival),
        ("city", "arrival_city", arrival),
        ("date", "arrival_date", arrival),
        ("time", "arrival_time", arrival),
        ("terminal", "arrival_terminal", arrival),
    )

    for nested_key, flat_key, point in field_pairs:
        nested_value = point.get(nested_key)
        flat_value = segment.get(flat_key)
        if nested_value in (None, "") and flat_value not in (None, ""):
            point[nested_key] = flat_value
            nested_value = flat_value
        if nested_value not in (None, ""):
            segment[flat_key] = nested_value

    departure_date = departure.get("date") or segment.get("departure_date")
    if departure_date not in (None, ""):
        segment["date"] = departure_date

    return segment


_MISSING = object()


def _merge_concurrent_value(current, base, incoming):
    if current is _MISSING and base is _MISSING and incoming is _MISSING:
        return _MISSING
    if incoming is _MISSING:
        if current is not _MISSING:
            return _clone_json(current)
        if base is not _MISSING:
            return _clone_json(base)
        return _MISSING
    if base is _MISSING:
        if incoming is _MISSING:
            return _clone_json(current) if current is not _MISSING else _MISSING
        return _clone_json(incoming)
    if current is _MISSING:
        if incoming == base:
            return _MISSING
        return _clone_json(incoming)

    if isinstance(current, dict) and isinstance(base, dict) and isinstance(incoming, dict):
        merged = {}
        for key in set(current.keys()) | set(base.keys()) | set(incoming.keys()):
            merged_value = _merge_concurrent_value(
                current.get(key, _MISSING),
                base.get(key, _MISSING),
                incoming.get(key, _MISSING),
            )
            if merged_value is not _MISSING:
                merged[key] = merged_value
        return merged

    if isinstance(current, list) and isinstance(base, list) and isinstance(incoming, list):
        if len(current) == len(base) == len(incoming):
            merged_items = []
            for idx in range(len(incoming)):
                merged_value = _merge_concurrent_value(
                    current[idx] if idx < len(current) else _MISSING,
                    base[idx] if idx < len(base) else _MISSING,
                    incoming[idx] if idx < len(incoming) else _MISSING,
                )
                merged_items.append(_clone_json(incoming[idx]) if merged_value is _MISSING else merged_value)
            return merged_items
        if incoming == base:
            return _clone_json(current)
        if current == base:
            return _clone_json(incoming)
        return _clone_json(incoming)

    if incoming == base:
        return _clone_json(current)
    if current == base:
        return _clone_json(incoming)
    return _clone_json(incoming)


def _generate_internal_ticket_number():
    return f"SYS-{datetime.utcnow().strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"


def _ensure_passenger_internal_ids(passengers):
    changed = False
    for passenger in passengers:
        if not passenger.get("system_ticket_number"):
            passenger["system_ticket_number"] = _generate_internal_ticket_number()
            changed = True
    return changed


def _build_legs_from_data(segments, journey=None):
    journey = journey or {}
    if journey.get("legs"):
        legs = []
        for leg in journey.get("legs", []):
            indices = leg.get("segments", [])
            if indices:
                legs.append(indices)
        if legs:
            return legs

    if not segments:
        return []

    max_connection_layover_minutes = 24 * 60

    def _should_share_leg(prev_segment, current_segment):
        prev_arr = (prev_segment.get("arrival") or {}).get("airport", "").strip().upper()
        curr_dep = (current_segment.get("departure") or {}).get("airport", "").strip().upper()
        if not prev_arr or not curr_dep or prev_arr != curr_dep:
            return False

        prev_arr_time = (prev_segment.get("arrival") or {}).get("time", "")
        curr_dep_time = (current_segment.get("departure") or {}).get("time", "")
        prev_arr_date = (prev_segment.get("arrival") or {}).get("date") or prev_segment.get("arrival_date")
        curr_dep_date = (current_segment.get("departure") or {}).get("date") or current_segment.get("departure_date")
        prev_point = {"date": prev_arr_date, "time": prev_arr_time}
        curr_point = {"date": curr_dep_date, "time": curr_dep_time}
        layover_minutes = _elapsed_minutes_between_points(prev_point, curr_point)
        if layover_minutes and layover_minutes > 0:
            return layover_minutes <= max_connection_layover_minutes

        layover_text = (current_segment.get("layover_duration") or current_segment.get("layover") or "").strip()
        if not layover_text or layover_text == "N/A":
            return True
        layover_match = re.search(r"(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?", layover_text.lower())
        if not layover_match:
            return True
        hours = int(layover_match.group(1) or 0)
        minutes = int(layover_match.group(2) or 0)
        total_minutes = hours * 60 + minutes
        return total_minutes <= max_connection_layover_minutes if total_minutes > 0 else True

    legs = []
    current_leg = [0]
    for idx in range(1, len(segments)):
        if _should_share_leg(segments[idx - 1], segments[idx]):
            current_leg.append(idx)
        else:
            legs.append(current_leg)
            current_leg = [idx]
    legs.append(current_leg)
    return legs


def _clean_bcbp_name(name):
    raw = (name or "").strip().upper()
    if not raw:
        return "UNKNOWN/PAX"
    cleaned = re.sub(r"[^A-Z0-9/ ]+", "", raw)
    parts = [part for part in cleaned.replace("/", " ").split() if part]
    if len(parts) >= 2:
        last_name = parts[-1]
        first_names = "".join(parts[:-1])
        return f"{last_name}/{first_names}"[:20]
    return cleaned.replace(" ", "")[:20] or "UNKNOWN/PAX"


def _pad_bcbp_text(value, length, default="", align="left", fill=" "):
    text = str(value if value not in (None, "") else default)
    if align == "right":
        return text[:length].rjust(length, fill)
    return text[:length].ljust(length, fill)


def _pad_bcbp_digits(value, length, default=""):
    digits = re.sub(r"\D", "", str(value if value not in (None, "") else default))
    return digits[-length:].zfill(length) if digits else str(default).zfill(length)


def _segment_date_value(segment):
    departure = segment.get("departure") or {}
    return (
        departure.get("date")
        or segment.get("departure_date")
        or segment.get("date")
        or ""
    ).strip()


def _segment_departure_airport(segment):
    departure = segment.get("departure") or {}
    return (departure.get("airport") or segment.get("departure_airport") or "").strip().upper()


def _segment_arrival_airport(segment):
    arrival = segment.get("arrival") or {}
    return (arrival.get("airport") or segment.get("arrival_airport") or "").strip().upper()


def _segment_flight_number(segment):
    return (segment.get("flight_number") or "").strip().upper()


def _segment_booking_class_letter(segment):
    booking_class = segment.get("booking_class")
    if isinstance(booking_class, dict):
        value = (
            booking_class.get("letter")
            or booking_class.get("code")
            or booking_class.get("cabin")
            or ""
        )
    else:
        value = booking_class or ""
    value = str(value).strip().upper()
    return value[:1] if value else "Y"


def _segment_airline_code(segment):
    airline_code = (segment.get("airline_code") or "").strip().upper()
    if airline_code:
        return airline_code[:3]
    flight_number = _segment_flight_number(segment)
    match = re.match(r"([A-Z0-9]{2,3})\s*\d+", flight_number)
    if match:
        return match.group(1)
    return ""


def _segment_flight_numeric(segment):
    return _pad_bcbp_digits(_segment_flight_number(segment), 5, default="00000")


def _segment_julian_day(segment):
    raw_date = _segment_date_value(segment)
    if not raw_date or raw_date.upper() == "N/A":
        return None
    for fmt in ("%d %b %Y", "%d %b %y", "%d %B %Y", "%d %B %y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw_date, fmt).strftime("%j")
        except ValueError:
            continue
    return None


def _passenger_seat_for_segment(passenger, segment_index):
    seats = passenger.get("seats") or []
    for seat in seats:
        if isinstance(seat, dict) and seat.get("segment_index") == segment_index:
            seat_value = (seat.get("seat_number") or "").strip().upper()
            if seat_value and seat_value != "N/A":
                return _pad_bcbp_text(seat_value, 4, default="0000")
    seat_value = (passenger.get("seat") or "").strip().upper()
    if seat_value and seat_value != "N/A":
        return _pad_bcbp_text(seat_value, 4, default="0000")
    return "0000"


def _passenger_sequence_number(passenger, segment):
    candidate = (
        passenger.get("sequence_number")
        or segment.get("sequence_number")
        or segment.get("sequence")
        or ""
    )
    return _pad_bcbp_digits(candidate, 5, default="00001")


def _build_segment_bcbp_data(ticket, passengers, raw, segment, segment_index):
    dep_airport = _segment_departure_airport(segment)
    arr_airport = _segment_arrival_airport(segment)
    flight_number = _segment_flight_number(segment)
    julian_day = _segment_julian_day(segment)
    if not dep_airport or not arr_airport or not flight_number or not julian_day:
        return None

    primary_passenger = passengers[0] if passengers else {}
    passenger_name = _pad_bcbp_text(
        _clean_bcbp_name(primary_passenger.get("name") or primary_passenger.get("first_name") or ""),
        20,
        default="UNKNOWN/PAX",
    )
    ticket_indicator = "E"
    pnr_value = (
        ticket.pnr
        or ((raw.get("booking") or {}).get("pnr") if isinstance(raw, dict) else "")
        or segment.get("pnr")
        or "XXXXXX"
    )
    pnr_value = _pad_bcbp_text(str(pnr_value).strip().upper(), 7, default="XXXXXX")
    from_airport = _pad_bcbp_text(dep_airport, 3)
    to_airport = _pad_bcbp_text(arr_airport, 3)
    seat_value = _passenger_seat_for_segment(primary_passenger, segment_index)
    sequence_value = _passenger_sequence_number(primary_passenger, segment)
    booking_class = _pad_bcbp_text(_segment_booking_class_letter(segment), 1, default="Y")
    airline_code = _pad_bcbp_text(_segment_airline_code(segment), 3)
    flight_numeric = _segment_flight_numeric(segment)
    status = _pad_bcbp_text(segment.get("status_code") or segment.get("status") or "0", 1, default="0")

    bcbp_string = (
        f"M1"
        f"{passenger_name}"
        f"{ticket_indicator}"
        f"{pnr_value}"
        f"{from_airport}"
        f"{to_airport}"
        f"{airline_code}"
        f"{flight_numeric}"
        f"{_pad_bcbp_digits(julian_day, 3, default='000')}"
        f"{booking_class}"
        f"{seat_value}"
        f"{sequence_value}"
        f"{status}"
    )
    return bcbp_string


def _generate_pdf417_base64(data_string):
    if not data_string or pdf417gen is None:
        return None
    try:
        codes = pdf417gen.encode(data_string, columns=6, security_level=2)
        image = pdf417gen.render_image(codes, scale=2, ratio=3, padding=8)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    except Exception:
        return None


def _segments_with_barcodes(ticket, passengers, segments, raw):
    enriched_segments = []
    for segment_index, segment in enumerate(segments or []):
        segment_copy = _clone_json(segment)
        preferred_duration = (
            segment_copy.get("duration_calculated")
            or segment_copy.get("duration_extracted")
            or segment_copy.get("duration")
        )
        if preferred_duration:
            segment_copy["duration_calculated"] = preferred_duration
            segment_copy["duration"] = preferred_duration
        barcode_data = _build_segment_bcbp_data(ticket, passengers or [], raw or {}, segment_copy, segment_index)
        if barcode_data:
            segment_copy["barcode_data"] = barcode_data
            segment_copy["barcode_image"] = _generate_pdf417_base64(barcode_data)
        else:
            segment_copy["barcode_data"] = None
            segment_copy["barcode_image"] = None
        enriched_segments.append(segment_copy)
    return enriched_segments


def _sanitize_segments_for_storage(segments):
    cleaned_segments = []
    for segment in segments or []:
        segment_copy = _clone_json(segment)
        if isinstance(segment_copy, dict):
            segment_copy.pop("barcode_data", None)
            segment_copy.pop("barcode_image", None)
            segment_copy.pop("duration_validation", None)
            _sync_segment_schedule_fields(segment_copy)
        cleaned_segments.append(segment_copy)
    return cleaned_segments


def _ticket_financials(passengers, journey):
    n_pax = len(passengers)
    mu_per_pax = parseFloat((journey or {}).get("global_markup", 0))
    consolidated = (journey or {}).get("consolidated_fare") or {}
    if consolidated:
        base = parseFloat(consolidated.get("base_fare", 0))
        k3 = parseFloat(consolidated.get("k3_gst", 0))
        other = parseFloat(consolidated.get("other_taxes", 0))
    else:
        base = k3 = other = 0.0
        for passenger in passengers:
            fare = passenger.get("fare") or {}
            base += parseFloat(fare.get("base_fare", 0))
            k3 += parseFloat(fare.get("k3_gst", 0))
            other += parseFloat(fare.get("other_taxes", 0))
    mu = mu_per_pax * n_pax
    total = base + k3 + other + mu
    return {
        "base": _round_money(base),
        "k3": _round_money(k3),
        "other": _round_money(other),
        "mu": _round_money(mu),
        "total": _round_money(total),
        "non_markup_total": _round_money(base + k3 + other),
        "mu_per_pax": _round_money(mu_per_pax),
    }


def _passenger_share_map(passengers, journey, per_person_fares=None):
    n_pax = len(passengers)
    mu_per_pax = parseFloat((journey or {}).get("global_markup", 0))
    shares = []
    if per_person_fares and len(per_person_fares) >= n_pax:
        for idx in range(n_pax):
            item = per_person_fares[idx] or {}
            shares.append({
                "base": _round_money(item.get("base_fare", 0)),
                "k3": _round_money(item.get("k3_gst", 0)),
                "other": _round_money(item.get("other_taxes", 0)),
                "mu": _round_money(mu_per_pax),
            })
    else:
        explicit = []
        has_explicit = False
        for passenger in passengers:
            fare = passenger.get("fare") or {}
            base = parseFloat(fare.get("base_fare", 0))
            k3 = parseFloat(fare.get("k3_gst", 0))
            other = parseFloat(fare.get("other_taxes", 0))
            if base or k3 or other:
                has_explicit = True
            explicit.append({
                "base": _round_money(base),
                "k3": _round_money(k3),
                "other": _round_money(other),
                "mu": _round_money(mu_per_pax),
            })
        if has_explicit:
            shares = explicit
        else:
            totals = _ticket_financials(passengers, journey)
            divisor = n_pax or 1
            for _ in passengers:
                shares.append({
                    "base": _round_money(totals["base"] / divisor),
                    "k3": _round_money(totals["k3"] / divisor),
                    "other": _round_money(totals["other"] / divisor),
                    "mu": _round_money(mu_per_pax),
                })

    for share in shares:
        share["total"] = _round_money(share["base"] + share["k3"] + share["other"] + share["mu"])
        share["non_markup_total"] = _round_money(share["base"] + share["k3"] + share["other"])
    return shares


def _sum_components(component_list):
    base = sum(parseFloat(item.get("base", 0)) for item in component_list)
    k3 = sum(parseFloat(item.get("k3", 0)) for item in component_list)
    other = sum(parseFloat(item.get("other", 0)) for item in component_list)
    mu = sum(parseFloat(item.get("mu", 0)) for item in component_list)
    return {
        "base": _round_money(base),
        "k3": _round_money(k3),
        "other": _round_money(other),
        "mu": _round_money(mu),
        "total": _round_money(base + k3 + other + mu),
        "non_markup_total": _round_money(base + k3 + other),
    }


def _normalize_selection(indices, max_len):
    if max_len <= 0:
        return []
    if not indices:
        return list(range(max_len))
    normalized = sorted({int(idx) for idx in indices if 0 <= int(idx) < max_len})
    return normalized


def _normalize_compare_string(value):
    return " ".join((value or "").strip().lower().split())


def _normalize_passenger_name(name):
    normalized = _normalize_compare_string(name)
    normalized = re.sub(r"^(mr|mrs|ms|miss|mstr|master|dr)\.?\s+", "", normalized)
    return normalized


def _find_duplicate_normalized_passenger_names(signatures):
    seen = {}
    duplicates = set()
    for sig in signatures:
        for passenger_name in sig.get("normalized_passenger_names", []):
            if not passenger_name:
                continue
            seen[passenger_name] = seen.get(passenger_name, 0) + 1
            if seen[passenger_name] > 1:
                duplicates.add(passenger_name)
    return sorted(duplicates)


def _sector_fare_map(sector_indices, sector_fares):
    result = {}
    for item in sector_fares or []:
        leg_idx = int(item.get("leg_idx"))
        if leg_idx in sector_indices:
            result[leg_idx] = {
                "base": _round_money(item.get("base_fare", 0)),
                "k3": _round_money(item.get("k3_gst", 0)),
                "other": _round_money(item.get("other_taxes", 0)),
            }
    return result


def _component_ratio(numerator, denominator):
    denominator = parseFloat(denominator)
    if denominator <= 0:
        return 0.0
    return max(0.0, min(1.0, parseFloat(numerator) / denominator))


def _allocate_components(total_components, weights):
    if not weights:
        return []
    total_weight = sum(parseFloat(w) for w in weights)
    if total_weight <= 0:
        total_weight = len(weights)
        weights = [1 for _ in weights]
    allocated = []
    for idx, weight in enumerate(weights):
        ratio = parseFloat(weight) / total_weight
        allocated.append({
            "base": _round_money(total_components["base"] * ratio),
            "k3": _round_money(total_components["k3"] * ratio),
            "other": _round_money(total_components["other"] * ratio),
            "mu": _round_money(total_components["mu"] * ratio),
        })
    if allocated:
        for field in ["base", "k3", "other", "mu"]:
            diff = _round_money(total_components[field] - sum(item[field] for item in allocated))
            allocated[-1][field] = _round_money(allocated[-1][field] + diff)
        for item in allocated:
            item["total"] = _round_money(item["base"] + item["k3"] + item["other"] + item["mu"])
            item["non_markup_total"] = _round_money(item["base"] + item["k3"] + item["other"])
    return allocated


def _slice_segments(segments, leg_indices, selected_leg_indices):
    selected_segment_indices = []
    remapped_legs = []
    new_idx = 0
    for leg_idx in selected_leg_indices:
        if leg_idx >= len(leg_indices):
            continue
        source_leg = leg_indices[leg_idx]
        selected_segment_indices.extend(source_leg)
        remapped_legs.append(list(range(new_idx, new_idx + len(source_leg))))
        new_idx += len(source_leg)

    result = []
    for seg_idx in selected_segment_indices:
        segment = _clone_json(segments[seg_idx])
        result.append(segment)
    return {
        "segments": result,
        "original_segment_indices": selected_segment_indices,
        "legs": remapped_legs,
    }


def _mark_segments_status(segments, ticket_status):
    marked = _clone_json(segments)
    for segment in marked:
        if ticket_status == "cancelled":
            segment["status"] = "cancelled"
        elif ticket_status == "changed":
            segment["status"] = "changed"
        else:
            segment["status"] = "live"
    return marked


def _build_journey_for_ticket(source_journey, segments, total_components, passenger_count, leg_structure=None):
    journey = _clone_json(source_journey or {})
    journey["consolidated_fare"] = {
        "base_fare": _round_money(total_components["base"]),
        "k3_gst": _round_money(total_components["k3"]),
        "other_taxes": _round_money(total_components["other"]),
    }
    journey["global_markup"] = _round_money(total_components["mu"] / passenger_count) if passenger_count else 0.0
    grouped_legs = leg_structure if leg_structure is not None else _build_legs_from_data(segments, {})
    journey["legs"] = [{"segments": leg} for leg in grouped_legs]
    return journey


def _ticket_payload_from_parts(source_ticket, passengers, segments, total_components, ticket_status, pnr=None, parent_ticket_id=None, status_note=None, cancellation_charge=0, leg_structure=None):
    cloned_passengers = _clone_json(passengers)
    _ensure_passenger_internal_ids(cloned_passengers)
    weights = []
    for passenger in cloned_passengers:
        fare = passenger.get("fare") or {}
        weights.append(parseFloat(fare.get("base_fare", 0)) + parseFloat(fare.get("k3_gst", 0)) + parseFloat(fare.get("other_taxes", 0)))
    allocated = _allocate_components(total_components, weights)
    for idx, passenger in enumerate(cloned_passengers):
        fare = allocated[idx] if idx < len(allocated) else {"base": 0, "k3": 0, "other": 0, "mu": 0, "total": 0}
        passenger["fare"] = {
            "base_fare": fare["base"],
            "k3_gst": fare["k3"],
            "other_taxes": fare["other"],
            "total_fare": fare["total"],
        }
    marked_segments = _mark_segments_status(segments, ticket_status)
    journey = _build_journey_for_ticket(source_ticket.get("journey"), marked_segments, total_components, len(cloned_passengers), leg_structure=leg_structure)
    raw_data = _clone_json(source_ticket.get("raw_data") or {})
    if status_note:
        raw_data.setdefault("operation_notes", [])
        raw_data["operation_notes"].append(status_note)
    return {
        "pnr": pnr if pnr is not None else source_ticket.get("pnr"),
        "booking_date": source_ticket.get("booking_date"),
        "phone": source_ticket.get("phone"),
        "currency": source_ticket.get("currency", "INR"),
        "grand_total": _round_money(total_components["total"]),
        "class_of_travel": source_ticket.get("class_of_travel"),
        "trip_type": source_ticket.get("trip_type"),
        "passengers_data": cloned_passengers,
        "segments_data": marked_segments,
        "journey_data": journey,
        "raw_data": raw_data,
        "status": source_ticket.get("status", "edited"),
        "ticket_status": ticket_status,
        "matched_itinerary_id": source_ticket.get("matched_itinerary_id"),
        "parser_version": source_ticket.get("parser_version"),
        "parent_ticket_id": parent_ticket_id,
        "cancellation_charge": cancellation_charge,
        "last_aggregator": source_ticket.get("last_aggregator"),
        "last_booked_by": source_ticket.get("last_booked_by"),
    }


def _serialize_ticket_model(ticket):
    return {
        "id": ticket.id,
        "pnr": ticket.pnr,
        "booking_date": ticket.booking_date,
        "phone": ticket.phone,
        "currency": ticket.currency,
        "grand_total": ticket.grand_total,
        "class_of_travel": ticket.class_of_travel,
        "trip_type": ticket.trip_type,
        "passengers_data": ticket.passengers_data,
        "segments_data": ticket.segments_data,
        "journey_data": ticket.journey_data,
        "raw_data": ticket.raw_data,
        "status": ticket.status,
        "matched_itinerary_id": ticket.matched_itinerary_id,
        "parser_version": ticket.parser_version,
        "ticket_status": ticket.ticket_status,
        "ledger_hash": ticket.ledger_hash,
        "parent_ticket_id": ticket.parent_ticket_id,
        "booking_group_id": ticket.booking_group_id,
        "cancellation_charge": ticket.cancellation_charge,
        "last_aggregator": ticket.last_aggregator,
        "last_booked_by": ticket.last_booked_by,
    }


_TICKET_SCALAR_EDIT_FIELDS = {
    "pnr",
    "booking_date",
    "phone",
    "currency",
    "grand_total",
    "class_of_travel",
    "trip_type",
    "status",
}
_TICKET_COMPLEX_EDIT_FIELDS = {"passengers", "segments", "journey", "raw_data"}


def _stable_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _ticket_changed_field_set(ticket, data, base_snapshot):
    changed_fields = set()

    for field in _TICKET_SCALAR_EDIT_FIELDS:
        if field not in data:
            continue
        base_value = base_snapshot.get(field, getattr(ticket, field, None))
        if data.get(field) != base_value:
            changed_fields.add(field)

    baseline_complex = {
        "passengers": base_snapshot.get("passengers", _json_list(ticket.passengers_data)),
        "segments": base_snapshot.get("segments", _json_list(ticket.segments_data)),
        "journey": base_snapshot.get("journey", _json_dict(ticket.journey_data)),
        "raw_data": base_snapshot.get("raw_data", _json_dict(ticket.raw_data)),
    }
    for field in _TICKET_COMPLEX_EDIT_FIELDS:
        if field not in data:
            continue
        if _stable_json(data.get(field) or ([] if field in {"passengers", "segments"} else {})) != _stable_json(baseline_complex[field]):
            changed_fields.add(field)

    return changed_fields


def _is_simple_scalar_ticket_edit(ticket, data, base_snapshot):
    changed_fields = _ticket_changed_field_set(ticket, data, base_snapshot)
    return bool(changed_fields) and changed_fields.issubset(_TICKET_SCALAR_EDIT_FIELDS)


def _db_now():
    value = db.session.execute(text("SELECT CURRENT_TIMESTAMP")).scalar()
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
    return datetime.utcnow()


def _iso_or_none(value):
    return value.isoformat() if isinstance(value, datetime) else None


def _ticket_unread_for_state(ticket, last_seen_at, read_ticket_ids):
    created_at = getattr(ticket, "created_at", None)
    if not isinstance(created_at, datetime):
        return False
    if ticket.id in (read_ticket_ids or set()):
        return False
    if not isinstance(last_seen_at, datetime):
        return True
    return created_at > last_seen_at


def _ticket_read_ticket_ids(user_id, ticket_ids):
    normalized_ids = [ticket_id for ticket_id in set(ticket_ids or []) if ticket_id]
    if not normalized_ids:
        return set()
    rows = db.session.query(TicketRead.ticket_id).filter(
        TicketRead.user_id == user_id,
        TicketRead.ticket_id.in_(normalized_ids),
    ).all()
    return {row[0] for row in rows if row and row[0]}


def _expand_ticket_scope(ticket):
    if ticket.booking_group_id and ticket.booking_group:
        grouped_tickets = _booking_group_sorted_tickets(ticket.booking_group)
        if grouped_tickets:
            return grouped_tickets
    return [ticket]


def _resolve_ticket_scope_from_ids(user_id, ticket_ids):
    resolved = []
    seen_ids = set()
    for ticket_id in ticket_ids or []:
        if not ticket_id:
            continue
        ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
        if not ticket:
            continue
        for scoped_ticket in _expand_ticket_scope(ticket):
            if scoped_ticket.id in seen_ids:
                continue
            seen_ids.add(scoped_ticket.id)
            resolved.append(scoped_ticket)
    return resolved


def _upsert_ticket_reads(user_id, ticket_ids):
    added_any = False
    for ticket_id in {ticket_id for ticket_id in (ticket_ids or []) if ticket_id}:
        exists = TicketRead.query.filter_by(user_id=user_id, ticket_id=ticket_id).first()
        if exists:
            continue
        db.session.add(TicketRead(user_id=user_id, ticket_id=ticket_id))
        added_any = True
    return added_any


def _restore_ticket_snapshot(snapshot, user_id):
    ticket = Ticket.query.filter_by(id=snapshot["id"], **get_org_scope()).first()
    if not ticket:
        return
    for field, value in snapshot.items():
        if field == "id":
            continue
        setattr(ticket, field, value)


def _apply_ticket_payload(ticket, payload):
    for field, value in payload.items():
        setattr(ticket, field, value)
    journey_data = _json_dict(ticket.journey_data)
    passengers_data = _json_list(ticket.passengers_data)
    ticket.ledger_hash = _compute_fare_hash(
        ticket.pnr or "",
        parseFloat(journey_data.get("consolidated_fare", {}).get("base_fare", 0)),
        parseFloat(journey_data.get("consolidated_fare", {}).get("k3_gst", 0)),
        parseFloat(journey_data.get("consolidated_fare", {}).get("other_taxes", 0)),
        parseFloat(journey_data.get("global_markup", 0)) * len(passengers_data),
        ticket.grand_total or 0,
    )


def _ticket_dict_with_children(ticket, include_barcodes=True, include_raw_data=True):
    passengers = _json_list(ticket.passengers_data)
    segments = _json_list(ticket.segments_data)
    journey = _json_dict(ticket.journey_data)
    raw = _json_dict(ticket.raw_data) if include_raw_data else {}
    _ensure_passenger_internal_ids(passengers)
    if include_barcodes:
        segments = _segments_with_barcodes(ticket, passengers, segments, raw)
    segments = _annotate_segment_duration_warnings(segments, clone=False)
    return {
        "id": ticket.id,
        "created_at": ticket.created_at.isoformat(),
        "updated_at": ticket.updated_at.isoformat() if ticket.updated_at else None,
        "pnr": ticket.pnr,
        "booking_date": ticket.booking_date,
        "phone": ticket.phone,
        "currency": ticket.currency,
        "grand_total": ticket.grand_total,
        "class_of_travel": ticket.class_of_travel,
        "trip_type": ticket.trip_type,
        "status": ticket.status,
        "ticket_status": ticket.ticket_status or "live",
        "matched_itinerary_id": ticket.matched_itinerary_id,
        "parser_version": ticket.parser_version,
        "passengers": passengers,
        "segments": segments,
        "journey": journey,
        "raw_data": raw if include_raw_data else None,
        "ledger_hash": ticket.ledger_hash,
        "parent_ticket_id": ticket.parent_ticket_id,
        "booking_group_id": ticket.booking_group_id,
        "duplicate_status": ticket.duplicate_status,
        "duplicate_of_id": ticket.duplicate_of_id,
        "cancellation_charge": ticket.cancellation_charge or 0,
        "last_aggregator": ticket.last_aggregator,
        "last_booked_by": ticket.last_booked_by,
        "booking_group": {
            "id": ticket.booking_group.id,
            "pnr": ticket.booking_group.pnr,
            "status": ticket.booking_group.status,
        } if ticket.booking_group else None,
        "children": [{"id": child.id, "pnr": child.pnr, "ticket_status": child.ticket_status, "grand_total": child.grand_total} for child in ticket.children],
    }


def _ticket_summary_from_parts(
    ticket,
    passengers,
    segments,
    journey,
    *,
    include_relationships=False,
    booking_group=None,
    children=None,
):
    payload = {
        "id": ticket.id,
        "created_at": ticket.created_at.isoformat(),
        "updated_at": ticket.updated_at.isoformat() if ticket.updated_at else None,
        "pnr": ticket.pnr,
        "booking_date": ticket.booking_date,
        "phone": ticket.phone,
        "currency": ticket.currency,
        "grand_total": ticket.grand_total,
        "class_of_travel": ticket.class_of_travel,
        "trip_type": ticket.trip_type,
        "status": ticket.status,
        "ticket_status": ticket.ticket_status or "live",
        "matched_itinerary_id": ticket.matched_itinerary_id,
        "parser_version": ticket.parser_version,
        "passengers": passengers,
        "segments": segments,
        "journey": journey,
        "ledger_hash": ticket.ledger_hash,
        "parent_ticket_id": ticket.parent_ticket_id,
        "booking_group_id": ticket.booking_group_id,
        "duplicate_status": ticket.duplicate_status,
        "duplicate_of_id": ticket.duplicate_of_id,
        "cancellation_charge": ticket.cancellation_charge or 0,
        "last_aggregator": ticket.last_aggregator,
        "last_booked_by": ticket.last_booked_by,
    }
    if include_relationships:
        resolved_booking_group = booking_group if booking_group is not None else ticket.booking_group
        resolved_children = children if children is not None else ticket.children
        payload["booking_group"] = {
            "id": resolved_booking_group.id,
            "pnr": resolved_booking_group.pnr,
            "status": resolved_booking_group.status,
        } if resolved_booking_group else None
        payload["children"] = [
            {
                "id": child.id,
                "pnr": child.pnr,
                "ticket_status": child.ticket_status,
                "grand_total": child.grand_total,
            }
            for child in (resolved_children or [])
        ]
    return payload


def _ticket_summary_dict(ticket, include_relationships=False):
    passengers = _json_list(ticket.passengers_data)
    segments = _json_list(ticket.segments_data)
    journey = _json_dict(ticket.journey_data)
    _ensure_passenger_internal_ids(passengers)
    return _ticket_summary_from_parts(
        ticket,
        passengers,
        segments,
        journey,
        include_relationships=include_relationships,
    )


def _ticket_detail_dict(ticket, include_barcodes=True, include_raw_data=True):
    return _ticket_dict_with_children(
        ticket,
        include_barcodes=include_barcodes,
        include_raw_data=include_raw_data,
    )


def _booking_group_sorted_tickets(booking_group):
    return sorted(list(booking_group.tickets), key=lambda item: (item.created_at, item.id))


def _is_booking_group_lead(ticket):
    if not ticket.booking_group:
        return False
    ordered = _booking_group_sorted_tickets(ticket.booking_group)
    return bool(ordered and ordered[0].id == ticket.id)


def _merged_ticket_dict(booking_group, lead_ticket, include_barcodes=True, include_raw_data=True):
    lead_payload = _ticket_dict_with_children(
        lead_ticket,
        include_barcodes=include_barcodes,
        include_raw_data=include_raw_data,
    )
    merged_passengers = []
    merged_total = 0.0
    merged_ticket_ids = []
    merged_base = 0.0
    merged_k3 = 0.0
    merged_other = 0.0
    merged_markup_total = 0.0
    for grouped_ticket in _booking_group_sorted_tickets(booking_group):
        merged_ticket_ids.append(grouped_ticket.id)
        merged_total += parseFloat(grouped_ticket.grand_total or 0)
        ticket_passengers = _json_list(grouped_ticket.passengers_data)
        _ensure_passenger_internal_ids(ticket_passengers)
        grouped_journey = _json_dict(grouped_ticket.journey_data)
        grouped_financials = _ticket_financials(ticket_passengers, grouped_journey)
        merged_base += parseFloat(grouped_financials.get("base", 0))
        merged_k3 += parseFloat(grouped_financials.get("k3", 0))
        merged_other += parseFloat(grouped_financials.get("other", 0))
        merged_markup_total += parseFloat(grouped_financials.get("mu", 0))
        for passenger in ticket_passengers:
            passenger_copy = _clone_json(passenger)
            passenger_copy["source_ticket_id"] = grouped_ticket.id
            merged_passengers.append(passenger_copy)

    lead_payload["passengers"] = merged_passengers
    lead_payload["passenger_names"] = [p.get("name", "") for p in merged_passengers]
    lead_payload["grand_total"] = _round_money(merged_total)
    lead_payload.setdefault("journey", {})
    lead_payload["journey"]["consolidated_fare"] = {
        "base_fare": _round_money(merged_base),
        "k3_gst": _round_money(merged_k3),
        "other_taxes": _round_money(merged_other),
    }
    merged_passenger_count = len(merged_passengers)
    lead_payload["journey"]["global_markup"] = (
        _round_money(merged_markup_total / merged_passenger_count)
        if merged_passenger_count else 0.0
    )
    lead_payload["is_merged_view"] = True
    lead_payload["merged_ticket_ids"] = merged_ticket_ids
    lead_payload["merged_ticket_count"] = len(merged_ticket_ids)
    lead_payload["booking_group"] = {
        "id": booking_group.id,
        "pnr": booking_group.pnr,
        "status": booking_group.status,
    }
    return lead_payload


def _merged_ticket_summary_dict(booking_group, lead_ticket):
    passengers = _json_list(lead_ticket.passengers_data)
    segments = _json_list(lead_ticket.segments_data)
    journey = _json_dict(lead_ticket.journey_data)
    _ensure_passenger_internal_ids(passengers)
    lead_payload = _ticket_summary_from_parts(
        lead_ticket,
        passengers,
        segments,
        journey,
        include_relationships=False,
    )

    merged_passengers = []
    merged_total = 0.0
    merged_ticket_ids = []
    merged_base = 0.0
    merged_k3 = 0.0
    merged_other = 0.0
    merged_markup_total = 0.0
    for grouped_ticket in _booking_group_sorted_tickets(booking_group):
        merged_ticket_ids.append(grouped_ticket.id)
        merged_total += parseFloat(grouped_ticket.grand_total or 0)
        ticket_passengers = _json_list(grouped_ticket.passengers_data)
        _ensure_passenger_internal_ids(ticket_passengers)
        grouped_journey = _json_dict(grouped_ticket.journey_data)
        grouped_financials = _ticket_financials(ticket_passengers, grouped_journey)
        merged_base += parseFloat(grouped_financials.get("base", 0))
        merged_k3 += parseFloat(grouped_financials.get("k3", 0))
        merged_other += parseFloat(grouped_financials.get("other", 0))
        merged_markup_total += parseFloat(grouped_financials.get("mu", 0))
        for passenger in ticket_passengers:
            passenger_copy = _clone_json(passenger)
            passenger_copy["source_ticket_id"] = grouped_ticket.id
            merged_passengers.append(passenger_copy)

    lead_payload["passengers"] = merged_passengers
    lead_payload["passenger_names"] = [p.get("name", "") for p in merged_passengers]
    lead_payload["grand_total"] = _round_money(merged_total)
    lead_payload.setdefault("journey", {})
    lead_payload["journey"]["consolidated_fare"] = {
        "base_fare": _round_money(merged_base),
        "k3_gst": _round_money(merged_k3),
        "other_taxes": _round_money(merged_other),
    }
    merged_passenger_count = len(merged_passengers)
    lead_payload["journey"]["global_markup"] = (
        _round_money(merged_markup_total / merged_passenger_count)
        if merged_passenger_count else 0.0
    )
    lead_payload["children"] = [
        {
            "id": child.id,
            "pnr": child.pnr,
            "ticket_status": child.ticket_status,
            "grand_total": child.grand_total,
        }
        for child in (lead_ticket.children or [])
    ]
    lead_payload["is_merged_view"] = True
    lead_payload["merged_ticket_ids"] = merged_ticket_ids
    lead_payload["merged_ticket_count"] = len(merged_ticket_ids)
    return lead_payload


def _collect_ticket_delete_side_effects(ticket, user_id):
    ledger_entries = LedgerEntry.query.filter_by(ticket_id=ticket.id, **get_org_scope()).all()
    mapped_entry = None
    if ticket.ledger_hash and ticket.ledger_hash.startswith("MAPPED_"):
        mapped_id = ticket.ledger_hash.replace("MAPPED_", "").strip()
        if mapped_id:
            mapped_entry = LedgerEntry.query.filter_by(id=mapped_id, **get_org_scope()).first()

    agg_ids = set()
    for entry in ledger_entries:
        agg_id = _delete_ledger_entry_with_reverse(entry, user_id)
        if agg_id:
            agg_ids.add(agg_id)
    if mapped_entry and mapped_entry not in ledger_entries:
        agg_id = _delete_ledger_entry_with_reverse(mapped_entry, user_id)
        if agg_id:
            agg_ids.add(agg_id)
    return agg_ids


def _delete_ticket_record(ticket, user_id):
    agg_ids = _collect_ticket_delete_side_effects(ticket, user_id)
    TicketRead.query.filter_by(user_id=user_id, ticket_id=ticket.id).delete(synchronize_session=False)
    db.session.delete(ticket)
    return agg_ids


def _delete_booking_group_records(booking_group, user_id, ticket_ids=None):
    selected_ids = set(ticket_ids or [])
    grouped_tickets = _booking_group_sorted_tickets(booking_group)
    if selected_ids:
        grouped_tickets = [ticket for ticket in grouped_tickets if ticket.id in selected_ids]
    agg_ids = set()
    for grouped_ticket in grouped_tickets:
        agg_ids.update(_delete_ticket_record(grouped_ticket, user_id))
    deleted_ids = {t.id for t in grouped_tickets}
    remaining = [ticket for ticket in _booking_group_sorted_tickets(booking_group) if ticket.id not in deleted_ids]
    if len(remaining) == 1:
        remaining[0].booking_group_id = None
        db.session.delete(booking_group)
    elif not remaining:
        db.session.delete(booking_group)
    return agg_ids, len(grouped_tickets)


def _create_ledger_entry_from_plan(agg_id, user_id, row_order, pnr, booking_by, entry_type, components, fee, remarks, ticket_id):
    entry = LedgerEntry(
        aggregator_id=agg_id,
        user_id=user_id,
        row_order=row_order,
        date=datetime.now().strftime("%d-%b-%Y"),
        pnr=pnr or "",
        basic=components["base"],
        k3=components["k3"],
        other_taxes=components["other"],
        mu=components["mu"],
        xxd=str(_round_money(fee)) if fee else "",
        ticket_total=_round_money(components["base"] + components["k3"] + components["other"] + components["mu"]),
        aggregator_total=_round_money(components["base"] + components["k3"] + components["other"]),
        booking_by=booking_by or "",
        entry_type=entry_type,
        remarks=remarks or "",
        ticket_id=ticket_id,
    )
    db.session.add(entry)
    db.session.flush()
    return entry


def _reverse_ticket_operation(operation):
    if not operation or operation.status == "reversed":
        return

    metadata = json.loads(operation.metadata_json or "{}")
    created_ticket_ids = metadata.get("created_ticket_ids", [])
    links = OperationLedgerLink.query.filter_by(operation_id=operation.id, **get_org_scope()).all()
    for link in links:
        entry = LedgerEntry.query.filter_by(id=link.ledger_entry_id, **get_org_scope()).first()
        if entry:
            db.session.delete(entry)
        db.session.delete(link)

    for ticket_id in created_ticket_ids:
        ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
        if ticket:
            db.session.delete(ticket)

    for snapshot in json.loads(operation.before_state or "[]"):
        _restore_ticket_snapshot(snapshot, operation.user_id)

    operation.status = "reversed"
    db.session.flush()
    if operation.aggregator_id:
        _recalc_running_balance(operation.aggregator_id, operation.user_id)


def _delete_ledger_entry_with_reverse(entry, user_id):
    if not entry:
        return None
    agg_id = entry.aggregator_id
    link = OperationLedgerLink.query.filter_by(ledger_entry_id=entry.id, **get_org_scope()).first()
    if link:
        operation = TicketOperation.query.filter_by(id=link.operation_id, **get_org_scope()).first()
        _reverse_ticket_operation(operation)
        # Clear ledger flags on tickets involved in this operation
        if operation:
            metadata = json.loads(operation.metadata_json or "{}")
            affected_ids = set()
            if operation.root_ticket_id:
                affected_ids.add(operation.root_ticket_id)
            affected_ids.update(metadata.get("updated_ticket_ids", []) or [])
            for snapshot in json.loads(operation.before_state or "[]"):
                if isinstance(snapshot, dict) and snapshot.get("id"):
                    affected_ids.add(snapshot["id"])
            for tid in affected_ids:
                t = Ticket.query.filter_by(id=tid, **get_org_scope()).first()
                if t and t.ledger_hash:
                    t.ledger_hash = None
                    t.last_aggregator = None
                    t.last_booked_by = None
    else:
        db.session.delete(entry)
        # If this ledger entry was directly tied to a ticket, clear ledger_hash
        if entry.ticket_id:
            ticket = Ticket.query.filter_by(id=entry.ticket_id, **get_org_scope()).first()
            if ticket and ticket.ledger_hash:
                ticket.ledger_hash = None
                ticket.last_aggregator = None
                ticket.last_booked_by = None
        # Also clear any tickets that were marked in-ledger for the same PNR/aggregator
        # If any ticket was mapped to this ledger entry, clear that mapping
        mapped = Ticket.query.filter(
            Ticket.organization_id == session.get('organization_id'),
            Ticket.ledger_hash == f"MAPPED_{entry.id}"
        ).all()
        for t in mapped:
            t.ledger_hash = None
            t.last_aggregator = None
            t.last_booked_by = None
    # Clear any tickets that were marked in-ledger for the same PNR/aggregator
    if entry.pnr:
        linked_tickets = Ticket.query.filter_by(
            pnr=entry.pnr,
            last_aggregator=entry.aggregator_id,
            **get_org_scope()
        ).all()
        for t in linked_tickets:
            if t.ledger_hash:
                t.ledger_hash = None
                t.last_aggregator = None
                t.last_booked_by = None
    return agg_id


_schema_cache = {"tables": None, "columns": {}}

def _add_column_if_missing(table_name, column_name, column_sql):
    """Add a column if it doesn't exist. Works on both SQLite and PostgreSQL."""
    inspector = inspect(db.engine)
    if _schema_cache["tables"] is None:
        _schema_cache["tables"] = set(inspector.get_table_names())
        
    if table_name not in _schema_cache["tables"]:
        return
        
    if table_name not in _schema_cache["columns"]:
        _schema_cache["columns"][table_name] = {column["name"] for column in inspector.get_columns(table_name)}
        
    existing_columns = _schema_cache["columns"][table_name]
    if column_name in existing_columns:
        return
        
    quoted_table_name = f'"{table_name}"' if table_name.lower() == "user" else table_name
    db.session.execute(text(f"ALTER TABLE {quoted_table_name} ADD COLUMN {column_name} {column_sql}"))
    db.session.commit()
    existing_columns.add(column_name)


def _create_indexes_if_missing():
    """Create indexes if they don't exist. Works on both SQLite and PostgreSQL."""
    statements = [
        "CREATE INDEX IF NOT EXISTS ix_ticket_operation_user_id ON ticket_operation (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_ticket_operation_root_ticket_id ON ticket_operation (root_ticket_id)",
        "CREATE INDEX IF NOT EXISTS ix_operation_ledger_link_operation_id ON operation_ledger_link (operation_id)",
        "CREATE INDEX IF NOT EXISTS ix_operation_ledger_link_ledger_entry_id ON operation_ledger_link (ledger_entry_id)",
        "CREATE INDEX IF NOT EXISTS ix_booking_group_user_id ON booking_group (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_booking_group_pnr ON booking_group (pnr)",
        "CREATE INDEX IF NOT EXISTS ix_ticket_booking_group_id ON ticket (booking_group_id)",
        "CREATE INDEX IF NOT EXISTS ix_ticket_user_created_at ON ticket (user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS ix_ticket_read_user_id ON ticket_read (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_ticket_read_ticket_id ON ticket_read (ticket_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_ticket_read_user_ticket ON ticket_read (user_id, ticket_id)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_user_start ON ownership_trip (user_id, start_date)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_user_list_order ON ownership_trip (user_id, start_date DESC, source_row ASC, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_owner ON ownership_trip (owner)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_source_row ON ownership_trip (source_row)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_version ON ownership_trip (version)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_last_status_update_date ON ownership_trip (last_status_update_date)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_master_sheet_url ON ownership_trip (master_sheet_url)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_next_reminder_due_date ON ownership_trip (next_reminder_due_date)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_employee_active ON ownership_employee (is_active)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_realtime_event_event_id ON ownership_realtime_event (event_id)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_realtime_event_created_at ON ownership_realtime_event (created_at)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_realtime_event_channel ON ownership_realtime_event (channel)",
        "CREATE INDEX IF NOT EXISTS ix_ownership_realtime_event_channel_created_at ON ownership_realtime_event (channel, created_at)",
    ]
    for statement in statements:
        db.session.execute(text(statement))
    db.session.commit()


def _upgrade_ticket_json_columns_for_postgres():
    engine = db.engine
    if engine.dialect.name != "postgresql":
        return
        
    inspector = inspect(engine)
    if _schema_cache["tables"] is None:
        _schema_cache["tables"] = set(inspector.get_table_names())
        
    if "ticket" not in _schema_cache["tables"]:
        return

    if "ticket" not in _schema_cache["columns"]:
        _schema_cache["columns"]["ticket"] = {column["name"]: str(column.get("type") or "").lower() for column in inspector.get_columns("ticket")}
    elif isinstance(next(iter(_schema_cache["columns"]["ticket"])), str):
        # We stored just a set of names in _add_column_if_missing, let's upgrade to full info for JSON checks if needed, but wait:
        _schema_cache["columns"]["ticket"] = {column["name"]: str(column.get("type") or "").lower() for column in inspector.get_columns("ticket")}
        
    columns = _schema_cache["columns"]["ticket"]
    json_columns = {
        "passengers_data": "[]",
        "segments_data": "[]",
        "journey_data": "{}",
        "raw_data": "{}",
    }

    for column_name, empty_json in json_columns.items():
        column_type = columns.get(column_name, "")
        if "jsonb" in column_type:
            continue
        if "json" in column_type:
            db.session.execute(text(
                f"ALTER TABLE ticket ALTER COLUMN {column_name} TYPE JSONB USING COALESCE({column_name}, CAST(:empty_json AS json))::jsonb"
            ), {"empty_json": empty_json})
            continue
        db.session.execute(text(
            f"""
            ALTER TABLE ticket
            ALTER COLUMN {column_name}
            TYPE JSONB
            USING CASE
                WHEN {column_name} IS NULL OR btrim({column_name}::text) IN ('', 'null') THEN CAST(:empty_json AS jsonb)
                ELSE {column_name}::jsonb
            END
            """
        ), {"empty_json": empty_json})
    db.session.commit()


def _upgrade_itinerary_json_columns_for_postgres():
    engine = db.engine
    if engine.dialect.name != "postgresql":
        return

    inspector = inspect(engine)
    if _schema_cache["tables"] is None:
        _schema_cache["tables"] = set(inspector.get_table_names())
        
    if "itinerary" not in _schema_cache["tables"]:
        return

    if "itinerary" not in _schema_cache["columns"]:
        _schema_cache["columns"]["itinerary"] = {column["name"]: str(column.get("type") or "").lower() for column in inspector.get_columns("itinerary")}
    elif isinstance(next(iter(_schema_cache["columns"]["itinerary"])), str):
        _schema_cache["columns"]["itinerary"] = {column["name"]: str(column.get("type") or "").lower() for column in inspector.get_columns("itinerary")}

    columns = _schema_cache["columns"]["itinerary"]
    column_type = columns.get("flights_data", "")
    if not column_type or "jsonb" in column_type:
        return
    if "json" in column_type:
        db.session.execute(text(
            """
            ALTER TABLE itinerary
            ALTER COLUMN flights_data
            TYPE JSONB
            USING COALESCE(flights_data, CAST(:empty_json AS json))::jsonb
            """
        ), {"empty_json": "[]"})
    else:
        db.session.execute(text(
            """
            ALTER TABLE itinerary
            ALTER COLUMN flights_data
            TYPE JSONB
            USING CASE
                WHEN flights_data IS NULL OR btrim(flights_data::text) IN ('', 'null') THEN CAST(:empty_json AS jsonb)
                ELSE flights_data::jsonb
            END
            """
        ), {"empty_json": "[]"})
    db.session.commit()


def _upgrade_ownership_json_columns_for_postgres():
    engine = db.engine
    if engine.dialect.name != "postgresql":
        return
        
    inspector = inspect(engine)
    if _schema_cache["tables"] is None:
        _schema_cache["tables"] = set(inspector.get_table_names())
        
    if "ownership_trip" not in _schema_cache["tables"]:
        return

    if "ownership_trip" not in _schema_cache["columns"]:
        _schema_cache["columns"]["ownership_trip"] = {column["name"]: str(column.get("type") or "").lower() for column in inspector.get_columns("ownership_trip")}
    elif isinstance(next(iter(_schema_cache["columns"]["ownership_trip"])), str):
        _schema_cache["columns"]["ownership_trip"] = {column["name"]: str(column.get("type") or "").lower() for column in inspector.get_columns("ownership_trip")}

    columns = _schema_cache["columns"]["ownership_trip"]
    json_columns = {
        "subtasks_json": "{}",
        "reminders_json": "[]",
        "raw_sheet_data": "{}",
    }
    for column_name, empty_json in json_columns.items():
        column_type = columns.get(column_name, "")
        if not column_type or "jsonb" in column_type:
            continue
        if "json" in column_type:
            db.session.execute(text(
                f"ALTER TABLE ownership_trip ALTER COLUMN {column_name} TYPE JSONB USING COALESCE({column_name}, CAST(:empty_json AS json))::jsonb"
            ), {"empty_json": empty_json})
        else:
            db.session.execute(text(
                f"""
                ALTER TABLE ownership_trip
                ALTER COLUMN {column_name}
                TYPE JSONB
                USING CASE
                    WHEN {column_name} IS NULL OR btrim({column_name}::text) IN ('', 'null') THEN CAST(:empty_json AS jsonb)
                    ELSE {column_name}::jsonb
                END
                """
            ), {"empty_json": empty_json})
    db.session.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_subtasks_json_gin ON ownership_trip USING GIN (subtasks_json)"
    ))
    db.session.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_ownership_trip_reminders_json_gin ON ownership_trip USING GIN (reminders_json)"
    ))
    db.session.commit()


def ensure_schema_compatibility():
    try:
        db.create_all()
    except Exception:
        db.session.rollback()

    _add_column_if_missing("ticket_operation", "updated_at", "TIMESTAMP")
    _add_column_if_missing("ticket_operation", "user_id", "VARCHAR")
    _add_column_if_missing("ticket_operation", "ticket_id", "VARCHAR")
    _add_column_if_missing("ticket_operation", "root_ticket_id", "VARCHAR")
    _add_column_if_missing("ticket_operation", "action_type", "VARCHAR(20)")
    _add_column_if_missing("ticket_operation", "scenario", "VARCHAR(40)")
    _add_column_if_missing("ticket_operation", "status", "VARCHAR(20) DEFAULT 'active'")
    _add_column_if_missing("ticket_operation", "aggregator_id", "VARCHAR")
    _add_column_if_missing("ticket_operation", "preview_data", "TEXT")
    _add_column_if_missing("ticket_operation", "before_state", "TEXT")
    _add_column_if_missing("ticket_operation", "after_state", "TEXT")
    _add_column_if_missing("ticket_operation", "metadata_json", "TEXT")
    _add_column_if_missing("ticket", "booking_group_id", "VARCHAR")
    _add_column_if_missing("ticket", "duplicate_status", "VARCHAR(20)")
    _add_column_if_missing("ticket", "duplicate_of_id", "VARCHAR")
    _add_column_if_missing("user", "last_ticket_seen_at", "TIMESTAMP")
    _add_column_if_missing("hotel_booking", "check_in_time", "VARCHAR(50)")
    _add_column_if_missing("hotel_booking", "check_out_time", "VARCHAR(50)")
    _add_column_if_missing("hotel_booking", "rooms_json", "TEXT")
    _add_column_if_missing("ownership_trip", "subtasks_json", "TEXT")
    _add_column_if_missing("ownership_trip", "reminders_json", "TEXT")
    _add_column_if_missing("ownership_trip", "raw_sheet_data", "TEXT")
    _add_column_if_missing("ownership_trip", "master_sheet_url", "TEXT")
    _add_column_if_missing("ownership_trip", "next_reminder_due_date", "DATE")
    _add_column_if_missing("ownership_trip", "version", "INTEGER NOT NULL DEFAULT 1")
    db.session.execute(text("UPDATE ownership_trip SET version = 1 WHERE version IS NULL"))
    db.session.commit()
    _backfill_ownership_master_sheet_urls()
    _backfill_ownership_next_reminder_due_dates()
    _add_column_if_missing("ownership_task_template_item", "reminder_days", "INTEGER")
    _drop_index_if_exists("ix_ownership_trip_statuses")
    _drop_ownership_column_if_exists("current_task")
    _drop_ownership_column_if_exists("task_status")
    _drop_ownership_column_if_exists("priority")

    _add_column_if_missing("operation_ledger_link", "created_at", "TIMESTAMP")
    _add_column_if_missing("operation_ledger_link", "user_id", "VARCHAR")
    _add_column_if_missing("operation_ledger_link", "operation_id", "VARCHAR")
    _add_column_if_missing("operation_ledger_link", "ledger_entry_id", "VARCHAR")

    _create_indexes_if_missing()
    _upgrade_ticket_json_columns_for_postgres()
    _upgrade_itinerary_json_columns_for_postgres()
    _upgrade_ownership_json_columns_for_postgres()
    try:
        _fix_retired_airport_codes()
    except Exception as e:
        db.session.rollback()
        print(f"[AIRPORT FIX] skipped: {e}")


def _fix_retired_airport_codes():
    """Tickets saved while Durgapur was mapped to DPA and Sohar to SOH. Safe to run repeatedly."""
    from copy import deepcopy
    from sqlalchemy import String, cast, or_
    from sqlalchemy.orm.attributes import flag_modified

    text_column = cast(Ticket.segments_data, String)
    for ticket in Ticket.query.filter(or_(text_column.like('%"DPA"%'), text_column.like('%"SOH"%'))).all():
        before = _json_list(ticket.segments_data)
        after = normalize_segment_airports(deepcopy(before))
        renamed = {}
        for old, new in zip(before, after):
            for key in ("departure", "arrival"):
                was = (old.get(key) or {}).get("airport")
                now = (new.get(key) or {}).get("airport")
                if was in ("DPA", "SOH") and now != was:
                    renamed[was] = now
        if not renamed:
            continue
        journey_text = json.dumps(_json_dict(ticket.journey_data))
        for was, now in renamed.items():
            journey_text = journey_text.replace(f'"{was}"', f'"{now}"')
        ticket.segments_data = after
        ticket.journey_data = json.loads(journey_text)
        flag_modified(ticket, "segments_data")
        flag_modified(ticket, "journey_data")
    db.session.commit()


# ==================== LEDGER ROUTES ====================

def _recalc_running_balance(aggregator_id, user_id):
    """Recalculate running balance for ALL entries in an aggregator from top to bottom."""
    entries = LedgerEntry.query.filter_by(
        aggregator_id=aggregator_id, user_id=user_id
    ).order_by(LedgerEntry.row_order).all()
    balance = 0.0
    for e in entries:
        # Same formula as test.py:  running_balance = prev_balance - aggregator_total
        balance = balance - (e.aggregator_total or 0)
        e.running_balance = balance
    db.session.commit()

def _entry_dict(e):
    return {
        "id": e.id, "aggregator_id": e.aggregator_id,
        "row_order": e.row_order,
        "invoice_no": e.invoice_no or "", "date": e.date or "",
        "pnr": e.pnr or "",
        "basic": e.basic or 0, "k3": e.k3 or 0,
        "other_taxes": e.other_taxes or 0, "mu": e.mu or 0,
        "xxd": e.xxd or "",
        "ticket_total": e.ticket_total or 0,
        "aggregator_total": e.aggregator_total or 0,
        "running_balance": e.running_balance or 0,
        "booking_by": e.booking_by or "",
        "entry_type": e.entry_type or "New",
        "billing": e.billing or "",
        "remarks": e.remarks or "",
        "seat_status": e.seat_status or "",
        "seat_remarks": e.seat_remarks or "",
        "meal_status": e.meal_status or "",
        "ticket_id": e.ticket_id or "",
    }

@app.route("/api/aggregators", methods=["GET"])
@login_required
def list_aggregators():
    aggs = Aggregator.query.filter_by(**get_org_scope()).order_by(Aggregator.created_at).all()
    return jsonify({"aggregators": [{"id": a.id, "name": a.name} for a in aggs]})

@app.route("/api/aggregators", methods=["POST"])
@login_required
def create_aggregator():
    data = request.get_json()
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Name is required"}), 400
    agg = Aggregator(name=name, **get_org_scope())
    db.session.add(agg)
    db.session.commit()
    return jsonify({"id": agg.id, "name": agg.name}), 201

@app.route("/api/aggregators/<agg_id>", methods=["DELETE"])
@login_required
def delete_aggregator(agg_id):
    agg = Aggregator.query.filter_by(id=agg_id, **get_org_scope()).first()
    if not agg:
        return jsonify({"error": "Not found"}), 404
    db.session.delete(agg)
    db.session.commit()
    return jsonify({"message": "Deleted"})

@app.route("/api/aggregators/<agg_id>/entries", methods=["GET"])
@login_required
def list_entries(agg_id):
    entries = LedgerEntry.query.filter_by(
        aggregator_id=agg_id, **get_org_scope()
    ).order_by(LedgerEntry.row_order).all()
    return jsonify({"entries": [_entry_dict(e) for e in entries]})

@app.route("/api/aggregators/<agg_id>/entries", methods=["POST"])
@login_required
def create_entry(agg_id):
    data = request.get_json() or {}
    # Determine next row_order
    last = LedgerEntry.query.filter_by(
        aggregator_id=agg_id, **get_org_scope()
    ).order_by(LedgerEntry.row_order.desc()).first()
    next_order = (last.row_order + 1) if last else 0

    basic = parseFloat(data.get("basic", 0))
    k3 = parseFloat(data.get("k3", 0))
    other_taxes = parseFloat(data.get("other_taxes", 0))
    mu = parseFloat(data.get("mu", 0))
    ticket_total = basic + k3 + other_taxes + mu
    aggregator_total = ticket_total - mu

    entry = LedgerEntry(
        aggregator_id=agg_id, **get_org_scope(),
        row_order=next_order,
        invoice_no=data.get("invoice_no", ""),
        date=data.get("date", datetime.now().strftime("%d-%b-%Y")),
        pnr=data.get("pnr", ""),
        basic=basic, k3=k3, other_taxes=other_taxes, mu=mu,
        xxd=data.get("xxd", ""),
        ticket_total=ticket_total,
        aggregator_total=aggregator_total,
        booking_by=data.get("booking_by", ""),
        entry_type=data.get("entry_type", "New"),
        billing=data.get("billing", ""),
        remarks=data.get("remarks", ""),
        seat_status=data.get("seat_status", ""),
        seat_remarks=data.get("seat_remarks", ""),
        meal_status=data.get("meal_status", ""),
        ticket_id=data.get("ticket_id", None),
    )
    db.session.add(entry)
    db.session.commit()
    _recalc_running_balance(agg_id, session['user_id'])
    return jsonify(_entry_dict(LedgerEntry.query.get(entry.id))), 201

@app.route("/api/ledger-entries/<entry_id>", methods=["PUT"])
@login_required
def update_entry(entry_id):
    entry = LedgerEntry.query.filter_by(id=entry_id, **get_org_scope()).first()
    if not entry:
        return jsonify({"error": "Not found"}), 404
    data = request.get_json() or {}
    for field in ["invoice_no", "date", "pnr", "xxd", "booking_by",
                   "entry_type", "billing", "remarks", "seat_status", "seat_remarks", "meal_status"]:
        if field in data:
            setattr(entry, field, data[field])
    for field in ["basic", "k3", "other_taxes", "mu"]:
        if field in data:
            setattr(entry, field, parseFloat(data[field]))
    # Recalc totals
    entry.ticket_total = entry.basic + entry.k3 + entry.other_taxes + entry.mu
    entry.aggregator_total = entry.ticket_total - entry.mu
    db.session.commit()
    _recalc_running_balance(entry.aggregator_id, session['user_id'])
    return jsonify(_entry_dict(LedgerEntry.query.get(entry.id)))

@app.route("/api/ledger-entries/<entry_id>", methods=["DELETE"])
@login_required
def delete_entry(entry_id):
    entry = LedgerEntry.query.filter_by(id=entry_id, **get_org_scope()).first()
    if not entry:
        return jsonify({"error": "Not found"}), 404
    agg_id = _delete_ledger_entry_with_reverse(entry, session['user_id'])

    db.session.commit()
    if agg_id:
        _recalc_running_balance(agg_id, session['user_id'])
    return jsonify({"message": "Deleted"})

@app.route("/api/tickets/<ticket_id>/add-to-ledger", methods=["POST"])
@login_required
def add_ticket_to_ledger(ticket_id):
    """Auto-populate a ledger entry from a ticket's fare data."""
    data = request.get_json() or {}
    agg_id = data.get("aggregator_id")
    booking_by = data.get("booking_by", "AB")
    if not agg_id:
        return jsonify({"error": "aggregator_id required"}), 400

    ticket = Ticket.query.get(ticket_id)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404

    passengers = _json_list(ticket.passengers_data)
    journey = _json_dict(ticket.journey_data)
    n_pax = len(passengers) if passengers else 1
    mu_per_pax = parseFloat(journey.get('global_markup', 0))
    mu_total = mu_per_pax * n_pax

    basic = 0.0; k3 = 0.0; other_taxes = 0.0
    c_fare = journey.get('consolidated_fare')
    if c_fare:
        basic = parseFloat(c_fare.get('base_fare', 0))
        k3 = parseFloat(c_fare.get('k3_gst', 0))
        other_taxes = parseFloat(c_fare.get('other_taxes', 0))
    else:
        for p in passengers:
            f = p.get('fare', {})
            basic += parseFloat(f.get('base_fare', 0))
            k3 += parseFloat(f.get('k3_gst', 0))
            other_taxes += parseFloat(f.get('other_taxes', 0))

    ticket_total = basic + k3 + other_taxes + mu_total
    aggregator_total = ticket_total - mu_total

    # Get current balance and next row order
    last = LedgerEntry.query.filter_by(
        aggregator_id=agg_id, **get_org_scope()
    ).order_by(LedgerEntry.row_order.desc()).first()
    
    curr_bal = last.running_balance if last else 0.0
    if curr_bal < aggregator_total:
        return jsonify({
            "error": "insufficient_balance",
            "message": f"Insufficient balance in ledger. Current: ₹{curr_bal}, Required: ₹{aggregator_total}",
            "current_balance": curr_bal,
            "required_amount": aggregator_total,
            "aggregator_id": agg_id
        }), 402

    next_order = (last.row_order + 1) if last else 0

    # Compute ledger hash to prevent duplicates
    fare_hash_data = f"{ticket.pnr}:{basic}:{k3}:{other_taxes}:{mu_total}:{ticket_total}"
    new_hash = hashlib.sha256(fare_hash_data.encode()).hexdigest()

    # Check for duplicate by hash
    if ticket.ledger_hash == new_hash:
        return jsonify({"error": "This ticket has already been added to a ledger with this exact fare data."}), 409
        
    # Check for duplicate by PNR (fallback)
    existing = LedgerEntry.query.filter_by(pnr=ticket.pnr, **get_org_scope()).first()
    if existing:
        # If it already exists in the ledger with this PNR, we mark the ticket as hashed and stop
        ticket.ledger_hash = new_hash
        db.session.commit()
        return jsonify({"error": f"PNR {ticket.pnr} already exists in the ledger. Mapping ticket record now."}), 409

    entry = LedgerEntry(
        aggregator_id=agg_id, **get_org_scope(),
        row_order=next_order,
        date=datetime.now().strftime("%d-%b-%Y"),
        pnr=ticket.pnr or "",
        basic=basic, k3=k3, other_taxes=other_taxes, mu=mu_total,
        ticket_total=ticket_total,
        aggregator_total=aggregator_total,
        booking_by=booking_by,
        entry_type="New",
        ticket_id=ticket_id,
    )
    db.session.add(entry)
    ticket.ledger_hash = new_hash
    ticket.last_aggregator = agg_id
    ticket.last_booked_by = booking_by
    db.session.commit()
    _recalc_running_balance(agg_id, session['user_id'])
    return jsonify({"message": "Added to ledger", "entry": _entry_dict(LedgerEntry.query.get(entry.id))}), 201


@app.route("/api/customers", methods=["GET"])
@login_required
def get_customers():
    """Get all customers for the logged-in user"""
    customers = Customer.query.filter_by(**get_org_scope()).all()
    
    return jsonify({
        "customers": [{
            "id": c.id,
            "name": c.name,
            "email": c.email,
            "phone": c.phone,
            "address": c.address,
            "customer_type": c.customer_type,
            "company_name": c.company_name,
            "gst_number": c.gst_number
        } for c in customers]
    })

@app.route("/api/customers", methods=["POST"])
@login_required
def create_customer():
    """Create a new customer"""
    try:
        data = request.get_json()
        
        if not data or not data.get('name'):
            return jsonify({"error": "Customer name is required"}), 400
        
        customer = Customer(
            name=data['name'],
            email=data.get('email'),
            phone=data.get('phone'),
            address=data.get('address'),
            customer_type=data.get('customer_type', 'passenger'),
            company_name=data.get('company_name'),
            gst_number=data.get('gst_number'), **get_org_scope()
        )
        
        db.session.add(customer)
        db.session.commit()
        
        return jsonify({
            "message": "Customer created successfully",
            "customer": {
                "id": customer.id,
                "name": customer.name,
                "email": customer.email,
                "phone": customer.phone,
                "customer_type": customer.customer_type
            }
        }), 201
        
    except Exception as e:
        db.session.rollback()
        print(f"Customer creation error: {str(e)}")
        return jsonify({"error": "Failed to create customer"}), 500

@app.route("/api/customers/<customer_id>", methods=["GET"])
@login_required
def get_customer(customer_id):
    """Get a specific customer"""
    customer = Customer.query.filter_by(id=customer_id, **get_org_scope()).first()
    
    if not customer:
        return jsonify({"error": "Customer not found"}), 404
    
    return jsonify({
        "id": customer.id,
        "name": customer.name,
        "email": customer.email,
        "phone": customer.phone,
        "address": customer.address,
        "customer_type": customer.customer_type,
        "company_name": customer.company_name,
        "gst_number": customer.gst_number
    })

# ==================== ITINERARY ROUTES ====================

@app.route("/api/parse-gds", methods=["POST"])
def parse_gds_text():
    """Parse GDS terminal text using the regex-based GDS parser.
    
    Accepts raw GDS text, parses all segments, auto-detects trip structure
    (round-trip with layovers, multi-city, etc.), and returns structured
    flight data ready for card rendering.
    """
    try:
        payload = request.get_json()
        if not payload:
            return jsonify({"error": "No data provided"}), 400

        raw_text = payload.get("text", "").strip()
        if not raw_text:
            return jsonify({"error": "No GDS text provided"}), 400

        from gds_parser import GDSParser
        parser = GDSParser()
        flights = parser.parse(raw_text)

        if not flights:
            return jsonify({"error": "Could not parse any flights from the GDS text. Check the format."}), 400

        print(f"[GDS-API] Parsed {len(flights)} flight(s) from GDS text")
        return jsonify({"flights": flights})

    except Exception as e:
        print(f"[ERROR] GDS parse endpoint: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": "Failed to parse GDS text: " + str(e)}), 500


@app.route("/parse", methods=["POST"])
def parse():
    """Parse flight information (public endpoint for initial parsing)"""
    try:
        payload = request.get_json()
        
        if not payload:
            print("[ERROR] No payload received")
            return jsonify({"error": "No data provided"}), 400

        raw_flights = payload.get("flights", [])
        fares_list = payload.get("fares", [])
        fare_mu_list = payload.get("fare_mu", [])   # Per-fare markups
        fare_svc_list = payload.get("fare_svc", []) # Per-fare service charges
        layover_flags = payload.get("layover_flags", [])
        multiple_flight_flags = payload.get("multiple_flight_flags", [])
        markup = payload.get("markup", 0)
        global_svc = payload.get("global_svc", 0)

        fare_extra_details_list = payload.get("fare_extra_details", [])
        
        if not raw_flights:
            print("[ERROR] No flights provided")
            return jsonify({"error": "No flights provided"}), 400

        # fares_list can be empty or have empty objects - that's OK, parser will extract
        if not isinstance(fares_list, list):
            print("[ERROR] fares_list is not a list")
            return jsonify({"error": "Invalid fares format"}), 400

        # Parse each flight
        parsed_flights = []
        
        for i, raw_text in enumerate(raw_flights):
            has_layover = layover_flags[i] if i < len(layover_flags) else False
            is_multiple = multiple_flight_flags[i] if i < len(multiple_flight_flags) else False
            
            # Get user-provided fares for this flight block
            user_fares = fares_list[i] if i < len(fares_list) else {}
            user_fare_mu = fare_mu_list[i] if i < len(fare_mu_list) else {}  # Per-fare MU
            user_fare_svc = fare_svc_list[i] if i < len(fare_svc_list) else {}  # Per-fare SVC
            user_fare_extras = fare_extra_details_list[i] if i < len(fare_extra_details_list) else {} # Per-fare extras
            
            if is_multiple:
                # Parse as multiple flights
                print(f"[DEBUG] Parsing multiple flights from block {i+1}")
                flights_parsed = extract_multiple_flights(raw_text, has_layover=has_layover)
                
                if not flights_parsed:
                    return jsonify({
                        "error": f"Block #{i+1}: Could not parse any flights. Check text format."
                    }), 400
                
                print(f"[DEBUG] Found {len(flights_parsed)} flights in block {i+1}")
                
                for j, flight_data in enumerate(flights_parsed):
                    # Only include fares that were checked by the user
                    flight_fares = {}
                    
                    for key, val in user_fares.items():
                        if key == "saver":
                            # If saver is checked, use manual value or extracted value
                            if val is not None:
                                flight_fares[key] = val
                            elif flight_data.get("saver_fare") is not None:
                                flight_fares[key] = flight_data["saver_fare"]
                            else:
                                flight_fares[key] = 0
                        else:
                            # Other fare types use manual values
                            flight_fares[key] = val
                    
                    flight_data["fares"] = flight_fares
                    flight_data["markup"] = markup
                    flight_data["fare_mu"] = user_fare_mu      # Per-fare markups
                    flight_data["fare_svc"] = user_fare_svc    # Per-fare service charges
                    flight_data["fare_extra_details"] = user_fare_extras # Per-fare extras
                    flight_data["service_charge"] = global_svc
                    flight_data["gst"] = int(global_svc * 0.18) if global_svc > 0 else 0
                    flight_data["is_editable"] = True  # Flag for cards from Multiple Flights mode
                    
                    # Remove the saver_fare field as it's now in fares
                    if "saver_fare" in flight_data:
                        del flight_data["saver_fare"]
                    
                    parsed_flights.append(flight_data)
            else:
                # Normal single flight parsing
                flight_data = extract_flight(raw_text, has_layover=has_layover)
                
                # Only include fares that were checked by the user
                flight_fares = {}
                for key, val in user_fares.items():
                    if key == "saver":
                        if val is not None:
                            flight_fares[key] = val
                        elif flight_data.get("saver_fare") is not None:
                            flight_fares[key] = flight_data["saver_fare"]
                        else:
                            flight_fares[key] = 0
                    else:
                        flight_fares[key] = val
                
                flight_data["fares"] = flight_fares
                flight_data["markup"] = markup
                flight_data["fare_mu"] = user_fare_mu      # Per-fare markups
                flight_data["fare_svc"] = user_fare_svc    # Per-fare service charges
                flight_data["fare_extra_details"] = user_fare_extras # Per-fare extras
                flight_data["service_charge"] = global_svc
                flight_data["gst"] = int(global_svc * 0.18) if global_svc > 0 else 0
                flight_data["is_editable"] = True
                
                # Remove the saver_fare field as it's now in fares
                if "saver_fare" in flight_data:
                    del flight_data["saver_fare"]
                
                parsed_flights.append(flight_data)

        return jsonify({"flights": parsed_flights})
        
    except Exception as e:
        print(f"[ERROR] Error in parse endpoint: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": "Failed to parse flights: " + str(e)}), 500

@app.route("/api/recalculate", methods=["POST"])
def recalculate():
    """Recalculate flight duration and offsets based on a new date"""
    try:
        data = request.get_json()
        if not data or 'flight' not in data or 'new_date' not in data:
            return jsonify({"error": "Missing flight data or new date"}), 400
        
        flight = data['flight']
        new_date = data['new_date']
        
        from query_parser import recalculate_with_date
        updated_flight = recalculate_with_date(flight, new_date)
        
        return jsonify({"flight": updated_flight})
    except Exception as e:
        print(f"Recalculate error: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


def _parse_flexible_flight_date(raw_value):
    text_value = (raw_value or "").strip() if isinstance(raw_value, str) else raw_value
    if not text_value or text_value in {"N/A", "Not Specified"}:
        return None
    if isinstance(text_value, datetime):
        return text_value

    for fmt in (
        "%Y-%m-%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d/%m/%y",
        "%d %b %Y",
        "%d %B %Y",
        "%d %b %y",
        "%d %B %y",
        "%b %d %Y",
        "%B %d %Y",
    ):
        try:
            return datetime.strptime(str(text_value), fmt)
        except Exception:
            pass

    try:
        import dateutil.parser
        return dateutil.parser.parse(str(text_value), dayfirst=True, fuzzy=True)
    except Exception:
        return None


def _parse_flexible_flight_time(raw_value):
    text_value = (raw_value or "").strip() if isinstance(raw_value, str) else str(raw_value or "").strip()
    if not text_value or text_value in {"N/A", "Not Specified"}:
        return None
    match = re.match(r"^(\d{1,2}):(\d{2})(?:\s*([AaPp][Mm]))?$", text_value)
    if not match:
        return None
    hours = int(match.group(1))
    minutes = int(match.group(2))
    meridiem = (match.group(3) or "").lower()
    if meridiem:
        if hours < 1 or hours > 12:
            return None
        if meridiem == "pm" and hours < 12:
            hours += 12
        if meridiem == "am" and hours == 12:
            hours = 0
    if hours < 0 or hours > 23 or minutes < 0 or minutes > 59:
        return None
    return hours, minutes


def _format_duration_minutes(total_minutes):
    if not total_minutes or total_minutes <= 0:
        return "N/A"
    hours = total_minutes // 60
    minutes = total_minutes % 60
    return f"{hours}h {minutes}m"


def _localize_airport_datetime(local_dt, airport_code):
    timezone_name = AIRPORT_TZ_MAP.get((airport_code or "").strip().upper())
    if not timezone_name:
        return None
    try:
        timezone = pytz.timezone(timezone_name)
        try:
            return timezone.localize(local_dt, is_dst=None)
        except pytz.AmbiguousTimeError:
            return timezone.localize(local_dt, is_dst=False)
        except pytz.NonExistentTimeError:
            return timezone.localize(local_dt + timedelta(hours=1), is_dst=True)
    except Exception:
        return None


def _elapsed_minutes_between_points(start_point, end_point, start_airport=None, end_airport=None):
    start_date = _parse_flexible_flight_date((start_point or {}).get("date"))
    end_date = _parse_flexible_flight_date((end_point or {}).get("date"))
    start_time = _parse_flexible_flight_time((start_point or {}).get("time"))
    end_time = _parse_flexible_flight_time((end_point or {}).get("time"))
    if not start_date or not end_date or not start_time or not end_time:
        return 0
    start_dt = datetime(
        start_date.year, start_date.month, start_date.day, start_time[0], start_time[1]
    )
    end_dt = datetime(
        end_date.year, end_date.month, end_date.day, end_time[0], end_time[1]
    )
    start_code = start_airport or (start_point or {}).get("airport")
    end_code = end_airport or (end_point or {}).get("airport")
    start_zoned = _localize_airport_datetime(start_dt, start_code)
    end_zoned = _localize_airport_datetime(end_dt, end_code)
    if start_zoned and end_zoned:
        diff_minutes = int(round((end_zoned.astimezone(pytz.utc) - start_zoned.astimezone(pytz.utc)).total_seconds() / 60.0))
    else:
        diff_minutes = int(round((end_dt - start_dt).total_seconds() / 60.0))
    if diff_minutes <= 0:
        diff_minutes += 1440
    return diff_minutes if diff_minutes > 0 else 0


def _recalculate_segment_timing_data(segments):
    from query_parser import DurationCalculator, DayOffsetCalculator

    recalculated_segments = _clone_json(segments or [])
    layovers = []
    adjustments = []
    current_cumulative_days = 0

    for seg_idx, seg in enumerate(recalculated_segments):
        _sync_segment_schedule_fields(seg)
        departure = seg.setdefault("departure", {})
        arrival = seg.setdefault("arrival", {})

        dep_airport = (departure.get("airport") or seg.get("departure_airport") or "").strip().upper()
        arr_airport = (arrival.get("airport") or seg.get("arrival_airport") or "").strip().upper()
        dep_time = departure.get("time") or seg.get("departure_time") or ""
        arr_time = arrival.get("time") or seg.get("arrival_time") or ""
        dep_date_obj = _parse_flexible_flight_date(departure.get("date") or seg.get("departure_date"))
        arr_date_obj = _parse_flexible_flight_date(arrival.get("date") or seg.get("arrival_date"))

        explicit_days_offset = None
        if dep_date_obj and arr_date_obj:
            explicit_days_offset = max((arr_date_obj.date() - dep_date_obj.date()).days, 0)

        duration_minutes = _elapsed_minutes_between_points(departure, arrival, dep_airport, arr_airport)
        duration_text = _format_duration_minutes(duration_minutes)
        days_offset = explicit_days_offset if explicit_days_offset is not None else DayOffsetCalculator.calculate(
            dep_time,
            arr_time,
            duration_text,
            dep_airport,
            arr_airport,
            dep_date_obj,
        )

        if seg_idx == 0:
            seg["layover_duration"] = "N/A"
            seg["layover"] = "N/A"
        else:
            prev_seg = recalculated_segments[seg_idx - 1]
            prev_arrival = prev_seg.get("arrival") or {}
            prev_arr_time = prev_arrival.get("time") or prev_seg.get("arrival_time") or ""
            prev_arr_date_obj = _parse_flexible_flight_date(prev_arrival.get("date") or prev_seg.get("arrival_date"))

            if prev_arr_date_obj and dep_date_obj:
                days_between = max((dep_date_obj.date() - prev_arr_date_obj.date()).days, 0)
            else:
                days_between = 0
                try:
                    prev_arr_dt = DurationCalculator.parse_time(prev_arr_time)
                    curr_dep_dt = DurationCalculator.parse_time(dep_time)
                    if prev_arr_dt and curr_dep_dt and curr_dep_dt < prev_arr_dt:
                        days_between = 1
                except Exception:
                    days_between = 0

            layover_minutes = _elapsed_minutes_between_points(prev_arrival, departure, prev_arrival.get("airport") or prev_seg.get("arrival_airport"), dep_airport)
            layover_text = _format_duration_minutes(layover_minutes)
            seg["layover_duration"] = layover_text
            seg["layover"] = layover_text
            layovers.append({
                "after_segment": seg_idx - 1,
                "duration": layover_text,
                "at_airport": dep_airport,
            })
            if days_between > 0:
                current_cumulative_days += days_between

        seg["days_offset"] = days_offset
        seg["duration_calculated"] = duration_text
        seg["duration_extracted"] = duration_text
        seg["duration"] = duration_text
        seg["accumulated_dep_days"] = current_cumulative_days
        current_cumulative_days += days_offset
        seg["accumulated_arr_days"] = current_cumulative_days
        _sync_segment_schedule_fields(seg)

    recalculated_segments = _annotate_segment_duration_warnings(recalculated_segments, clone=False)
    return {
        "segments": recalculated_segments,
        "layovers": layovers,
        "adjustments": adjustments,
    }


def _prepare_pdf_schedule_snapshot(segments, journey=None):
    prepared_segments = _sanitize_segments_for_storage(segments or [])
    prepared_journey = _clone_json(journey or {})
    for segment in prepared_segments:
        _sync_segment_schedule_fields(segment)

    existing_legs = prepared_journey.get("legs") if isinstance(prepared_journey.get("legs"), list) else []
    grouped_legs = _build_legs_from_data(prepared_segments, prepared_journey)
    normalized_legs = []
    for leg_idx, leg in enumerate(grouped_legs):
        existing_leg = existing_legs[leg_idx] if leg_idx < len(existing_legs) and isinstance(existing_legs[leg_idx], dict) else {}
        first_seg = prepared_segments[leg[0]] if leg else {}
        last_seg = prepared_segments[leg[-1]] if leg else {}
        normalized_legs.append({
            **existing_leg,
            "segments": leg,
            "from": ((first_seg.get("departure") or {}).get("airport") or existing_leg.get("from") or "").strip().upper(),
            "to": ((last_seg.get("arrival") or {}).get("airport") or existing_leg.get("to") or "").strip().upper(),
        })
    prepared_journey["legs"] = normalized_legs

    return prepared_segments, prepared_journey


@app.route("/api/tickets/recalculate-segments", methods=["POST"])
@login_required
def recalculate_ticket_segments():
    try:
        payload = request.get_json(silent=True) or {}
        segments = payload.get("segments")
        if not isinstance(segments, list):
            return jsonify({"error": "Segments payload is required"}), 400
        return jsonify(_recalculate_segment_timing_data(segments))
    except Exception as e:
        print(f"Ticket segment recalculation error: {str(e)}")
        return jsonify({"error": f"Failed to recalculate segment timings: {str(e)}"}), 500


@app.route("/api/render/cards-image", methods=["POST"])
def render_cards_image():
    try:
        payload = request.get_json() or {}
        last_error = None
        image_bytes = None
        cache_key = None
        for attempt in range(3):
            render_request = _build_render_request(payload)
            cache_key = render_request["cache_key"]
            try:
                image_bytes = _render_request_bytes(render_request, timeout=_PLAYWRIGHT_QUEUE_WAIT_SECONDS if attempt == 0 else (_PLAYWRIGHT_QUEUE_WAIT_SECONDS + 2))
                break
            except Exception as exc:
                last_error = exc
                _render_log("WARN", "Card render attempt failed", attempt=attempt + 1, cache_key=(cache_key or "")[:8], error=exc)
                with _render_jobs_lock:
                    _render_jobs.pop(cache_key, None)
                if attempt < 2:
                    try:
                        asyncio.run(_reset_playwright_browser())
                    except Exception:
                        pass
                    threading.Event().wait(0.2 * (attempt + 1))
                    continue
        if image_bytes is None:
            raise last_error or RuntimeError("Failed to render cards image")

        _store_render_cache(cache_key, image_bytes)
        _render_log("INFO", "Server-side card render succeeded", cache_key=(cache_key or "")[:8], bytes=len(image_bytes))

        return send_file(
            io.BytesIO(image_bytes),
            mimetype="image/png",
            as_attachment=False,
            download_name="flight-cards.png",
        )
    except Exception as e:
        app.logger.exception("Server-side card render failed")
        _render_log("ERROR", "Server-side card render failed", error=e)
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Failed to render cards image: {str(e)}"}), 500


@app.route("/api/render/cards-image/preload", methods=["POST"])
def preload_cards_image():
    try:
        payload = request.get_json() or {}
        render_request = _build_render_request(payload)
        cache_key = render_request["cache_key"]
        cached = _get_cached_render_bytes(cache_key)
        if cached is not None:
            return jsonify({"status": "cached", "cache_key": cache_key, "ready": True})
        _render_request_bytes(render_request, timeout=_PLAYWRIGHT_QUEUE_WAIT_SECONDS + 2)
        return jsonify({"status": "ready", "cache_key": cache_key, "ready": True})
    except Exception as e:
        app.logger.exception("Card image preload failed")
        return jsonify({"error": f"Failed to preload cards image: {str(e)}"}), 500


@app.route("/api/render/cards-preview/<token>", methods=["GET"])
def get_cards_preview_payload(token):
    preview_payload = _get_render_preview(token)
    if not preview_payload:
        return jsonify({"error": "Preview session expired"}), 404
    return jsonify(preview_payload)

@app.route("/api/itineraries", methods=["POST"])
@login_required
def save_itinerary():
    """Save a new itinerary"""
    try:
        data = request.get_json()
        
        if not data or not data.get('flights') or not data.get('final_text'):
            return jsonify({"error": "Missing required itinerary data"}), 400
        
        # Calculate total amount
        total_amount = 0
        markup = data.get('markup', 0)
        for flight in data['flights']:
            if 'fares' in flight:
                for fare_value in flight['fares'].values():
                    total_amount += fare_value + markup
        
        # Create itinerary
        itinerary = Itinerary(
            total_amount=total_amount,
            markup=data.get('markup', 0),
            status='draft',
            final_text=data['final_text'],
            flights_data=json.dumps(data['flights']), **get_org_scope(),
            billing_type=data.get('billing_type') or 'passenger',
            bill_to_name=data.get('bill_to_name'),
            bill_to_email=data.get('bill_to_email'),
            bill_to_phone=data.get('bill_to_phone'),
            bill_to_address=data.get('bill_to_address'),
            bill_to_company=data.get('bill_to_company'),
            bill_to_gst=data.get('bill_to_gst'),
            customer_id=data.get('customer_id')
        )
        
        db.session.add(itinerary)
        db.session.commit()
        
        return jsonify({
            "message": "Itinerary saved successfully",
            "itinerary_id": itinerary.id
        }), 201
        
    except Exception as e:
        db.session.rollback()
        print(f"Itinerary save error: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Failed to save itinerary: {str(e)}"}), 500

@app.route("/api/itineraries", methods=["GET"])
@login_required
def get_itineraries():
    """Get all itineraries for the logged-in user"""
    try:
        limit = max(int(request.args.get("limit", 0) or 0), 0)
    except (TypeError, ValueError):
        limit = 0
    try:
        offset = max(int(request.args.get("offset", 0) or 0), 0)
    except (TypeError, ValueError):
        offset = 0

    base_query = Itinerary.query.options(
        load_only(
            Itinerary.id,
            Itinerary.created_at,
            Itinerary.updated_at,
            Itinerary.total_amount,
            Itinerary.markup,
            Itinerary.status,
            Itinerary.billing_type,
            Itinerary.bill_to_name,
            Itinerary.hold_deadline,
            Itinerary.flights_data,
            Itinerary.customer_id,
            Itinerary.user_id,
        ),
        joinedload(Itinerary.customer).load_only(Customer.id, Customer.name),
        defer(Itinerary.raw_input_data),
    ).filter_by(**get_org_scope()).order_by(Itinerary.created_at.desc())
    total_count = base_query.count()
    itineraries_query = base_query.offset(offset)
    if limit:
        itineraries_query = itineraries_query.limit(limit)
    itineraries = itineraries_query.all()
    
    payload = {
        "itineraries": [{
            "id": i.id,
            "created_at": i.created_at.isoformat(),
            "updated_at": i.updated_at.isoformat(),
            "total_amount": i.total_amount,
            "markup": i.markup,
            "status": i.status,
            "billing_type": i.billing_type,
            "bill_to_name": i.bill_to_name,
            "flights_count": len(_json_list(i.flights_data)),
            "hold_deadline": i.hold_deadline.isoformat() if i.hold_deadline else None,
            "customer": {
                "name": i.customer.name if i.customer else None
            } if i.customer else None
        } for i in itineraries]
    }
    if limit:
        payload["limit"] = limit
    payload["total_count"] = total_count
    payload["offset"] = offset
    payload["returned_count"] = len(itineraries)
    payload["has_more"] = bool(limit and (offset + len(itineraries)) < total_count)
    return jsonify(payload)

@app.route("/api/itineraries/<itinerary_id>", methods=["GET"])
@login_required
def get_itinerary(itinerary_id):
    """Get a specific itinerary"""
    itinerary = Itinerary.query.filter_by(id=itinerary_id, **get_org_scope()).first()
    
    if not itinerary:
        return jsonify({"error": "Itinerary not found"}), 404
    
    return jsonify({
        "id": itinerary.id,
        "created_at": itinerary.created_at.isoformat(),
        "updated_at": itinerary.updated_at.isoformat(),
        "total_amount": itinerary.total_amount,
        "markup": itinerary.markup,
        "status": itinerary.status,
        "final_text": itinerary.final_text,
        "flights": _json_list(itinerary.flights_data),
        "billing_type": itinerary.billing_type,
        "bill_to_name": itinerary.bill_to_name,
        "bill_to_email": itinerary.bill_to_email,
        "bill_to_phone": itinerary.bill_to_phone,
        "bill_to_address": itinerary.bill_to_address,
        "bill_to_company": itinerary.bill_to_company,
        "bill_to_gst": itinerary.bill_to_gst,
        "customer": {
            "id": itinerary.customer.id,
            "name": itinerary.customer.name,
            "email": itinerary.customer.email
        } if itinerary.customer else None
    })

@app.route("/api/itineraries/<itinerary_id>", methods=["PUT"])
@login_required
def update_itinerary(itinerary_id):
    """Update an existing itinerary"""
    try:
        itinerary = Itinerary.query.filter_by(id=itinerary_id, **get_org_scope()).first()
        
        if not itinerary:
            return jsonify({"error": "Itinerary not found"}), 404
        
        data = request.get_json()
        
        if 'status' in data:
            itinerary.status = data['status']
        
        if 'flights' in data:
            itinerary.flights_data = json.dumps(data['flights'])
            
            # Recalculate total amount
            total_amount = 0
            for flight in data['flights']:
                if 'fares' in flight:
                    for fare_value in flight['fares'].values():
                        total_amount += fare_value + flight.get('markup', 0)
            itinerary.total_amount = total_amount
        
        if 'final_text' in data:
            itinerary.final_text = data['final_text']
        
        if 'billing_type' in data:
            itinerary.billing_type = data['billing_type']
        
        if 'bill_to_name' in data:
            itinerary.bill_to_name = data['bill_to_name']
        
        if 'bill_to_email' in data:
            itinerary.bill_to_email = data['bill_to_email']
        
        if 'bill_to_phone' in data:
            itinerary.bill_to_phone = data['bill_to_phone']
        
        if 'bill_to_address' in data:
            itinerary.bill_to_address = data['bill_to_address']
        
        if 'bill_to_company' in data:
            itinerary.bill_to_company = data['bill_to_company']
        
        if 'bill_to_gst' in data:
            itinerary.bill_to_gst = data['bill_to_gst']
        
        if 'customer_id' in data:
            itinerary.customer_id = data['customer_id']
        
        itinerary.updated_at = datetime.utcnow()
        
        db.session.commit()
        
        return jsonify({"message": "Itinerary updated successfully"})
        
    except Exception as e:
        db.session.rollback()
        print(f"Itinerary update error: {str(e)}")
        return jsonify({"error": "Failed to update itinerary"}), 500

@app.route("/api/itineraries/<itinerary_id>", methods=["DELETE"])
@login_required
def delete_itinerary(itinerary_id):
    """Delete an itinerary"""
    try:
        itinerary = Itinerary.query.filter_by(id=itinerary_id, **get_org_scope()).first()
        
        if not itinerary:
            return jsonify({"error": "Itinerary not found"}), 404
        
        db.session.delete(itinerary)
        db.session.commit()
        
        return jsonify({"message": "Itinerary deleted successfully"})
        
    except Exception as e:
        db.session.rollback()
        print(f"Itinerary deletion error: {str(e)}")
        return jsonify({"error": "Failed to delete itinerary"}), 500


# ==================== TICKET RECEIVE ENDPOINT ====================

@app.route("/api/tickets", methods=["POST"])
def receive_ticket():
    """Receive a ticket from the ticket parser and save to database"""
    # 1. Check API Key
    auth_header = request.headers.get("Authorization")
    if auth_header != f"Bearer {API_KEY}":
        print("Unauthorized request")
        return jsonify({"error": "Unauthorized"}), 401

    # 2. Get JSON data
    data = request.get_json()
    if not data:
        print("No JSON received")
        return jsonify({"error": "Invalid JSON"}), 400

    print("\n===== NEW TICKET RECEIVED =====")
    print(json.dumps(data, indent=2, default=str))
    print("=================================\n")

    return _save_parsed_ticket(data)


def _save_parsed_ticket(data, acting_user=None):
    """Save one parsed ticket payload. Used by the email parser and Smart Import."""
    try:
        booking = data.get("booking") or {}
        passengers = data.get("passengers") or []
        segments = data.get("segments") or []
        journey = data.get("journey") or {}
        metadata = data.get("metadata") or {}
        # Before legs are grouped: layover detection compares airport codes.
        normalize_segment_airports(segments)
        processing_batch_id = (
            (metadata.get("processing_batch_id") or metadata.get("batch_id") or data.get("processing_batch_id") or data.get("batch_id") or "").strip()
            if isinstance(metadata, dict) else str(data.get("processing_batch_id") or data.get("batch_id") or "").strip()
        )

        # Determine trip type - properly handle layovers
        # A layover exists when consecutive segments share airports
        # (arrival airport of seg N == departure airport of seg N+1)
        seg_count = len(segments)
        
        # First, group segments into logical legs (a leg = direct or layover flight)
        leg_indices = _build_legs_from_data(segments, journey)
        legs = [[segments[idx] for idx in indices] for indices in leg_indices if indices]
        
        # Also check journey data from parser for trip_type hint
        journey_trip_type = journey.get("trip_type", "").lower() if journey else ""
        
        num_legs = len(legs)
        if journey_trip_type in ["round_trip", "return"]:
            trip_type = "round_trip"
        elif journey_trip_type == "multi_city":
            trip_type = "multi_city"
        elif num_legs >= 3:
            trip_type = "multi_city"
        elif num_legs == 2:
            # Check if it's a round trip (second leg returns to origin of first leg)
            first_leg_origin = legs[0][0].get("departure", {}).get("airport", "").strip().upper()
            second_leg_dest = legs[1][-1].get("arrival", {}).get("airport", "").strip().upper()
            if first_leg_origin and second_leg_dest and first_leg_origin == second_leg_dest:
                trip_type = "round_trip"
            else:
                trip_type = "multi_city"
        else:
            trip_type = "one_way"

        # Smart Import belongs to whoever uploaded it; API tickets use the first user.
        user = acting_user or User.query.first()
        if not user:
            return jsonify({"error": "No users found in system"}), 400

        # Determine organization_id for API-created tickets
        _ticket_org_id = session.get('organization_id')
        if not _ticket_org_id:
            from models_rbac import Membership as _M
            _mem = _M.query.filter_by(user_id=user.id, is_active=True).first()
            if _mem:
                _ticket_org_id = _mem.organization_id

        passenger_count = len(passengers) or 1
        consolidated_fare = journey.get("consolidated_fare") if isinstance(journey, dict) else None
        if not isinstance(consolidated_fare, dict):
            duplicated_consolidated_candidate = None
            duplicated_rows = []
            for passenger in passengers:
                fare = passenger.get("fare") or {}
                duplicated_rows.append({
                    "base_fare": _round_money(parseFloat(fare.get("base_fare", 0))),
                    "k3_gst": _round_money(parseFloat(fare.get("k3_gst", 0))),
                    "other_taxes": _round_money(parseFloat(fare.get("other_taxes", 0))),
                    "total_fare": _round_money(parseFloat(fare.get("total_fare", 0))),
                })
            non_zero_rows = [
                row for row in duplicated_rows
                if row["base_fare"] or row["k3_gst"] or row["other_taxes"] or row["total_fare"]
            ]
            if len(non_zero_rows) > 1:
                first_row = non_zero_rows[0]
                all_identical = all(row == first_row for row in non_zero_rows[1:])
                if all_identical:
                    duplicated_consolidated_candidate = {
                        "base_fare": first_row["base_fare"],
                        "k3_gst": first_row["k3_gst"],
                        "other_taxes": first_row["other_taxes"],
                    }
            if duplicated_consolidated_candidate:
                journey["consolidated_fare"] = duplicated_consolidated_candidate
                consolidated_fare = duplicated_consolidated_candidate

        consolidated_components_total = 0.0
        if isinstance(consolidated_fare, dict):
            consolidated_components_total = (
                parseFloat(consolidated_fare.get("base_fare", 0)) +
                parseFloat(consolidated_fare.get("k3_gst", 0)) +
                parseFloat(consolidated_fare.get("other_taxes", 0))
            )

        received_grand_total = parseFloat(booking.get("grand_total", 0))
        if received_grand_total <= 0 and consolidated_components_total > 0:
            received_grand_total = consolidated_components_total + (
                parseFloat(journey.get("global_markup", 0)) * passenger_count
            )

        if received_grand_total > 0:
            final_grand_total = received_grand_total
        else:
            calculated_grand_total = 0
            pax_fares_found = False
            for p in passengers:
                f = p.get("fare") or {}
                total = f.get("total_fare")
                if total:
                    try:
                        calculated_grand_total += float(str(total).replace(',', ''))
                        pax_fares_found = True
                    except ValueError:
                        pass
            final_grand_total = calculated_grand_total if pax_fares_found else 0

        if consolidated_components_total > 0 and final_grand_total > 0:
            inferred_markup_total = max(final_grand_total - consolidated_components_total, 0.0)
            journey["global_markup"] = _round_money(inferred_markup_total / passenger_count) if passenger_count else 0.0

        # Compute uniform class
        uni_c = set()
        for seg in segments:
            bc = seg.get("booking_class")
            v = ""
            if isinstance(bc, dict):
                v = (bc.get("cabin") or bc.get("full_form") or "").strip().lower()
            elif isinstance(bc, str) and bc.strip():
                v = bc.strip().lower()
            if v and v != "n/a":
                uni_c.add(v)
        
        if len(uni_c) > 0:
            # If at least ONE valid inline class is present, we hide universal class
            final_class = "None"
        else:
            # If nothing was found inline (all N/A or empty), default to generic Economy
            final_class = booking.get("class_of_travel", "Economy").title()

        _ensure_passenger_internal_ids(passengers)
        
        # Normalize terminals (strip 'T' or 'Terminal' if it's like T1, Terminal 2) and Airport Codes
        for seg in segments:
            for point_key in ["departure", "arrival"]:
                point = seg.get(point_key)
                if isinstance(point, dict):
                    # Normalize Airport Code to Uppercase
                    if point.get("airport"):
                        point["airport"] = str(point["airport"]).strip().upper()
                        
                    # Normalize Terminal
                    if point.get("terminal"):
                        t_val = str(point["terminal"]).strip()
                        # case-insensitive check for 'Terminal ' or 'T' prefixes followed by digits
                        cleaned_t = t_val
                        if t_val.lower().startswith("terminal "):
                            cleaned_t = t_val[9:].strip()
                        elif t_val.upper().startswith("T") and len(t_val) > 1 and t_val[1:].isdigit():
                            cleaned_t = t_val[1:]
                        
                        if cleaned_t.isdigit():
                            point["terminal"] = cleaned_t

        with _ticket_receive_lock:
            # Create ticket
            ticket = Ticket(
                pnr=booking.get("pnr"),
                booking_date=booking.get("booking_date"),
                phone=booking.get("phone"),
                currency=booking.get("currency", "INR"),
                grand_total=final_grand_total,
                class_of_travel=final_class,
                trip_type=trip_type,
                passengers_data=passengers,
                segments_data=segments,
                journey_data=journey,
                raw_data=data,
                status="unmatched",
                user_id=user.id,
                organization_id=_ticket_org_id,
                parser_version=metadata.get("parser_version")
            )

        # ── Duplicate Detection ────────────────────────────────────────────
            # Duplicate detection must run inside the receive lock so near-simultaneous
            # deliveries cannot both miss each other and enter the main dashboard.
            is_duplicate = False
            duplicate_of = None
            new_pnr = (booking.get("pnr") or "").strip().upper()

            if new_pnr:
                new_sectors = []
                for seg in segments:
                    dep_ap = (seg.get("departure") or {}).get("airport", "").strip().upper()
                    arr_ap = (seg.get("arrival") or {}).get("airport", "").strip().upper()
                    if dep_ap and arr_ap:
                        new_sectors.append(f"{dep_ap}-{arr_ap}")
                new_sectors_key = "|".join(new_sectors)

                new_pax_names = sorted([
                    _normalize_passenger_name(p.get("name", ""))
                    for p in passengers if p.get("name")
                ])
                new_pax_key = "|".join(new_pax_names)

                from sqlalchemy import or_
                existing_tickets = Ticket.query.filter(
                    Ticket.pnr == new_pnr,
                    Ticket.organization_id == _ticket_org_id,
                    or_(Ticket.duplicate_status.is_(None), Ticket.duplicate_status.in_(["approved"])),
                ).order_by(Ticket.created_at.asc()).all()

                for existing in existing_tickets:
                    ex_segments = _json_list(existing.segments_data)
                    ex_passengers = _json_list(existing.passengers_data)

                    ex_sectors = []
                    for s in ex_segments:
                        dep_ap = (s.get("departure") or {}).get("airport", "").strip().upper()
                        arr_ap = (s.get("arrival") or {}).get("airport", "").strip().upper()
                        if dep_ap and arr_ap:
                            ex_sectors.append(f"{dep_ap}-{arr_ap}")
                    ex_sectors_key = "|".join(ex_sectors)

                    ex_pax_names = sorted([
                        _normalize_passenger_name(p.get("name", ""))
                        for p in ex_passengers if p.get("name")
                    ])
                    ex_pax_key = "|".join(ex_pax_names)

                    if (new_sectors_key and new_sectors_key == ex_sectors_key and new_pax_key == ex_pax_key
                            and not flight_differences(segments, ex_segments)):
                        is_duplicate = True
                        duplicate_of = existing.id
                        break

            if is_duplicate:
                ticket.duplicate_status = "pending"
                ticket.duplicate_of_id = duplicate_of
                print(f"[DUPLICATE] Ticket quarantined - PNR {new_pnr} is a suspected duplicate of {duplicate_of}")

            # Try to match against issued itineraries
            matched = False
            pnr = booking.get("pnr", "").strip().upper()
            if pnr:
                # Match by PNR in itinerary flights_data
                issued_itineraries = Itinerary.query.filter(
                    Itinerary.status.in_(['confirmed', 'issued'])
                ).all()
                for itin in issued_itineraries:
                    if pnr.lower() in json.dumps(_json_list(itin.flights_data)).lower():
                        ticket.matched_itinerary_id = itin.id
                        ticket.status = "matched"
                        matched = True
                        break

            db.session.add(ticket)
            db.session.commit()
        if processing_batch_id:
            _mark_ticket_processing_received(processing_batch_id)
        _publish_ticket_dashboard_event(
            user.id,
            event_type="ticket_created",
            ticket_id=ticket.id,
            batch_id=processing_batch_id or None,
        )

        return jsonify({
            "status": "accepted",
            "ticket_id": ticket.id,
            "matched": matched,
            "matched_itinerary_id": ticket.matched_itinerary_id,
            "is_duplicate": is_duplicate,
            "duplicate_of_id": duplicate_of,
            "processing_batch_id": processing_batch_id or None,
        }), 201

    except Exception as e:
        db.session.rollback()
        print(f"Ticket receive error: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Failed to process ticket: {str(e)}"}), 500


# ==================== TICKET SMART IMPORT ====================

_SMART_IMPORT_MAX_BYTES = 10 * 1024 * 1024


@app.route("/api/tickets/smart-import", methods=["POST"])
@login_required
def smart_import_ticket():
    """Parse an uploaded ticket PDF or pasted text with the email parser's pipeline."""
    upload = request.files.get("file")
    raw_text = (request.form.get("text") or "").strip()

    if upload and upload.filename:
        pdf_bytes = upload.read(_SMART_IMPORT_MAX_BYTES + 1)
        if len(pdf_bytes) > _SMART_IMPORT_MAX_BYTES:
            return jsonify({"error": "The PDF is larger than 10 MB."}), 413
        try:
            import fitz  # PyMuPDF, same extraction as the email parser
            with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
                raw_text = "".join(page.get_text() for page in doc).strip()
        except Exception:
            app.logger.exception("Smart Import could not read the PDF")
            return jsonify({"error": "Could not read that file. Upload a PDF ticket."}), 400
        if not raw_text:
            return jsonify({"error": "This PDF has no selectable text (it is a scan). Paste the ticket text instead."}), 400

    if not raw_text:
        return jsonify({"error": "Upload a PDF or paste the ticket text."}), 400

    user = User.query.get(session["user_id"])
    if not user:
        return jsonify({"error": "User not found"}), 404

    try:
        from ticket_parser.parse_pipeline import parse_ticket_text
        from ticket_parser.llm_extractor import _extract_pnr
        parsed = parse_ticket_text(raw_text)
    except Exception:
        app.logger.exception("Smart Import parsing failed")
        return jsonify({"error": "The parser failed on this ticket. Please try again."}), 502

    parsed = [ticket for ticket in parsed if ticket.get("segments")]
    if not parsed:
        return jsonify({"error": "No flights found in this ticket."}), 422

    pnr = _extract_pnr(raw_text)
    saved, failed = [], []
    for ticket in parsed:
        if pnr and (ticket.get("booking") or {}).get("pnr") in (None, "", "N/A"):
            ticket.setdefault("booking", {})["pnr"] = pnr
        response, status = _save_parsed_ticket(ticket, acting_user=user)
        body = response.get_json()
        if status == 201:
            body["airport_check"] = (ticket.get("metadata") or {}).get("airport_check")
            saved.append(body)
        else:
            failed.append(body.get("error", "Could not save the ticket."))

    if not saved:
        return jsonify({"error": failed[0]}), 500
    return jsonify({"tickets": saved, "errors": failed}), 201


# ==================== TICKETS PAGE ====================


@app.route("/tickets")
@login_required
def tickets_page():
    """Serve the tickets dashboard page"""
    return render_template(
        'tickets.html',
        airline_codes=AIRLINE_CODES,
        airport_codes=AIRPORT_CODES,
        airport_city_aliases=CITY_ALIASES,
        airport_geo_map=AIRPORT_GEO,
        airport_tz_map=AIRPORT_TZ_MAP,
    )


# ==================== HOTEL BOOKING ROUTES ====================

@app.route("/hotels")
@login_required
def hotels_page():
    """Serve the hotel bookings dashboard page."""
    return render_template('hotels.html', booking_id="")


@app.route("/hotels/<booking_id>")
@login_required
def hotel_detail_page(booking_id):
    """Serve the hotel booking detail page."""
    return render_template('hotels.html', booking_id=booking_id)


@app.route("/api/hotels/parse", methods=["POST"])
@login_required
def hotel_parse():
    """
    Parse hotel booking from uploaded PDF or raw text.

    Accepts multipart/form-data:
        file  (optional) — PDF file
        text  (optional) — raw booking text

    Returns BookingData JSON with image_url auto-fetched.
    """
    from hotel_parser import HotelParser
    from hotel_image import HotelImageService

    raw_text = ""

    # ── 1. Extract text ───────────────────────────────────────────────────────
    if "file" in request.files:
        f = request.files["file"]
        if f and f.filename:
            try:
                import pdfplumber
                import tempfile
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                    f.save(tmp.name)
                    with pdfplumber.open(tmp.name) as pdf:
                        raw_text = "\n".join(
                            page.extract_text() or "" for page in pdf.pages
                        )
                os.unlink(tmp.name)
            except ImportError:
                # Fallback: read as bytes and try pytesseract
                try:
                    import pytesseract
                    from PIL import Image
                    import fitz  # PyMuPDF
                    f.seek(0)
                    pdf_bytes = f.read()
                    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
                    raw_text = "\n".join(
                        page.get_text() for page in doc
                    )
                except Exception as e2:
                    return jsonify({"error": f"Could not extract PDF text: {e2}"}), 400
            except Exception as exc:
                return jsonify({"error": f"PDF extraction failed: {exc}"}), 400

    # ── 2. Use raw text if no file (or file gave empty text) ─────────────────
    if not raw_text:
        raw_text = (request.form.get("text") or
                    (request.get_json(silent=True) or {}).get("text", ""))

    if not raw_text or not raw_text.strip():
        return jsonify({"error": "No text or file content provided."}), 400

    # ── 3. Parse via LLM ─────────────────────────────────────────────────────
    try:
        parser = HotelParser()
        data = parser.parse(raw_text)
    except Exception as exc:
        return jsonify({"error": f"Parsing failed: {exc}"}), 500

    # ── 4. Enrich with hotel image ────────────────────────────────────────────
    try:
        svc = HotelImageService()
        data["image_url"] = svc.fetch_image(data.get("hotel_name") or "")
    except Exception:
        data["image_url"] = None

    return jsonify({"success": True, "data": data}), 200


@app.route("/api/hotels/fetch-image", methods=["POST"])
@login_required
def hotel_fetch_image():
    """Refresh hotel image from the hotel name (re-enrichment)."""
    from hotel_image import HotelImageService
    body = request.get_json(silent=True) or {}
    hotel_name = (body.get("hotel_name") or "").strip()
    if not hotel_name:
        return jsonify({"error": "hotel_name is required"}), 400
    svc = HotelImageService()
    url = svc.fetch_image(hotel_name)
    return jsonify({"image_url": url}), 200


@app.route("/api/hotels/upload-image", methods=["POST"])
@login_required
def hotel_upload_image():
    """Upload a custom hotel image, overriding the auto-fetched one."""
    from hotel_image import HotelImageService
    if "image" not in request.files:
        return jsonify({"error": "No image file provided (field: 'image')"}), 400
    f = request.files["image"]
    try:
        svc = HotelImageService()
        url = svc.save_uploaded_image(f)
        if not url:
            return jsonify({"error": "Failed to save image"}), 500
        return jsonify({"image_url": url}), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Upload failed: {exc}"}), 500


def _hotel_fit(field, value):
    """Cut a text value to its column size. Postgres refuses an over-long string (a supplier's whole room description in
    one line, for instance) and the save then failed with a server error instead of storing the booking."""
    from models import HotelBooking
    col = HotelBooking.__table__.columns.get(field)
    size = getattr(getattr(col, "type", None), "length", None)
    if size and isinstance(value, str) and len(value) > size:
        return value[: size - 1].rstrip() + "…"
    return value


@app.route("/api/hotels", methods=["POST"])
@login_required
def hotel_create():
    """Save a hotel booking to the database."""
    from models import HotelBooking
    data = request.get_json(silent=True) or {}
    fit = _hotel_fit
    booking = HotelBooking(
        user_id=session["user_id"],
        organization_id=session.get("organization_id"),
        booking_id=fit("booking_id", data.get("booking_id")),
        hotel_name=fit("hotel_name", data.get("hotel_name")),
        hotel_address=data.get("hotel_address"),
        hotel_phone=fit("hotel_phone", data.get("hotel_phone")),
        guest_name=fit("guest_name", data.get("guest_name")),
        num_guests=data.get("num_guests"),
        check_in_date=fit("check_in_date", data.get("check_in_date")),
        check_out_date=fit("check_out_date", data.get("check_out_date")),
        check_in_time=fit("check_in_time", data.get("check_in_time")),
        check_out_time=fit("check_out_time", data.get("check_out_time")),
        room_type=fit("room_type", data.get("room_type")),
        room_count=data.get("room_count") or 1,
        rooms_json=json.dumps(data.get("rooms") or []),
        amenities_json=json.dumps(data.get("amenities") or []),
        meal_plan=fit("meal_plan", data.get("meal_plan")),
        total_amount=data.get("total_amount"),
        currency=fit("currency", data.get("currency")),
        special_instructions=data.get("special_instructions"),
        image_url=data.get("image_url"),
        raw_text=data.get("raw_text", ""),
    )
    db.session.add(booking)
    try:
        db.session.commit()
    except Exception as exc:  # answer in JSON so the page can show the reason instead of "Network error"
        db.session.rollback()
        return jsonify({"error": f"Could not save the booking ({exc.__class__.__name__})."}), 500
    return jsonify({"success": True, "id": booking.id}), 201


@app.route("/api/hotels", methods=["GET"])
@login_required
def hotel_list():
    """List all hotel bookings for the current user."""
    from models import HotelBooking
    org_id = session.get("organization_id")
    cache_key = f"hotels_list_{org_id}"
    cached = _dashboard_cache.get_json(cache_key)
    if cached is not None:
        return jsonify(cached), 200

    bookings = HotelBooking.query.filter_by(
        **get_org_scope()
    ).order_by(HotelBooking.created_at.desc()).all()
    
    result = [b.to_dict() for b in bookings]
    _dashboard_cache.set_json(cache_key, result, 60)
    return jsonify(result), 200


@app.route("/api/hotels/<booking_id>", methods=["GET"])
@login_required
def hotel_get(booking_id):
    """Get a single hotel booking."""
    from models import HotelBooking
    org_id = session.get("organization_id")
    cache_key = f"hotel_{booking_id}_{org_id}"
    cached = _dashboard_cache.get_json(cache_key)
    if cached is not None:
        return jsonify(cached), 200

    b = HotelBooking.query.filter_by(
        id=booking_id, **get_org_scope()
    ).first()
    if not b:
        return jsonify({"error": "Hotel booking not found"}), 404
        
    result = b.to_dict()
    _dashboard_cache.set_json(cache_key, result, 60)
    return jsonify(result), 200


@app.route("/api/hotels/<booking_id>", methods=["PUT"])
@login_required
def hotel_update(booking_id):
    """Update a hotel booking (editable dashboard fields + image override)."""
    from models import HotelBooking
    org_id = session.get("organization_id")
    b = HotelBooking.query.filter_by(
        id=booking_id, **get_org_scope()
    ).first()
    if not b:
        return jsonify({"error": "Hotel booking not found"}), 404
    data = request.get_json(silent=True) or {}
    for field in (
        "hotel_name", "hotel_address", "hotel_phone", "guest_name",
        "num_guests", "check_in_date", "check_out_date", "check_in_time",
        "check_out_time", "room_type", "room_count", "meal_plan", "total_amount", "currency",
        "special_instructions", "image_url", "booking_id", "show_paid_logo",
    ):
        if field in data:
            setattr(b, field, _hotel_fit(field, data[field]))
    if "amenities" in data:
        b.amenities_json = json.dumps(data["amenities"] or [])
    if "rooms" in data:
        b.rooms_json = json.dumps(data["rooms"] or [])
    try:
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        return jsonify({"error": f"Could not save the changes ({exc.__class__.__name__})."}), 500

    _dashboard_cache.set_json(f"hotels_list_{org_id}", None, 1)
    _dashboard_cache.set_json(f"hotel_{booking_id}_{org_id}", None, 1)
    
    return jsonify({"success": True, "data": b.to_dict()}), 200


@app.route("/api/hotels/<booking_id>", methods=["DELETE"])
@login_required
def hotel_delete(booking_id):
    """Delete a hotel booking."""
    from models import HotelBooking
    org_id = session.get("organization_id")
    b = HotelBooking.query.filter_by(
        id=booking_id, **get_org_scope()
    ).first()
    if not b:
        return jsonify({"error": "Hotel booking not found"}), 404
    db.session.delete(b)
    db.session.commit()
    
    _dashboard_cache.set_json(f"hotels_list_{org_id}", None, 1)
    _dashboard_cache.set_json(f"hotel_{booking_id}_{org_id}", None, 1)
    
    return jsonify({"success": True}), 200


@app.route("/api/hotels/<booking_id>/pdf", methods=["GET", "POST"])
@login_required
def hotel_pdf_generate(booking_id):
    """
    Generate a Hotel Voucher PDF.

    Accepts optional JSON body with edited fields (same pattern as ticket PDF).
    Uses hotel_pdf.draw_hotel_voucher — which reuses ALL primitives from ticket_pdf.
    """
    import io as _io
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.lib.pagesizes import A4
    import importlib
    import hotel_pdf
    importlib.reload(hotel_pdf)
    from hotel_pdf import draw_hotel_voucher
    from models import HotelBooking

    b = HotelBooking.query.filter_by(
        id=booking_id, **get_org_scope()
    ).first()
    if not b:
        return jsonify({"error": "Hotel booking not found"}), 404

    # Allow client-side edited snapshot (mirrors ticket PDF pattern)
    payload = request.get_json(silent=True) or {}
    data = b.to_dict()
    # Overlay any client-edited fields
    for key, val in payload.items():
        if key in data:
            data[key] = val
    # Image override: if uploaded_image_url is in payload, use it
    if payload.get("uploaded_image_url"):
        data["image_url"] = payload["uploaded_image_url"]
    elif not data.get("image_url"):
        data["image_url"] = "/resort.png"
    data["show_paid_logo"] = bool(payload.get("show_paid_logo"))
    
    image_url = data.get("image_url")
    img_bytes = None
    if image_url and not (image_url == "/resort.png" or str(image_url).endswith("/resort.png") or image_url.startswith("/uploads/")):
        cache_key = f"hotel_img:{image_url}"
        img_bytes = _dashboard_cache.get_bytes(cache_key)
        if not img_bytes:
            try:
                import urllib.request
                req = urllib.request.Request(image_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    img_bytes = resp.read()
                if img_bytes:
                    _dashboard_cache.set_bytes(cache_key, img_bytes, 86400 * 7) # 7 days caching
            except Exception as e:
                print(f"Failed to fetch hotel image: {e}")
    data["img_bytes"] = img_bytes

    buffer = _io.BytesIO()
    c = pdf_canvas.Canvas(buffer, pagesize=A4)
    draw_hotel_voucher(c, data)
    c.save()
    buffer.seek(0)

    import re as _re
    hotel_name = data.get("hotel_name") or "Hotel"
    checkin_raw = data.get("check_in_date") or ""
    date_str = ""
    if checkin_raw:
        try:
            from dateutil.parser import parse as _parse_date
            dt = _parse_date(checkin_raw)
            date_str = " " + dt.strftime("%d %b %y")
        except Exception:
            date_str = " " + str(checkin_raw).replace("/", "-")
            
    filename = f"{hotel_name}{date_str}.pdf"
    filename = _re.sub(r'[\\/*?:"<>|]', "", filename)

    return send_file(
        buffer,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=filename,
    )


# Serve uploaded hotel images
@app.route("/uploads/hotel_images/<filename>")
def serve_hotel_image(filename):
    from werkzeug.utils import safe_join
    img_dir = os.path.join(os.path.dirname(__file__), "uploads", "hotel_images")
    return send_from_directory(img_dir, filename)


@app.route("/settings")
@login_required
def settings_page():
    """Serve the settings page"""
    user = User.query.get(session['user_id'])
    return render_template('settings.html', user=user)




# ==================== NOTIFICATION PANEL APIs ====================

@app.route("/api/tickets/processing", methods=["POST"])
def notify_ticket_processing():
    """Register a parser-side processing batch before parsed ticket JSONs arrive."""
    auth_header = request.headers.get("Authorization")
    if auth_header != f"Bearer {API_KEY}":
        return jsonify({"error": "Unauthorized"}), 401

    payload = request.get_json() or {}
    if payload.get("status") == "failed":
        batch_id = str(payload.get("batch_id") or "").strip()
        for waiting_user_id in _end_ticket_processing_batch(batch_id):
            _publish_ticket_dashboard_event(waiting_user_id, event_type="processing_batch_failed", batch_id=batch_id)
        return jsonify({"status": "cleared", "batch_id": batch_id})
    try:
        user_id, batch_id = _register_ticket_processing_batch(payload)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    batches = _get_user_ticket_processing_batches(user_id)
    processing_count = sum(int(batch.get("display_count", batch.get("pending_count", 0))) for batch in batches)
    _publish_ticket_dashboard_event(
        user_id,
        event_type="processing_batch_started",
        batch_id=batch_id,
    )
    return jsonify({
        "status": "accepted",
        "user_id": user_id,
        "batch_id": batch_id,
        "processing_count": processing_count,
        "processing_batches": batches,
    }), 202

@app.route("/api/tickets/notifications", methods=["GET"])
@login_required
def get_ticket_notifications():
    """Return notification counts for PNR merge groups and pending duplicates."""
    user_id = session["user_id"]
    cached_payload, cache_key = _dashboard_cache_get("notifications", user_id)
    if cached_payload is not None:
        return _jsonify_dashboard_cache_payload(_with_live_fields(user_id, cached_payload), "HIT", "tickets-notifications")

    payload = _ticket_notifications_payload(user_id)
    _dashboard_cache_set(cache_key, payload, _TICKET_NOTIFICATIONS_CACHE_TTL_SECONDS)
    return _jsonify_dashboard_cache_payload(payload, "MISS", "tickets-notifications")


@app.route("/api/tickets/stream", methods=["GET"])
def tickets_stream():
    """Stream dashboard updates to the browser. Returns 204 if unauthorized to stop SSE retry loops."""
    if "user_id" not in session:
        return "", 204

    user_id = session["user_id"]
    
    # Fetch data first, outside the generator, to avoid holding a DB connection open
    try:
        notifications_data = _ticket_notifications_payload(user_id)
    except Exception:
        db.session.rollback()
        notifications_data = {}
    finally:
        # Explicit clean-up before entering the long-lived generator
        db.session.remove()
        try:
            from extensions_v2 import db_session
            db_session.remove()
        except Exception:
            pass

    listener = queue.Queue(maxsize=32)
    with _ticket_dashboard_streams_lock:
        _ticket_dashboard_streams.setdefault(user_id, []).append(listener)

    cleanup_state = {"done": False}

    def cleanup_listener():
        if cleanup_state["done"]:
            return
        cleanup_state["done"] = True
        with _ticket_dashboard_streams_lock:
            listeners = _ticket_dashboard_streams.get(user_id) or []
            if listener in listeners:
                listeners.remove(listener)
            if not listeners and user_id in _ticket_dashboard_streams:
                _ticket_dashboard_streams.pop(user_id, None)

    def event_generator():
        try:
            yield "retry: 5000\n\n"
            initial_payload = {
                "event": "connected",
                "timestamp": datetime.utcnow().isoformat() + "Z",
                "notifications": notifications_data,
            }
            yield f"data: {json.dumps(initial_payload)}\n\n"
            last_ping = datetime.utcnow()
            while True:
                try:
                    payload = listener.get(timeout=20)
                    yield f"data: {json.dumps(payload)}\n\n"
                except queue.Empty:
                    last_ping = datetime.utcnow()
                    yield f"event: ping\ndata: {json.dumps({'timestamp': last_ping.isoformat() + 'Z'})}\n\n"
        finally:
            cleanup_listener()

    response = Response(stream_with_context(event_generator()), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    response.headers["Connection"] = "keep-alive"
    response.call_on_close(cleanup_listener)
    return response


@app.route("/api/tickets/duplicates", methods=["GET"])
@login_required
def get_pending_duplicates():
    """List all pending duplicate tickets with their original ticket info."""
    user_id = session["user_id"]
    try:
        limit = max(int(request.args.get("limit", 0) or 0), 0)
    except (TypeError, ValueError):
        limit = 0
    try:
        offset = max(int(request.args.get("offset", 0) or 0), 0)
    except (TypeError, ValueError):
        offset = 0

    cached_payload, cache_key = _dashboard_cache_get("duplicates", user_id, limit=limit, offset=offset)
    if cached_payload is not None:
        return _jsonify_dashboard_cache_payload(cached_payload, "HIT", "tickets-duplicates")

    query = Ticket.query.filter_by(
        duplicate_status="pending",
        **get_org_scope()
    ).order_by(Ticket.created_at.desc())

    total_count = query.count()
    pending_query = query.offset(offset)
    if limit:
        pending_query = pending_query.limit(limit)
    pending = pending_query.all()

    # One query for every original, and only the fields the list shows.
    original_ids = {t.duplicate_of_id for t in pending if t.duplicate_of_id}
    originals = {
        t.id: t for t in Ticket.query.filter(
            Ticket.id.in_(original_ids),
            Ticket.organization_id == session.get("organization_id"),
        ).all()
    } if original_ids else {}

    result = []
    for dup_ticket in pending:
        dup_data = {
            "id": dup_ticket.id,
            "pnr": dup_ticket.pnr,
            "created_at": dup_ticket.created_at.isoformat(),
            "grand_total": dup_ticket.grand_total,
            "currency": dup_ticket.currency,
            "duplicate_status": dup_ticket.duplicate_status,
            "duplicate_of_id": dup_ticket.duplicate_of_id,
            "segments": _json_list(dup_ticket.segments_data),
            "passengers": _json_list(dup_ticket.passengers_data),
        }

        # Include info about the original ticket
        original_summary = None
        orig_segments = []
        if dup_ticket.duplicate_of_id:
            original = originals.get(dup_ticket.duplicate_of_id)
            if original:
                orig_passengers = _json_list(original.passengers_data)
                orig_segments = _json_list(original.segments_data)
                route_parts = []
                for seg in orig_segments:
                    dep = (seg.get("departure") or {}).get("airport", "")
                    arr = (seg.get("arrival") or {}).get("airport", "")
                    if dep and not route_parts:
                        route_parts.append(dep)
                    if arr:
                        route_parts.append(arr)
                original_summary = {
                    "id": original.id,
                    "pnr": original.pnr,
                    "passenger_names": [p.get("name", "") for p in orig_passengers],
                    "route": " \u2192 ".join(route_parts),
                    "created_at": original.created_at.isoformat(),
                    "grand_total": original.grand_total,
                    "ticket_status": original.ticket_status or "live",
                }

        dup_data["original_ticket"] = original_summary

        # Add route info for the duplicate
        segments = dup_data["segments"]
        route_parts = []
        for seg in segments:
            dep = (seg.get("departure") or {}).get("airport", "")
            arr = (seg.get("arrival") or {}).get("airport", "")
            if dep and not route_parts:
                route_parts.append(dep)
            if arr:
                route_parts.append(arr)
        dup_data["route"] = " \u2192 ".join(route_parts)
        dup_data["passenger_names"] = [p.get("name", "") for p in dup_data["passengers"]]
        dup_data["differences"] = flight_differences(segments, orig_segments)
        del dup_data["segments"], dup_data["passengers"]

        result.append(dup_data)

    returned_count = len(result)
    payload = {
        "duplicates": result,
        "total_count": total_count,
        "offset": offset,
        "returned_count": returned_count,
        "has_more": (offset + returned_count) < total_count,
    }
    _dashboard_cache_set(cache_key, payload, _TICKETS_DUPLICATES_CACHE_TTL_SECONDS)
    return _jsonify_dashboard_cache_payload(payload, "MISS", "tickets-duplicates")


@app.route("/api/tickets/duplicates/bulk", methods=["POST"])
@login_required
def bulk_review_duplicates():
    data = request.get_json() or {}
    status = {"approve": "approved", "reject": "rejected"}.get(data.get("action"))
    ticket_ids = [i for i in (data.get("ticket_ids") or []) if i]
    if not status or not ticket_ids:
        return jsonify({"error": "Choose tickets and an action."}), 400
    tickets = Ticket.query.filter(
        Ticket.id.in_(ticket_ids),
        Ticket.organization_id == session.get("organization_id"),
        Ticket.duplicate_status == "pending",
    ).all()
    for ticket in tickets:
        ticket.duplicate_status = status
    db.session.commit()
    _publish_ticket_dashboard_event(session["user_id"], event_type=f"duplicate_{status}")
    return jsonify({"count": len(tickets), "ticket_ids": [t.id for t in tickets]})


@app.route("/api/tickets/<ticket_id>/approve-duplicate", methods=["POST"])
@login_required
def approve_duplicate(ticket_id):
    """Approve a pending duplicate - it will appear on the main dashboard."""
    ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    if ticket.duplicate_status != "pending":
        return jsonify({"error": "Ticket is not a pending duplicate"}), 400

    ticket.duplicate_status = "approved"
    db.session.commit()
    _publish_ticket_dashboard_event(
        session["user_id"],
        event_type="duplicate_approved",
        ticket_id=ticket.id,
    )
    return jsonify({"message": "Duplicate approved. Ticket is now on the dashboard.", "ticket_id": ticket.id})


@app.route("/api/tickets/<ticket_id>/reject-duplicate", methods=["POST"])
@login_required
def reject_duplicate(ticket_id):
    """Reject a pending duplicate - it will be hidden permanently."""
    ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    if ticket.duplicate_status != "pending":
        return jsonify({"error": "Ticket is not a pending duplicate"}), 400

    ticket.duplicate_status = "rejected"
    db.session.commit()
    _publish_ticket_dashboard_event(
        session["user_id"],
        event_type="duplicate_rejected",
        ticket_id=ticket.id,
    )
    return jsonify({"message": "Duplicate rejected and hidden.", "ticket_id": ticket.id})


@app.route("/api/tickets/merged-history", methods=["GET"])
@login_required
def get_merged_history():
    """Return completed booking groups (merged tickets history)."""
    user_id = session["user_id"]
    cached_payload, cache_key = _dashboard_cache_get("merged-history", user_id)
    if cached_payload is not None:
        return _jsonify_dashboard_cache_payload(cached_payload, "HIT", "tickets-merged-history")

    groups = BookingGroup.query.filter_by(status="merged", **get_org_scope()).order_by(BookingGroup.updated_at.desc()).all()

    result = []
    for bg in groups:
        sorted_tickets = _booking_group_sorted_tickets(bg)
        if not sorted_tickets:
            continue
        lead = sorted_tickets[0]
        merged = _merged_ticket_dict(bg, lead)
        result.append({
            "group_id": bg.id,
            "pnr": bg.pnr,
            "merged_at": bg.updated_at.isoformat() if bg.updated_at else bg.created_at.isoformat(),
            "ticket_count": len(sorted_tickets),
            "passenger_names": merged.get("passenger_names", []),
            "route": merged.get("route", ""),
            "grand_total": merged.get("grand_total", 0),
            "lead_ticket_id": lead.id,
        })

    payload = {"merged_groups": result}
    _dashboard_cache_set(cache_key, payload, _TICKETS_MERGED_HISTORY_CACHE_TTL_SECONDS)
    return _jsonify_dashboard_cache_payload(payload, "MISS", "tickets-merged-history")


# ==================== TICKET CRUD ROUTES ====================

def _ticket_signature(ticket):
    passengers = _json_list(ticket.passengers_data)
    segments = _json_list(ticket.segments_data)
    journey = _json_dict(ticket.journey_data)
    legs = _build_legs_from_data(segments, journey)

    route_parts = []
    for leg in legs:
        if not leg:
            continue
        first_seg = segments[leg[0]]
        last_seg = segments[leg[-1]]
        dep_code = (first_seg.get("departure") or {}).get("airport", "")
        arr_code = (last_seg.get("arrival") or {}).get("airport", "")
        if dep_code:
            route_parts.append(dep_code)
        if arr_code:
            route_parts.append(arr_code)

    first_segment = segments[0] if segments else {}
    last_segment = segments[-1] if segments else {}
    signature = {
        "ticket_id": ticket.id,
        "booking_group_id": ticket.booking_group_id,
        "passenger_names": [p.get("name", "") for p in passengers],
        "normalized_passenger_names": [_normalize_passenger_name(p.get("name", "")) for p in passengers],
        "system_ticket_numbers": [p.get("system_ticket_number", "") for p in passengers],
        "airline": " | ".join((seg.get("airline") or "").strip() for seg in segments),
        "route": " -> ".join(route_parts),
        "flight_numbers": " | ".join((seg.get("flight_number") or "").strip() for seg in segments),
        "departure_airport": (first_segment.get("departure") or {}).get("airport", ""),
        "arrival_airport": (last_segment.get("arrival") or {}).get("airport", ""),
        "departure_datetime": f"{(first_segment.get('departure') or {}).get('date', '')} {(first_segment.get('departure') or {}).get('time', '')}".strip(),
        "arrival_datetime": f"{(last_segment.get('arrival') or {}).get('date', '')} {(last_segment.get('arrival') or {}).get('time', '')}".strip(),
        "segments": segments,
        "pnr": ticket.pnr or "",
        "trip_type": ticket.trip_type,
    }
    return signature


def _build_pnr_merge_groups(user_id):
    from sqlalchemy import or_
    from sqlalchemy.orm import defer
    tickets = Ticket.query.filter(
        Ticket.organization_id == session.get('organization_id'),
        Ticket.pnr.isnot(None),
        Ticket.pnr != "",
        Ticket.booking_group_id.is_(None),
        or_(Ticket.duplicate_status.is_(None), Ticket.duplicate_status == "approved"),
    ).options(defer(Ticket.raw_data)).order_by(Ticket.created_at.desc()).all()

    dismissed = {
        row.id.split(":", 1)[1]: set((row.ticket_ids or "").split(","))
        for row in PnrMergeDismissal.query.filter_by(organization_id=session.get('organization_id')).all()
    }

    groups = {}
    for ticket in tickets:
        pnr = (ticket.pnr or "").strip().upper()
        if not pnr:
            continue
        groups.setdefault(pnr, []).append(ticket)

    result = []
    compare_fields = [
        "airline", "route", "flight_numbers", "departure_airport",
        "arrival_airport", "departure_datetime", "arrival_datetime"
    ]

    for pnr, pnr_tickets in groups.items():
        if len(pnr_tickets) < 2:
            continue
        if {t.id for t in pnr_tickets} <= dismissed.get(pnr, set()):
            continue
        merged_ticket_count = 0
        signatures = [_ticket_signature(ticket) for ticket in pnr_tickets]
        latest_activity_dt = max(
            ((ticket.updated_at or ticket.created_at) for ticket in pnr_tickets),
            default=None,
        )
        unique_passengers = sorted({
            passenger_name
            for sig in signatures
            for passenger_name in sig.get("normalized_passenger_names", [])
            if passenger_name
        })
        has_different_passengers = len(unique_passengers) > 1
        duplicate_passenger_names = _find_duplicate_normalized_passenger_names(signatures)
        field_values = {}
        discrepancies = {}
        for field in compare_fields:
            values = sorted({
                _normalize_compare_string(sig.get(field) or "")
                for sig in signatures
            })
            field_values[field] = values
            if len([value for value in values if value]) > 1:
                discrepancies[field] = values
        if duplicate_passenger_names:
            discrepancies["passenger_names"] = duplicate_passenger_names

        result.append({
            "pnr": pnr,
            "ticket_count": len(pnr_tickets),
            "merged_ticket_count": merged_ticket_count,
            "can_auto_merge": has_different_passengers and not discrepancies,
            "has_different_passengers": has_different_passengers,
            "passenger_conflict": (not has_different_passengers) or bool(duplicate_passenger_names),
            "normalized_passengers": unique_passengers,
            "discrepancies": discrepancies,
            "tickets": signatures,
            "latest_activity_at": latest_activity_dt.isoformat() if latest_activity_dt else None,
            "latest_activity_ts": latest_activity_dt.timestamp() if latest_activity_dt else 0,
        })

    return sorted(
        result,
        key=lambda item: (
            -(item.get("latest_activity_ts") or 0),
            item["pnr"],
        ),
    )


@app.route("/api/tickets/pnr-groups", methods=["GET"])
@login_required
def get_pnr_groups():
    return jsonify({"groups": _build_pnr_merge_groups(session["user_id"])})


@app.route("/api/tickets/pnr-groups/<pnr>/merge", methods=["POST"])
@login_required
def merge_pnr_group(pnr):
    data = request.get_json() or {}
    force_merge = bool(data.get("force_merge"))
    requested_ticket_ids = set(data.get("ticket_ids") or [])
    normalized_pnr = (pnr or "").strip().upper()
    groups = _build_pnr_merge_groups(session["user_id"])
    group = next((item for item in groups if item["pnr"] == normalized_pnr), None)
    if not group:
        return jsonify({"error": "PNR group not found"}), 404
    if not group.get("has_different_passengers"):
        return jsonify({"error": "Merge is allowed only when the PNR group contains different passengers."}), 400
    if group["discrepancies"] and not force_merge:
        return jsonify({"error": "Discrepancies detected. Use force merge to continue.", "discrepancies": group["discrepancies"]}), 400

    selected_tickets = Ticket.query.filter_by(pnr=normalized_pnr, **get_org_scope()).all()
    if requested_ticket_ids:
        selected_tickets = [ticket for ticket in selected_tickets if ticket.id in requested_ticket_ids]
    if len(selected_tickets) < 2:
        return jsonify({"error": "At least two tickets are required to merge a booking."}), 400

    lead_ticket = selected_tickets[0]
    existing_group = None
    for ticket in selected_tickets:
        if ticket.booking_group_id:
            existing_group = BookingGroup.query.filter_by(id=ticket.booking_group_id, **get_org_scope()).first()
            if existing_group:
                break

    booking_group = existing_group or BookingGroup(
        user_id=session["user_id"],
        pnr=normalized_pnr,
        status="merged",
    )
    booking_group.itinerary_data = json.dumps(_ticket_signature(lead_ticket))
    booking_group.discrepancy_data = json.dumps(group["discrepancies"])
    db.session.add(booking_group)
    db.session.flush()

    for ticket in selected_tickets:
        ticket.booking_group_id = booking_group.id

    db.session.commit()
    _publish_ticket_dashboard_event(
        session["user_id"],
        event_type="booking_group_merged",
        pnr=normalized_pnr,
        booking_group_id=booking_group.id,
    )
    return jsonify({
        "message": f"Merged {len(selected_tickets)} tickets under PNR {normalized_pnr}.",
        "booking_group_id": booking_group.id,
    })


@app.route("/api/tickets/pnr-groups/<pnr>/dismiss", methods=["POST"])
@login_required
def dismiss_pnr_group(pnr):
    ticket_ids = [i for i in ((request.get_json() or {}).get("ticket_ids") or []) if i]
    if not ticket_ids:
        return jsonify({"error": "Nothing to dismiss."}), 400
    org_id = session.get("organization_id")
    normalized_pnr = (pnr or "").strip().upper()
    db.session.merge(PnrMergeDismissal(
        id=f"{org_id}:{normalized_pnr}", organization_id=org_id, ticket_ids=",".join(sorted(ticket_ids))))
    db.session.commit()
    _publish_ticket_dashboard_event(session["user_id"], event_type="booking_group_dismissed", pnr=normalized_pnr)
    return jsonify({"message": f"Dismissed PNR {normalized_pnr}."})


@app.route("/api/tickets/pnr-groups/dismiss", methods=["POST"])
@login_required
def dismiss_pnr_groups():
    """Dismiss many merge requests with one commit and one dashboard event."""
    org_id = session.get("organization_id")
    count = 0
    for group in (request.get_json() or {}).get("groups") or []:
        pnr = str(group.get("pnr") or "").strip().upper()
        ticket_ids = [i for i in (group.get("ticket_ids") or []) if i]
        if not pnr or not ticket_ids:
            continue
        db.session.merge(PnrMergeDismissal(
            id=f"{org_id}:{pnr}", organization_id=org_id, ticket_ids=",".join(sorted(ticket_ids))))
        count += 1
    if not count:
        return jsonify({"error": "Nothing to dismiss."}), 400
    db.session.commit()
    _publish_ticket_dashboard_event(session["user_id"], event_type="booking_group_dismissed")
    return jsonify({"count": count})


@app.route("/api/tickets/pnr-groups/<pnr>/delete", methods=["POST"])
@login_required
def delete_pnr_group_tickets(pnr):
    data = request.get_json() or {}
    requested_ticket_ids = set(data.get("ticket_ids") or [])
    normalized_pnr = (pnr or "").strip().upper()
    selected_tickets = Ticket.query.filter_by(pnr=normalized_pnr, **get_org_scope()).all()
    if requested_ticket_ids:
        selected_tickets = [ticket for ticket in selected_tickets if ticket.id in requested_ticket_ids]
    if not selected_tickets:
        return jsonify({"error": "No tickets selected for deletion."}), 400

    try:
        agg_ids = set()
        deleted_count = 0
        processed_groups = set()
        for ticket in selected_tickets:
            if ticket.booking_group_id and ticket.booking_group_id not in processed_groups:
                processed_groups.add(ticket.booking_group_id)
                group_ids = requested_ticket_ids or {t.id for t in selected_tickets if t.booking_group_id == ticket.booking_group_id}
                group_agg_ids, group_deleted = _delete_booking_group_records(ticket.booking_group, session["user_id"], ticket_ids=group_ids)
                agg_ids.update(group_agg_ids)
                deleted_count += group_deleted
            elif not ticket.booking_group_id:
                agg_ids.update(_delete_ticket_record(ticket, session["user_id"]))
                deleted_count += 1

        db.session.commit()
        for agg_id in agg_ids:
            _recalc_running_balance(agg_id, session["user_id"])
        _publish_ticket_dashboard_event(
            session["user_id"],
            event_type="booking_group_deleted",
            pnr=normalized_pnr,
        )
        return jsonify({"message": f"Deleted {deleted_count} ticket{'' if deleted_count == 1 else 's'} from PNR {normalized_pnr}."})
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": f"Failed to delete selected tickets: {str(e)}"}), 500

@app.route("/api/tickets", methods=["GET"])
@app.route("/api/tickets/list", methods=["GET"])
@login_required
def get_tickets():
    """Get all tickets for the logged-in user"""
    from sqlalchemy import or_
    user_id = session['user_id']
    user = User.query.get(session['user_id'])
    last_seen_at = user.last_ticket_seen_at if user else None
    server_now = _db_now()
    try:
        limit = max(int(request.args.get("limit", 0) or 0), 0)
    except (TypeError, ValueError):
        limit = 0
    try:
        offset = max(int(request.args.get("offset", 0) or 0), 0)
    except (TypeError, ValueError):
        offset = 0

    cached_payload, cache_key = _dashboard_cache_get("tickets-list", user_id, limit=limit, offset=offset)
    if cached_payload is not None:
        return _jsonify_dashboard_cache_payload(cached_payload, "HIT", "tickets-list")

    query = Ticket.query.filter(
        or_(Ticket.duplicate_status.is_(None), Ticket.duplicate_status == 'approved'),
    )
    scope = get_org_scope()
    if scope:
        query = query.filter_by(**scope)
    query = query.options(
        load_only(
            Ticket.id,
            Ticket.created_at,
            Ticket.updated_at,
            Ticket.pnr,
            Ticket.booking_date,
            Ticket.phone,
            Ticket.currency,
            Ticket.grand_total,
            Ticket.class_of_travel,
            Ticket.trip_type,
            Ticket.passengers_data,
            Ticket.segments_data,
            Ticket.journey_data,
            Ticket.status,
            Ticket.matched_itinerary_id,
            Ticket.parser_version,
            Ticket.ticket_status,
            Ticket.ledger_hash,
            Ticket.parent_ticket_id,
            Ticket.booking_group_id,
            Ticket.duplicate_status,
            Ticket.duplicate_of_id,
            Ticket.cancellation_charge,
            Ticket.last_aggregator,
            Ticket.last_booked_by,
        ),
        defer(Ticket.raw_data),
        selectinload(Ticket.children).load_only(
            Ticket.id,
            Ticket.pnr,
            Ticket.ticket_status,
            Ticket.grand_total,
        ),
        selectinload(Ticket.booking_group).selectinload(BookingGroup.tickets).load_only(
            Ticket.id,
            Ticket.created_at,
            Ticket.pnr,
            Ticket.grand_total,
            Ticket.passengers_data,
            Ticket.journey_data,
            Ticket.ticket_status,
        ),
    ).order_by(Ticket.created_at.desc())

    fetch_limit = limit + 1 if limit else 0
    tickets_query = query.offset(offset)
    if fetch_limit:
        tickets_query = tickets_query.limit(fetch_limit)
    tickets = tickets_query.all()
    has_more = bool(limit and len(tickets) > limit)
    if has_more:
        tickets = tickets[:limit]
    
    result = []
    ticket_scope_ids = []
    seen_booking_groups = set()
    for t in tickets:
        if t.booking_group_id:
            if t.booking_group_id in seen_booking_groups:
                continue
            seen_booking_groups.add(t.booking_group_id)
            grouped_tickets = _booking_group_sorted_tickets(t.booking_group)
            lead_ticket = grouped_tickets[0] if grouped_tickets else t
            payload = _merged_ticket_summary_dict(
                t.booking_group,
                lead_ticket,
            )
            scope_tickets = grouped_tickets or [t]
        else:
            payload = _ticket_summary_dict(t, include_relationships=True)
            scope_tickets = [t]
        passengers = payload["passengers"]
        segments = payload["segments"]
        journey = payload["journey"]
        ticket_scope_ids.extend(item.id for item in scope_tickets if item and item.id)
        
        # Group segments into logical legs (handling layovers)
        legs = _build_legs_from_data(segments, journey)
        
        # Build route info from legs
        route_parts = []
        for leg_indices in legs:
            if not leg_indices:
                continue
            first_seg = segments[leg_indices[0]]
            last_seg = segments[leg_indices[-1]]
            dep_code = first_seg.get("departure", {}).get("airport", "")
            arr_code = last_seg.get("arrival", {}).get("airport", "")
            if dep_code and not route_parts:
                route_parts.append(dep_code)
            if arr_code:
                route_parts.append(arr_code)
        
        payload.update({
            "legs": legs,
            "route": " → ".join(route_parts) if route_parts else "",
            "passenger_names": [p.get("name", "") for p in passengers],
        })
        result.append(payload)

    read_ticket_ids = _ticket_read_ticket_ids(user_id, ticket_scope_ids)
    result_by_id = {item["id"]: item for item in result if item.get("id")}
    for t in tickets:
        if t.booking_group_id:
            grouped_tickets = _booking_group_sorted_tickets(t.booking_group) or [t]
            lead_ticket = grouped_tickets[0]
            payload = result_by_id.get(lead_ticket.id)
            if payload is not None:
                payload["is_unread"] = any(
                    _ticket_unread_for_state(grouped_ticket, last_seen_at, read_ticket_ids)
                    for grouped_ticket in grouped_tickets
                )
        else:
            payload = result_by_id.get(t.id)
            if payload is not None:
                payload["is_unread"] = _ticket_unread_for_state(t, last_seen_at, read_ticket_ids)

    returned_count = len(result)
    total_count = len(tickets) if not limit else (offset + returned_count + (1 if has_more else 0))
    payload = {
        "tickets": result,
        "total_count": total_count,
        "offset": offset,
        "returned_count": returned_count,
        "has_more": has_more,
        "last_seen_at": _iso_or_none(last_seen_at),
        "server_now": _iso_or_none(server_now),
    }
    _dashboard_cache_set(cache_key, payload, _TICKETS_LIST_CACHE_TTL_SECONDS)
    return _jsonify_dashboard_cache_payload(payload, "MISS", "tickets-list")





@app.route("/api/user/profile", methods=["POST"])
@login_required
def update_profile():
    """Update user profile information"""
    user = User.query.get(session['user_id'])
    data = request.get_json()
    
    if 'full_name' in data:
        user.full_name = data['full_name']
    if 'email' in data:
        user.email = data['email']
        
    db.session.commit()
    return jsonify({"message": "Profile updated successfully"})



@app.route("/api/user/password", methods=["POST"])
@login_required
def update_password():
    """Update user password"""
    user = User.query.get(session['user_id'])
    data = request.get_json()
    
    current_pass = data.get('current_password')
    new_pass = data.get('new_password')
    
    if not current_pass or not new_pass:
        return jsonify({"error": "Missing password fields"}), 400
        
    if not user.check_password(current_pass):
        return jsonify({"error": "Incorrect current password"}), 401
        
    user.set_password(new_pass)
    db.session.commit()
    return jsonify({"message": "Password updated successfully"})


@app.route("/api/user/delete", methods=["DELETE"])
@login_required
def delete_account():
    """Permanently delete user account and all data"""
    user = User.query.get(session['user_id'])
    
    # Optional: Delete associated data if cascade isn't fully covering everything
    # But User model has cascade='all, delete-orphan' for itineraries
    # Tickets and other models should also be cleaned up
    TicketRead.query.filter_by(user_id=user.id).delete()
    Ticket.query.filter_by(user_id=user.id).update({'user_id': None})
    Aggregator.query.filter_by(user_id=user.id).update({'user_id': None})
    LedgerEntry.query.filter_by(user_id=user.id).update({'user_id': None})
    
    # Cleanup RBAC and Workspace foreign keys
    import models_rbac
    models_rbac.Membership.query.filter_by(user_id=user.id).delete()
    models_rbac.Membership.query.filter_by(invited_by=user.id).update({'invited_by': None})
    models_rbac.Organization.query.filter_by(created_by=user.id).update({'created_by': None})
    models_rbac.OrgInvitation.query.filter_by(invited_by=user.id).update({'invited_by': None})
    models_rbac.OrgInvitation.query.filter_by(accepted_by=user.id).update({'accepted_by': None})
    OwnershipEmployee.query.filter_by(user_id=user.id).update({'user_id': None})
    
    db.session.delete(user)
    db.session.commit()
    session.clear()
    return jsonify({"message": "Account deleted successfully"})


@app.route("/api/tickets/<ticket_id>", methods=["GET"])
@login_required
def get_ticket(ticket_id):
    """Get a specific ticket with full data"""
    user_id = session['user_id']
    user = User.query.get(user_id)
    last_seen_at = user.last_ticket_seen_at if user else None
    ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404

    ticket_mutated_on_read = False
    passengers = _json_list(ticket.passengers_data)
    if _ensure_passenger_internal_ids(passengers):
        ticket.passengers_data = passengers
        ticket_mutated_on_read = True

    # Auto-map to ledger if PNR exists there but hash is missing
    if not ticket.ledger_hash and ticket.pnr:
        existing = LedgerEntry.query.filter_by(pnr=ticket.pnr, **get_org_scope()).first()
        if existing:
            # We use a special marker to indicate it was mapped via PNR
            ticket.ledger_hash = f"MAPPED_{existing.id}"
            ticket_mutated_on_read = True

    if ticket_mutated_on_read:
        db.session.commit()
        _invalidate_ticket_dashboard_cache(user_id)

    cached_payload, cache_key = _dashboard_cache_get("ticket-detail", user_id, ticket_id=ticket_id)
    if cached_payload is not None:
        return _jsonify_dashboard_cache_payload(cached_payload, "HIT", "ticket-detail")

    if ticket.booking_group_id and ticket.booking_group:
        grouped_tickets = _booking_group_sorted_tickets(ticket.booking_group)
        lead_ticket = grouped_tickets[0] if grouped_tickets else ticket
        payload = _merged_ticket_dict(ticket.booking_group, lead_ticket)
        read_ticket_ids = _ticket_read_ticket_ids(user_id, [grouped_ticket.id for grouped_ticket in grouped_tickets])
        payload["is_unread"] = any(
            _ticket_unread_for_state(grouped_ticket, last_seen_at, read_ticket_ids)
            for grouped_ticket in grouped_tickets
        )
        _dashboard_cache_set(cache_key, payload, _TICKET_DETAIL_CACHE_TTL_SECONDS)
        return _jsonify_dashboard_cache_payload(payload, "MISS", "ticket-detail")

    payload = _ticket_dict_with_children(ticket)
    payload["is_unread"] = _ticket_unread_for_state(
        ticket,
        last_seen_at,
        _ticket_read_ticket_ids(user_id, [ticket.id]),
    )
    _dashboard_cache_set(cache_key, payload, _TICKET_DETAIL_CACHE_TTL_SECONDS)
    return _jsonify_dashboard_cache_payload(payload, "MISS", "ticket-detail")


@app.route("/api/tickets/<ticket_id>/read", methods=["POST"])
@login_required
def mark_ticket_read(ticket_id):
    user = User.query.get(session['user_id'])
    if not user:
        return jsonify({"error": "User not found"}), 404

    scoped_tickets = _resolve_ticket_scope_from_ids(session['user_id'], [ticket_id])
    if not scoped_tickets:
        return jsonify({"error": "Ticket not found"}), 404

    scoped_ids = [ticket.id for ticket in scoped_tickets]
    existing_read_ids = _ticket_read_ticket_ids(session['user_id'], scoped_ids)
    last_seen_at = user.last_ticket_seen_at
    inserted_ids = []
    deleted_any = False
    for scoped_ticket in scoped_tickets:
        if isinstance(last_seen_at, datetime) and scoped_ticket.created_at and scoped_ticket.created_at <= last_seen_at:
            if scoped_ticket.id in existing_read_ids:
                TicketRead.query.filter_by(user_id=session['user_id'], ticket_id=scoped_ticket.id).delete(synchronize_session=False)
                deleted_any = True
            continue
        if scoped_ticket.id not in existing_read_ids:
            db.session.add(TicketRead(user_id=session['user_id'], ticket_id=scoped_ticket.id))
            inserted_ids.append(scoped_ticket.id)

    if inserted_ids or deleted_any:
        db.session.commit()
        _invalidate_ticket_dashboard_cache(session['user_id'])

    return jsonify({
        "message": "Marked as read",
        "ticket_ids": scoped_ids,
        "inserted_ticket_ids": inserted_ids,
        "last_seen_at": _iso_or_none(last_seen_at),
        "server_now": _iso_or_none(_db_now()),
    })


@app.route("/api/tickets/mark-all-seen", methods=["POST"])
@login_required
def mark_all_tickets_seen():
    user = User.query.get(session['user_id'])
    if not user:
        return jsonify({"error": "User not found"}), 404

    seen_at = _db_now()
    user.last_ticket_seen_at = seen_at
    TicketRead.query.filter_by(**get_org_scope()).delete(synchronize_session=False)
    db.session.commit()
    _invalidate_ticket_dashboard_cache(session['user_id'])

    return jsonify({
        "message": "All tickets marked seen",
        "last_seen_at": _iso_or_none(seen_at),
        "server_now": _iso_or_none(seen_at),
    })


@app.route("/api/tickets/mark-unread", methods=["POST"])
@login_required
def mark_selected_tickets_unread():
    user = User.query.get(session['user_id'])
    if not user:
        return jsonify({"error": "User not found"}), 404

    data = request.get_json() or {}
    scoped_tickets = _resolve_ticket_scope_from_ids(session['user_id'], data.get("ticket_ids") or [])
    if not scoped_tickets:
        return jsonify({"error": "No tickets selected"}), 400

    scoped_ids = [ticket.id for ticket in scoped_tickets]
    existing_last_seen_at = user.last_ticket_seen_at
    earliest_created_at = min(
        (ticket.created_at for ticket in scoped_tickets if isinstance(ticket.created_at, datetime)),
        default=None,
    )

    if isinstance(existing_last_seen_at, datetime) and isinstance(earliest_created_at, datetime):
        target_last_seen_at = earliest_created_at - timedelta(microseconds=1)
        if target_last_seen_at < existing_last_seen_at:
            preserved_rows = Ticket.query.filter(
                Ticket.organization_id == session.get("organization_id"),
                Ticket.created_at > target_last_seen_at,
                Ticket.created_at <= existing_last_seen_at,
                ~Ticket.id.in_(scoped_ids),
            ).all()
            preserved_ids = [ticket.id for ticket in preserved_rows if ticket.id]
            _upsert_ticket_reads(session['user_id'], preserved_ids)
            user.last_ticket_seen_at = target_last_seen_at

    TicketRead.query.filter(
        TicketRead.user_id == session['user_id'],
        TicketRead.ticket_id.in_(scoped_ids),
    ).delete(synchronize_session=False)
    db.session.commit()
    _invalidate_ticket_dashboard_cache(session['user_id'])

    return jsonify({
        "message": f"Marked {len(scoped_ids)} ticket{'' if len(scoped_ids) == 1 else 's'} as unread",
        "ticket_ids": scoped_ids,
        "last_seen_at": _iso_or_none(user.last_ticket_seen_at),
        "server_now": _iso_or_none(_db_now()),
    })


@app.route("/api/tickets/bulk-delete", methods=["POST"])
@login_required
def bulk_delete_tickets():
    data = request.get_json() or {}
    scoped_tickets = _resolve_ticket_scope_from_ids(session['user_id'], data.get("ticket_ids") or [])
    if not scoped_tickets:
        return jsonify({"error": "No tickets selected"}), 400

    try:
        agg_ids = set()
        deleted_count = 0
        processed_group_ids = set()
        processed_ticket_ids = set()
        for ticket in scoped_tickets:
            if ticket.id in processed_ticket_ids:
                continue
            if ticket.booking_group_id and ticket.booking_group_id not in processed_group_ids:
                processed_group_ids.add(ticket.booking_group_id)
                grouped_tickets = _booking_group_sorted_tickets(ticket.booking_group)
                processed_ticket_ids.update(grouped_ticket.id for grouped_ticket in grouped_tickets)
                group_agg_ids, group_deleted = _delete_booking_group_records(ticket.booking_group, session['user_id'])
                agg_ids.update(group_agg_ids)
                deleted_count += group_deleted
            elif not ticket.booking_group_id:
                processed_ticket_ids.add(ticket.id)
                agg_ids.update(_delete_ticket_record(ticket, session['user_id']))
                deleted_count += 1

        db.session.commit()
        for agg_id in agg_ids:
            _recalc_running_balance(agg_id, session['user_id'])
        _publish_ticket_dashboard_event(
            session["user_id"],
            event_type="ticket_deleted",
        )
        return jsonify({
            "message": f"Deleted {deleted_count} ticket{'' if deleted_count == 1 else 's'}",
            "deleted_count": deleted_count,
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": f"Failed to delete selected tickets: {str(e)}"}), 500


@app.route("/api/tickets/<ticket_id>", methods=["PUT"])
@login_required
def update_ticket(ticket_id):
    """Update a ticket (edit passengers, segments, fares, etc.)"""
    try:
        ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
        if not ticket:
            return jsonify({"error": "Ticket not found"}), 404
        
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "Invalid ticket update payload"}), 400
        base_snapshot = data.get("_edit_base_snapshot") or {}
        if isinstance(base_snapshot.get("segments"), list):
            base_snapshot["segments"] = _sanitize_segments_for_storage(base_snapshot.get("segments"))
        if data.get("is_merged_view") and ticket.booking_group_id and ticket.booking_group:
            grouped_tickets = _booking_group_sorted_tickets(ticket.booking_group)
            passengers_by_ticket = {}
            if 'passengers' in data:
                for passenger in data.get('passengers') or []:
                    source_ticket_id = passenger.get("source_ticket_id") or ticket.id
                    passenger_copy = _clone_json(passenger)
                    passenger_copy.pop("source_ticket_id", None)
                    passengers_by_ticket.setdefault(source_ticket_id, []).append(passenger_copy)

            for grouped_ticket in grouped_tickets:
                if 'pnr' in data:
                    grouped_ticket.pnr = data['pnr']
                if 'booking_date' in data:
                    grouped_ticket.booking_date = data['booking_date']
                if 'phone' in data:
                    grouped_ticket.phone = data['phone']
                if 'currency' in data:
                    grouped_ticket.currency = data['currency']
                if 'class_of_travel' in data:
                    grouped_ticket.class_of_travel = data['class_of_travel']
                if 'trip_type' in data:
                    grouped_ticket.trip_type = data['trip_type']
                if 'segments' in data:
                    grouped_ticket.segments_data = _sanitize_segments_for_storage(data['segments'])
                if 'raw_data' in data:
                    grouped_ticket.raw_data = _clone_json(data['raw_data'] or {})
                if 'status' in data:
                    grouped_ticket.status = data['status']

                grouped_passengers = passengers_by_ticket.get(grouped_ticket.id)
                if grouped_passengers is not None:
                    _ensure_passenger_internal_ids(grouped_passengers)
                    grouped_ticket.passengers_data = grouped_passengers
                else:
                    grouped_passengers = _json_list(grouped_ticket.passengers_data)
                    _ensure_passenger_internal_ids(grouped_passengers)
                    grouped_ticket.passengers_data = grouped_passengers

                if 'journey' in data:
                    grouped_journey = _clone_json(data['journey'] or {})
                    base_total = 0.0
                    k3_total = 0.0
                    other_total = 0.0
                    for passenger in grouped_passengers:
                        fare = passenger.get("fare") or {}
                        base_total += parseFloat(fare.get("base_fare", 0))
                        k3_total += parseFloat(fare.get("k3_gst", 0))
                        other_total += parseFloat(fare.get("other_taxes", 0))
                    grouped_journey["consolidated_fare"] = {
                        "base_fare": _round_money(base_total),
                        "k3_gst": _round_money(k3_total),
                        "other_taxes": _round_money(other_total),
                    }
                    grouped_ticket.journey_data = grouped_journey
                else:
                    grouped_journey = _json_dict(grouped_ticket.journey_data)

                grouped_ticket.grand_total = _ticket_financials(grouped_passengers, grouped_journey)["total"]
                grouped_ticket.updated_at = datetime.utcnow()

            db.session.commit()
            _publish_ticket_dashboard_event(
                session["user_id"],
                event_type="ticket_updated",
                ticket_id=ticket.id,
                booking_group_id=ticket.booking_group_id,
                cache_kinds=["tickets-list", "ticket-detail"],
            )
            return jsonify({"message": "Merged booking updated successfully"})

        changed_fields = _ticket_changed_field_set(ticket, data, base_snapshot)
        if changed_fields and changed_fields.issubset(_TICKET_SCALAR_EDIT_FIELDS):
            for field in _TICKET_SCALAR_EDIT_FIELDS:
                if field in data:
                    setattr(
                        ticket,
                        field,
                        _merge_concurrent_value(
                            getattr(ticket, field, None),
                            base_snapshot.get(field, _MISSING),
                            data[field],
                        ),
                    )
            ticket.updated_at = datetime.utcnow()
            response_payload = {
                "message": "Ticket updated successfully",
                "ok": True,
                "ticket_id": ticket.id,
                "updated_fields": sorted(changed_fields),
                "ticket_summary": {
                    "id": ticket.id,
                    "pnr": ticket.pnr,
                    "booking_date": ticket.booking_date,
                    "phone": ticket.phone,
                    "currency": ticket.currency,
                    "grand_total": ticket.grand_total,
                    "class_of_travel": ticket.class_of_travel,
                    "trip_type": ticket.trip_type,
                    "status": ticket.status,
                    "updated_at": ticket.updated_at.isoformat(),
                },
            }
            db.session.commit()
            _publish_ticket_dashboard_event(
                session["user_id"],
                event_type="ticket_updated",
                ticket_id=ticket.id,
                cache_kinds=["tickets-list", "ticket-detail"],
            )
            return jsonify(response_payload)

        current_snapshot = _ticket_detail_dict(ticket)
        current_snapshot["segments"] = _sanitize_segments_for_storage(current_snapshot.get("segments", []))

        if 'pnr' in data:
            ticket.pnr = _merge_concurrent_value(current_snapshot.get('pnr'), base_snapshot.get('pnr', _MISSING), data['pnr'])
        if 'booking_date' in data:
            ticket.booking_date = _merge_concurrent_value(current_snapshot.get('booking_date'), base_snapshot.get('booking_date', _MISSING), data['booking_date'])
        if 'phone' in data:
            ticket.phone = _merge_concurrent_value(current_snapshot.get('phone'), base_snapshot.get('phone', _MISSING), data['phone'])
        if 'currency' in data:
            ticket.currency = _merge_concurrent_value(current_snapshot.get('currency'), base_snapshot.get('currency', _MISSING), data['currency'])
        if 'grand_total' in data:
            ticket.grand_total = _merge_concurrent_value(current_snapshot.get('grand_total'), base_snapshot.get('grand_total', _MISSING), data['grand_total'])
        if 'class_of_travel' in data:
            ticket.class_of_travel = _merge_concurrent_value(current_snapshot.get('class_of_travel'), base_snapshot.get('class_of_travel', _MISSING), data['class_of_travel'])
        if 'trip_type' in data:
            ticket.trip_type = _merge_concurrent_value(current_snapshot.get('trip_type'), base_snapshot.get('trip_type', _MISSING), data['trip_type'])
        if 'passengers' in data:
            passengers = _merge_concurrent_value(current_snapshot.get('passengers', []), base_snapshot.get('passengers', _MISSING), data['passengers'])
            _ensure_passenger_internal_ids(passengers)
            ticket.passengers_data = passengers
        if 'segments' in data:
            # Segment edits come from a full in-place editor payload, so store the
            # submitted segment list exactly instead of recursively merging stale keys.
            ticket.segments_data = _sanitize_segments_for_storage(data['segments'])
        if 'journey' in data:
            # Journey totals/legs are recalculated client-side from the edited segments
            # and should stay aligned with the submitted segment payload.
            ticket.journey_data = _clone_json(data['journey'] or {})
        if 'raw_data' in data:
            raw_data = _merge_concurrent_value(current_snapshot.get('raw_data', {}), base_snapshot.get('raw_data', _MISSING), data['raw_data'])
            ticket.raw_data = raw_data
        if 'status' in data:
            ticket.status = _merge_concurrent_value(current_snapshot.get('status'), base_snapshot.get('status', _MISSING), data['status'])
        
        ticket.updated_at = datetime.utcnow()
        db.session.commit()
        _publish_ticket_dashboard_event(
            session["user_id"],
            event_type="ticket_updated",
            ticket_id=ticket.id,
            cache_kinds=["tickets-list", "ticket-detail"],
        )
        
        return jsonify({
            "message": "Ticket updated successfully",
            "ticket_summary": _ticket_summary_dict(ticket, include_relationships=False),
        })
    
    except Exception as e:
        db.session.rollback()
        print(f"Ticket update error: {str(e)}")
        return jsonify({"error": f"Failed to update ticket: {str(e)}"}), 500


@app.route("/api/tickets/<ticket_id>", methods=["DELETE"])
@login_required
def delete_ticket(ticket_id):
    """Delete a ticket"""
    try:
        ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
        if not ticket:
            return jsonify({"error": "Ticket not found"}), 404

        if ticket.booking_group_id and ticket.booking_group:
            agg_ids, deleted_count = _delete_booking_group_records(ticket.booking_group, session['user_id'])
            message = f"Merged booking deleted successfully ({deleted_count} tickets removed)"
        else:
            agg_ids = _delete_ticket_record(ticket, session['user_id'])
            message = "Ticket deleted successfully"
        db.session.commit()
        for agg_id in agg_ids:
            _recalc_running_balance(agg_id, session['user_id'])
        _publish_ticket_dashboard_event(
            session["user_id"],
            event_type="ticket_deleted",
            ticket_id=ticket_id,
        )
        return jsonify({"message": message})
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": f"Failed to delete ticket: {str(e)}"}), 500


@app.route("/api/tickets/<ticket_id>/pdf", methods=["GET", "POST"])
@login_required
def generate_ticket_pdf(ticket_id):
    """Generate PDF for a ticket (with or without fare)"""
    ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    
    snapshot = _ticket_pdf_snapshot_from_request(ticket)
    include_fare = (
        str(snapshot["include_fare"]).lower() == "true"
        if snapshot["include_fare"] is not None
        else request.args.get('include_fare', 'true').lower() == 'true'
    )
    passenger_sort = snapshot["passenger_sort"] or request.args.get('passenger_sort', '')

    passengers = snapshot["passengers"] if snapshot["passengers"] is not None else _json_list(ticket.passengers_data)
    segments = snapshot["segments"] if snapshot["segments"] is not None else _json_list(ticket.segments_data)
    journey = snapshot["journey"] if snapshot["journey"] is not None else _json_dict(ticket.journey_data)
    raw = snapshot["raw_data"] if snapshot["raw_data"] is not None else _json_dict(ticket.raw_data)
    grand_total = snapshot["grand_total"]

    # If this is a merged booking and no editor snapshot was posted, combine passengers from all tickets in the group
    if ticket.booking_group_id and ticket.booking_group and snapshot["passengers"] is None:
        merged_passengers = []
        merged_total = 0.0
        for grouped_ticket in _booking_group_sorted_tickets(ticket.booking_group):
            merged_total += parseFloat(grouped_ticket.grand_total or 0)
            ticket_passengers = _json_list(grouped_ticket.passengers_data)
            _ensure_passenger_internal_ids(ticket_passengers)
            for p in ticket_passengers:
                p_copy = _clone_json(p)
                p_copy["source_ticket_id"] = grouped_ticket.id
                merged_passengers.append(p_copy)
        passengers = merged_passengers
        grand_total = _round_money(merged_total)

    segments, journey = _prepare_pdf_schedule_snapshot(segments, journey)
    segments = _segments_with_barcodes(ticket, passengers, segments, raw)
    gst_details = raw.get("gst_details") or {}
    passengers = _sort_passengers_for_pdf(passengers, passenger_sort)

    # Build data dict for PDF generator
    pdf_data = {
        "booking_date": snapshot["booking_date"],
        "phone": snapshot["phone"],
        "pnr": snapshot["pnr"],
        "currency": snapshot["currency"],
        "grand_total": grand_total,
        "class_of_travel": snapshot["class_of_travel"],
        "passengers": passengers,
        "segments": segments,
        "journey": journey,
        "reference_number": raw.get("booking", {}).get("reference_number"),
        "gst_company_name": gst_details.get("company_name"),
        "gst_number": gst_details.get("gst_number"),
        "trip_type": snapshot["trip_type"],
    }
    
    import io
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.lib.pagesizes import A4
    from ticket_pdf import draw_ticket
    
    buffer = io.BytesIO()
    c = pdf_canvas.Canvas(buffer, pagesize=A4)
    draw_ticket(c, pdf_data, include_fare=include_fare)
    c.save()
    buffer.seek(0)
    
    # ── GENERATE DOWNLOAD FILENAME ──
    pax_name = ""
    if passengers and len(passengers) > 0:
        pax_name = passengers[0].get("name", "").strip()
        if len(passengers) > 1:
            pax_name += f" x{len(passengers)}"
    if not pax_name:
        pax_name = "Passenger"
        
    date_str = ""
    if segments and len(segments) > 0:
        dep = segments[0].get("departure", {})
        o_date = dep.get("date", "")
        try:
            import dateutil.parser
            d_obj = dateutil.parser.parse(o_date)
            d_short = d_obj.strftime("%d %b %y")
            if d_short.startswith("0"): 
                d_short = d_short[1:]
            date_str = d_short
        except Exception:
            date_str = o_date.replace("/", "-").replace("\\", "-")
        
    route_str = ""
    trip = (ticket.trip_type or "one_way").lower()
    trip_txt = "ONE WAY"
    if trip == "round_trip": trip_txt = "ROUND TRIP"
    elif trip == "multi_city": trip_txt = "MULTI CITY"
    
    if segments and len(segments) > 0:
        if trip == "one_way":
            dap = segments[0].get("departure", {}).get("airport", "DEP")
            aap = segments[-1].get("arrival", {}).get("airport", "ARR")
            route_str = f"{dap} → {aap}"
        elif trip == "round_trip":
            # For round trip, take the departure and the midpoint destination 
            dap = segments[0].get("departure", {}).get("airport", "DEP")
            mid_idx = max(0, len(segments) // 2 - 1) if len(segments) % 2 == 0 else len(segments) // 2
            aap = segments[mid_idx].get("arrival", {}).get("airport", "ARR")
            route_str = f"{dap} ↔ {aap}"
        else:
            # Multi city
            dests = [segments[0].get("departure", {}).get("airport", "DEP")]
            for seg in segments:
                arr = seg.get("arrival", {}).get("airport", "ARR")
                if arr and arr != dests[-1]:
                    dests.append(arr)
            route_str = " → ".join(dests)
            
    import re
    # Combine filename
    if trip == "one_way":
        raw_fname = f"{pax_name} {route_str} {date_str}.pdf"
    else:
        raw_fname = f"{pax_name} {route_str} ({trip_txt}) {date_str}.pdf"
        
    # Remove windows invalid path chars, though arrows → ↔ are valid unicode
    filename = re.sub(r'[\\/*?:"<>|]', "", raw_fname).strip()
    filename = re.sub(r'\s+', " ", filename)  # remove double spaces just in case
    if not filename.endswith(".pdf"): 
        filename += ".pdf"
    
    return send_file(
        buffer,
        mimetype='application/pdf',
        as_attachment=True,
        download_name=filename
    )



@app.route("/api/tickets/<ticket_id>/pdf/selected", methods=["GET", "POST"])
@login_required
def generate_selected_passenger_pdf(ticket_id):
    """Generate PDF for selected passengers - individual or combined."""
    ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404

    snapshot = _ticket_pdf_snapshot_from_request(ticket)
    include_fare = (
        str(snapshot["include_fare"]).lower() == "true"
        if snapshot["include_fare"] is not None
        else request.args.get('include_fare', 'true').lower() == 'true'
    )
    mode = snapshot["mode"] or request.args.get('mode', 'together')  # 'individual' or 'together'
    passenger_sort = snapshot["passenger_sort"] or request.args.get('passenger_sort', '')
    if isinstance(snapshot["passenger_indices"], list):
        pax_indices = [int(i) for i in snapshot["passenger_indices"] if str(i).lstrip('-').isdigit()]
    else:
        pax_indices = request.args.getlist('passenger_indices', type=int)

    if not pax_indices:
        return jsonify({"error": "No passenger indices provided"}), 400

    passengers = snapshot["passengers"] if snapshot["passengers"] is not None else _json_list(ticket.passengers_data)
    segments = snapshot["segments"] if snapshot["segments"] is not None else _json_list(ticket.segments_data)
    journey = snapshot["journey"] if snapshot["journey"] is not None else _json_dict(ticket.journey_data)
    raw = snapshot["raw_data"] if snapshot["raw_data"] is not None else _json_dict(ticket.raw_data)

    # If this is a merged booking and no editor snapshot was posted, combine passengers from all tickets in the group
    if ticket.booking_group_id and ticket.booking_group and snapshot["passengers"] is None:
        merged_passengers = []
        for grouped_ticket in _booking_group_sorted_tickets(ticket.booking_group):
            ticket_passengers = _json_list(grouped_ticket.passengers_data)
            _ensure_passenger_internal_ids(ticket_passengers)
            for p in ticket_passengers:
                p_copy = _clone_json(p)
                p_copy["source_ticket_id"] = grouped_ticket.id
                merged_passengers.append(p_copy)
        passengers = merged_passengers

    segments, journey = _prepare_pdf_schedule_snapshot(segments, journey)
    segments = _segments_with_barcodes(ticket, passengers, segments, raw)
    gst_details = raw.get("gst_details") or {}

    # Validate indices
    valid_indices = [i for i in pax_indices if 0 <= i < len(passengers)]
    if not valid_indices:
        return jsonify({"error": "No valid passenger indices"}), 400

    selected_passengers = [passengers[i] for i in valid_indices]
    selected_passengers = _sort_passengers_for_pdf(selected_passengers, passenger_sort)

    # Recalculate fare for selected passengers if consolidated
    selected_journey = json.loads(json.dumps(journey))  # deep copy
    fare_display = selected_journey.get("fare_display")
    if not fare_display:
        fare_display = "per_passenger" if len(passengers) <= 1 else "consolidated"

    if fare_display == "consolidated" and len(valid_indices) < len(passengers):
        # Switch to per_passenger view for partial selection
        selected_journey["fare_display"] = "per_passenger"

    # Compute grand total for selected passengers
    global_markup = 0
    try:
        global_markup = float(selected_journey.get("global_markup") or 0)
    except (ValueError, TypeError):
        pass

    selected_base_total = 0.0
    selected_k3_total = 0.0
    selected_other_total = 0.0
    grand_total = 0
    for p in selected_passengers:
        f = p.get("fare") or {}
        base_value = float(f.get("base_fare") or 0)
        k3_value = float(f.get("k3_gst") or 0)
        other_value = float(f.get("other_taxes") or 0)
        selected_base_total += base_value
        selected_k3_total += k3_value
        selected_other_total += other_value
        grand_total += (base_value + k3_value + other_value + global_markup)

    selected_journey["consolidated_fare"] = {
        "base_fare": _round_money(selected_base_total),
        "k3_gst": _round_money(selected_k3_total),
        "other_taxes": _round_money(selected_other_total),
    }

    import io as _io
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.lib.pagesizes import A4
    from ticket_pdf import draw_ticket

    if mode == 'individual':
        # Generate single PDF for one passenger
        pax = selected_passengers[0]
        pdf_data = {
            "booking_date": snapshot["booking_date"],
            "phone": snapshot["phone"],
            "pnr": snapshot["pnr"],
            "currency": snapshot["currency"],
            "grand_total": grand_total,
            "class_of_travel": snapshot["class_of_travel"],
            "passengers": [pax],
            "segments": segments,
            "journey": selected_journey,
            "reference_number": raw.get("booking", {}).get("reference_number"),
            "gst_company_name": gst_details.get("company_name"),
            "gst_number": gst_details.get("gst_number"),
            "trip_type": snapshot["trip_type"],
        }

        buffer = _io.BytesIO()
        c = pdf_canvas.Canvas(buffer, pagesize=A4)
        draw_ticket(c, pdf_data, include_fare=include_fare)
        c.save()
        buffer.seek(0)

        pax_name = (pax.get("name") or "Passenger").strip()
        filename = _build_pdf_filename(pax_name, ticket, segments)

        return send_file(
            buffer,
            mimetype='application/pdf',
            as_attachment=True,
            download_name=filename
        )
    else:
        # 'together' mode – single PDF with all selected passengers
        pdf_data = {
            "booking_date": snapshot["booking_date"],
            "phone": snapshot["phone"],
            "pnr": snapshot["pnr"],
            "currency": snapshot["currency"],
            "grand_total": grand_total,
            "class_of_travel": snapshot["class_of_travel"],
            "passengers": selected_passengers,
            "segments": segments,
            "journey": selected_journey,
            "reference_number": raw.get("booking", {}).get("reference_number"),
            "gst_company_name": gst_details.get("company_name"),
            "gst_number": gst_details.get("gst_number"),
            "trip_type": snapshot["trip_type"],
        }

        buffer = _io.BytesIO()
        c = pdf_canvas.Canvas(buffer, pagesize=A4)
        draw_ticket(c, pdf_data, include_fare=include_fare)
        c.save()
        buffer.seek(0)

        if len(selected_passengers) == 1:
            pax_name = (selected_passengers[0].get("name") or "Passenger").strip()
        else:
            pax_name = (selected_passengers[0].get("name") or "Passenger").strip()
            pax_name += f" x{len(selected_passengers)}"
        filename = _build_pdf_filename(pax_name, ticket, segments)

        return send_file(
            buffer,
            mimetype='application/pdf',
            as_attachment=True,
            download_name=filename
        )


def _build_pdf_filename(pax_name, ticket, segments):
    """Build a descriptive PDF download filename."""
    import re as _re

    date_str = ""
    if segments and len(segments) > 0:
        dep = segments[0].get("departure", {})
        o_date = dep.get("date", "")
        try:
            import dateutil.parser
            d_obj = dateutil.parser.parse(o_date)
            d_short = d_obj.strftime("%d %b %y")
            if d_short.startswith("0"):
                d_short = d_short[1:]
            date_str = d_short
        except Exception:
            date_str = o_date.replace("/", "-").replace("\\", "-")

    route_str = ""
    trip = (ticket.trip_type or "one_way").lower()
    trip_txt = "ONE WAY"
    if trip == "round_trip": trip_txt = "ROUND TRIP"
    elif trip == "multi_city": trip_txt = "MULTI CITY"

    if segments and len(segments) > 0:
        if trip == "one_way":
            dap = segments[0].get("departure", {}).get("airport", "DEP")
            aap = segments[-1].get("arrival", {}).get("airport", "ARR")
            route_str = f"{dap} → {aap}"
        elif trip == "round_trip":
            dap = segments[0].get("departure", {}).get("airport", "DEP")
            mid_idx = max(0, len(segments) // 2 - 1) if len(segments) % 2 == 0 else len(segments) // 2
            aap = segments[mid_idx].get("arrival", {}).get("airport", "ARR")
            route_str = f"{dap} ↔ {aap}"
        else:
            dests = [segments[0].get("departure", {}).get("airport", "DEP")]
            for seg in segments:
                arr = seg.get("arrival", {}).get("airport", "ARR")
                if arr and arr != dests[-1]:
                    dests.append(arr)
            route_str = " → ".join(dests)

    if trip == "one_way":
        raw_fname = f"{pax_name} {route_str} {date_str}.pdf"
    else:
        raw_fname = f"{pax_name} {route_str} ({trip_txt}) {date_str}.pdf"

    filename = _re.sub(r'[\\/*?:"<>|]', "", raw_fname).strip()
    filename = _re.sub(r'\s+', " ", filename)
    if not filename.endswith(".pdf"):
        filename += ".pdf"
    return filename


def _ticket_pdf_snapshot_from_request(ticket):
    payload = request.get_json(silent=True) if request.method != "GET" else None
    if not isinstance(payload, dict):
        payload = {}
    return {
        "booking_date": payload.get("booking_date", ticket.booking_date),
        "phone": payload.get("phone", ticket.phone),
        "pnr": payload.get("pnr", ticket.pnr),
        "currency": payload.get("currency", ticket.currency),
        "grand_total": payload.get("grand_total", ticket.grand_total),
        "class_of_travel": payload.get("class_of_travel", ticket.class_of_travel),
        "trip_type": payload.get("trip_type", ticket.trip_type),
        "passengers": _clone_json(payload.get("passengers")) if isinstance(payload.get("passengers"), list) else None,
        "segments": _sanitize_segments_for_storage(payload.get("segments")) if isinstance(payload.get("segments"), list) else None,
        "journey": _clone_json(payload.get("journey")) if isinstance(payload.get("journey"), dict) else None,
        "raw_data": _clone_json(payload.get("raw_data")) if isinstance(payload.get("raw_data"), dict) else None,
        "is_merged_view": bool(payload.get("is_merged_view")),
        "mode": payload.get("mode"),
        "passenger_indices": payload.get("passenger_indices"),
        "include_fare": payload.get("include_fare"),
        "passenger_sort": payload.get("passenger_sort"),
    }


def _normalize_passenger_sort_value(value):
    return (str(value or "").strip()).lower()


def _sort_passengers_for_pdf(passengers, sort_mode):
    mode = (sort_mode or "").strip().lower()
    if mode not in {"name", "ticket_number"}:
        return list(passengers or [])
    key_name = "ticket_number" if mode == "ticket_number" else "name"
    return sorted(
        list(passengers or []),
        key=lambda passenger: _normalize_passenger_sort_value(passenger.get(key_name))
    )


# ==================== TICKET CANCEL / SPLIT / CHANGE ROUTES ====================

def _compute_fare_hash(pnr, basic, k3, other_taxes, mu, ticket_total):
    """Compute a deterministic hash from fare data to detect duplicates."""
    fare_hash_data = f"{pnr}:{basic}:{k3}:{other_taxes}:{mu}:{ticket_total}"
    return hashlib.sha256(fare_hash_data.encode()).hexdigest()

def _next_ledger_order(agg_id, user_id):
    last = LedgerEntry.query.filter_by(
        aggregator_id=agg_id, user_id=user_id
    ).order_by(LedgerEntry.row_order.desc()).first()
    return (last.row_order + 1) if last else 0


@app.route("/api/tickets/<ticket_id>/cancel", methods=["POST"])
@login_required
def cancel_ticket(ticket_id):
    try:
        data = request.get_json() or {}
        ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
        if not ticket:
            return jsonify({"error": "Ticket not found"}), 404
        if not ticket.ledger_hash:
            return jsonify({"error": "This booking has not been added to the ledger yet. Please add it to the ledger first before cancelling."}), 400

        plan = _build_operation_plan(ticket, data, "cancel")
        operation, created_tickets = _execute_operation(ticket, plan, "cancel")
        return jsonify({
            "message": "Cancellation completed successfully.",
            "operation_id": operation.id,
            "ticket_status": "cancelled" if plan["scenario"] == "full" else "live",
            "created_ticket_ids": [item.id for item in created_tickets],
        }), 200
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        db.session.rollback()
        return jsonify({"error": f"Cancellation failed: {str(exc)}"}), 500


@app.route("/api/tickets/<ticket_id>/change", methods=["POST"])
@login_required
def change_ticket(ticket_id):
    try:
        data = request.get_json() or {}
        ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
        if not ticket:
            return jsonify({"error": "Ticket not found"}), 404
        if not ticket.ledger_hash:
            return jsonify({"error": "This booking has not been added to the ledger yet. Please add it to the ledger first before changing."}), 400

        plan = _build_operation_plan(ticket, data, "change")
        operation, created_tickets = _execute_operation(ticket, plan, "change")
        return jsonify({
            "message": "Change completed successfully.",
            "operation_id": operation.id,
            "ticket_status": "changed",
            "created_ticket_ids": [item.id for item in created_tickets],
        }), 200
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        db.session.rollback()
        return jsonify({"error": f"Change failed: {str(exc)}"}), 500


def _scale_components(components, ratio):
    return {
        "base": _round_money(parseFloat(components["base"]) * ratio),
        "k3": _round_money(parseFloat(components["k3"]) * ratio),
        "other": _round_money(parseFloat(components["other"]) * ratio),
        "mu": _round_money(parseFloat(components["mu"]) * ratio),
        "total": _round_money(parseFloat(components["total"]) * ratio),
        "non_markup_total": _round_money(parseFloat(components["non_markup_total"]) * ratio),
    }


def _subtract_components(left, right):
    base = _round_money(parseFloat(left["base"]) - parseFloat(right["base"]))
    k3 = _round_money(parseFloat(left["k3"]) - parseFloat(right["k3"]))
    other = _round_money(parseFloat(left["other"]) - parseFloat(right["other"]))
    mu = _round_money(parseFloat(left["mu"]) - parseFloat(right["mu"]))
    return {
        "base": base,
        "k3": k3,
        "other": other,
        "mu": mu,
        "total": _round_money(base + k3 + other + mu),
        "non_markup_total": _round_money(base + k3 + other),
    }


def _operation_entry_type(action_type, scenario):
    mapping = {
        ("cancel", "full"): "Full Cancel",
        ("cancel", "passenger"): "Passenger Cancel",
        ("cancel", "sector"): "Sector Cancel",
        ("cancel", "passenger_sector"): "Passenger + Sector Cancel",
        ("change", "full"): "Full Change",
        ("change", "passenger"): "Passenger Change",
        ("change", "sector"): "Sector Change",
        ("change", "passenger_sector"): "Passenger + Sector Change",
    }
    return mapping[(action_type, scenario)]


def _default_child_pnr(base_pnr, suffix):
    base = (base_pnr or "NO-PNR").strip().upper() or "NO-PNR"
    return f"{base}-{suffix}"


def _build_operation_plan(ticket, data, action_type):
    passengers = _json_list(ticket.passengers_data)
    segments = _json_list(ticket.segments_data)
    journey = _json_dict(ticket.journey_data)
    raw_data = _json_dict(ticket.raw_data)
    _ensure_passenger_internal_ids(passengers)

    source_ticket = {
        "id": ticket.id,
        "pnr": ticket.pnr,
        "booking_date": ticket.booking_date,
        "phone": ticket.phone,
        "currency": ticket.currency,
        "grand_total": ticket.grand_total,
        "class_of_travel": ticket.class_of_travel,
        "trip_type": ticket.trip_type,
        "status": ticket.status,
        "matched_itinerary_id": ticket.matched_itinerary_id,
        "parser_version": ticket.parser_version,
        "last_aggregator": ticket.last_aggregator or data.get("aggregator_id"),
        "last_booked_by": ticket.last_booked_by or data.get("booking_by") or "AB",
        "journey": journey,
        "raw_data": raw_data,
    }

    legs = _build_legs_from_data(segments, journey)
    passenger_indices = _normalize_selection(data.get("passenger_indices"), len(passengers))
    sector_indices = _normalize_selection(data.get("sector_indices"), len(legs))
    if not sector_indices:
        sector_indices = list(range(len(legs)))

    all_passengers = len(passenger_indices) == len(passengers)
    all_sectors = len(sector_indices) == len(legs)
    if all_passengers and all_sectors:
        scenario = "full"
    elif not all_passengers and all_sectors:
        scenario = "passenger"
    elif all_passengers and not all_sectors:
        scenario = "sector"
    else:
        scenario = "passenger_sector"

    if scenario in ("sector", "passenger_sector") and not data.get("sector_fares"):
        raise ValueError("Sector-wise fare breakup is required for sector-based cancel/change operations.")

    attachment_token = (data.get("attachment_token") or "").strip()
    if action_type == "change" and not attachment_token:
        raise ValueError("Upload the new ticket before confirming the change.")

    financials = _ticket_financials(passengers, journey)
    passenger_shares = _passenger_share_map(passengers, journey, data.get("per_person_fares"))
    selected_passenger_components = _sum_components([passenger_shares[idx] for idx in passenger_indices])
    sector_map = _sector_fare_map(sector_indices, data.get("sector_fares"))
    sector_components = {
        "base": _round_money(sum(item["base"] for item in sector_map.values())),
        "k3": _round_money(sum(item["k3"] for item in sector_map.values())),
        "other": _round_money(sum(item["other"] for item in sector_map.values())),
    }
    sector_components["non_markup_total"] = _round_money(sector_components["base"] + sector_components["k3"] + sector_components["other"])
    sector_ratio = _component_ratio(sector_components["non_markup_total"], financials["non_markup_total"]) if scenario in ("sector", "passenger_sector") else 1.0

    if scenario == "full":
        affected_components = financials
    elif scenario == "passenger":
        affected_components = selected_passenger_components
    elif scenario == "sector":
        affected_components = {
            "base": sector_components["base"],
            "k3": sector_components["k3"],
            "other": sector_components["other"],
            "mu": _round_money(financials["mu"] * sector_ratio),
            "total": 0.0,
            "non_markup_total": sector_components["non_markup_total"],
        }
        affected_components["total"] = _round_money(affected_components["base"] + affected_components["k3"] + affected_components["other"] + affected_components["mu"])
    else:
        affected_components = {
            "base": _round_money(selected_passenger_components["base"] * sector_ratio),
            "k3": _round_money(selected_passenger_components["k3"] * sector_ratio),
            "other": _round_money(selected_passenger_components["other"] * sector_ratio),
            "mu": _round_money(selected_passenger_components["mu"] * sector_ratio),
            "total": 0.0,
            "non_markup_total": 0.0,
        }
        affected_components["non_markup_total"] = _round_money(affected_components["base"] + affected_components["k3"] + affected_components["other"])
        affected_components["total"] = _round_money(affected_components["non_markup_total"] + affected_components["mu"])

    fee = _round_money(data.get("cancellation_charge", 0) if action_type == "cancel" else data.get("xxd_charge", 0))
    extra_fare = data.get("extra_fare") or {}
    extra_components = {
        "base": _round_money(extra_fare.get("base_fare", 0)),
        "k3": _round_money(extra_fare.get("k3_gst", 0)),
        "other": _round_money(extra_fare.get("other_taxes", 0)),
        "mu": 0.0,
        "total": 0.0,
        "non_markup_total": 0.0,
    }
    extra_components["non_markup_total"] = _round_money(extra_components["base"] + extra_components["k3"] + extra_components["other"])
    extra_components["total"] = extra_components["non_markup_total"]

    selected_passengers = [_clone_json(passengers[idx]) for idx in passenger_indices]
    remaining_passengers = [_clone_json(passengers[idx]) for idx in range(len(passengers)) if idx not in passenger_indices]
    full_leg_structure = [list(leg) for leg in legs]
    selected_segments = _slice_segments(segments, legs, sector_indices)
    remaining_sector_indices = [idx for idx in range(len(legs)) if idx not in sector_indices]
    remaining_segments = _slice_segments(segments, legs, remaining_sector_indices)
    full_segments_bundle = {"segments": segments, "legs": full_leg_structure}

    new_pnr = (data.get("new_pnr") or "").strip().upper()
    ticket_updates = []
    ticket_creates = []

    if action_type == "cancel":
        if scenario == "full":
            payload = _ticket_payload_from_parts(source_ticket, passengers, full_segments_bundle["segments"], financials, "cancelled", pnr=ticket.pnr, parent_ticket_id=ticket.parent_ticket_id, status_note="Full cancellation processed", cancellation_charge=fee, leg_structure=full_segments_bundle["legs"])
            ticket_updates.append({"ticket_id": ticket.id, "label": "Original booking", "payload": payload})
        elif scenario == "passenger":
            remaining_components = _subtract_components(financials, selected_passenger_components)
            root_payload = _ticket_payload_from_parts(source_ticket, remaining_passengers, full_segments_bundle["segments"], remaining_components, "live", pnr=ticket.pnr, parent_ticket_id=ticket.parent_ticket_id, status_note="Remaining passengers after passenger cancellation", leg_structure=full_segments_bundle["legs"])
            cancel_payload = _ticket_payload_from_parts(source_ticket, selected_passengers, full_segments_bundle["segments"], selected_passenger_components, "cancelled", pnr=new_pnr or _default_child_pnr(ticket.pnr, "CXL"), parent_ticket_id=ticket.id, status_note="Cancelled passenger split", cancellation_charge=fee, leg_structure=full_segments_bundle["legs"])
            ticket_updates.append({"ticket_id": ticket.id, "label": "Live booking", "payload": root_payload})
            ticket_creates.append({"label": "Cancelled booking", "payload": cancel_payload})
        elif scenario == "sector":
            remaining_components = _subtract_components(financials, affected_components)
            root_payload = _ticket_payload_from_parts(source_ticket, passengers, remaining_segments["segments"], remaining_components, "live", pnr=ticket.pnr, parent_ticket_id=ticket.parent_ticket_id, status_note="Live booking after sector cancellation", leg_structure=remaining_segments["legs"])
            cancel_payload = _ticket_payload_from_parts(source_ticket, passengers, selected_segments["segments"], affected_components, "cancelled", pnr=new_pnr or _default_child_pnr(ticket.pnr, "SCXL"), parent_ticket_id=ticket.id, status_note="Cancelled sector split", cancellation_charge=fee, leg_structure=selected_segments["legs"])
            ticket_updates.append({"ticket_id": ticket.id, "label": "Live booking", "payload": root_payload})
            ticket_creates.append({"label": "Cancelled sector booking", "payload": cancel_payload})
        else:
            unaffected_components = _subtract_components(financials, selected_passenger_components)
            live_selected_components = _subtract_components(selected_passenger_components, affected_components)
            root_payload = _ticket_payload_from_parts(source_ticket, remaining_passengers, full_segments_bundle["segments"], unaffected_components, "live", pnr=ticket.pnr, parent_ticket_id=ticket.parent_ticket_id, status_note="Remaining passengers after passenger + sector cancellation", leg_structure=full_segments_bundle["legs"])
            live_split_payload = _ticket_payload_from_parts(source_ticket, selected_passengers, remaining_segments["segments"], live_selected_components, "live", pnr=_default_child_pnr(ticket.pnr, "LIVE"), parent_ticket_id=ticket.id, status_note="Live split for remaining sectors", leg_structure=remaining_segments["legs"])
            cancel_payload = _ticket_payload_from_parts(source_ticket, selected_passengers, selected_segments["segments"], affected_components, "cancelled", pnr=new_pnr or _default_child_pnr(ticket.pnr, "PSCXL"), parent_ticket_id=ticket.id, status_note="Cancelled passenger + sector split", cancellation_charge=fee, leg_structure=selected_segments["legs"])
            ticket_updates.append({"ticket_id": ticket.id, "label": "Remaining passengers booking", "payload": root_payload})
            ticket_creates.append({"label": "Live split booking", "payload": live_split_payload})
            ticket_creates.append({"label": "Cancelled split booking", "payload": cancel_payload})
    else:
        if scenario == "full":
            changed_total = {
                "base": _round_money(financials["base"] + extra_components["base"]),
                "k3": _round_money(financials["k3"] + extra_components["k3"]),
                "other": _round_money(financials["other"] + extra_components["other"]),
                "mu": financials["mu"],
                "total": 0.0,
                "non_markup_total": 0.0,
            }
            changed_total["non_markup_total"] = _round_money(changed_total["base"] + changed_total["k3"] + changed_total["other"])
            changed_total["total"] = _round_money(changed_total["non_markup_total"] + changed_total["mu"])
            payload = _ticket_payload_from_parts(source_ticket, passengers, full_segments_bundle["segments"], changed_total, "changed", pnr=new_pnr or ticket.pnr, parent_ticket_id=ticket.parent_ticket_id, status_note="Full ticket change confirmed", leg_structure=full_segments_bundle["legs"])
            ticket_updates.append({"ticket_id": ticket.id, "label": "Changed booking", "payload": payload})
        elif scenario == "passenger":
            remaining_components = _subtract_components(financials, selected_passenger_components)
            changed_components = {
                "base": _round_money(selected_passenger_components["base"] + extra_components["base"]),
                "k3": _round_money(selected_passenger_components["k3"] + extra_components["k3"]),
                "other": _round_money(selected_passenger_components["other"] + extra_components["other"]),
                "mu": selected_passenger_components["mu"],
                "total": 0.0,
                "non_markup_total": 0.0,
            }
            changed_components["non_markup_total"] = _round_money(changed_components["base"] + changed_components["k3"] + changed_components["other"])
            changed_components["total"] = _round_money(changed_components["non_markup_total"] + changed_components["mu"])
            root_payload = _ticket_payload_from_parts(source_ticket, remaining_passengers, full_segments_bundle["segments"], remaining_components, "live", pnr=ticket.pnr, parent_ticket_id=ticket.parent_ticket_id, status_note="Remaining passengers after passenger change", leg_structure=full_segments_bundle["legs"])
            changed_payload = _ticket_payload_from_parts(source_ticket, selected_passengers, full_segments_bundle["segments"], changed_components, "changed", pnr=new_pnr or _default_child_pnr(ticket.pnr, "PCHG"), parent_ticket_id=ticket.id, status_note="Changed passenger split", leg_structure=full_segments_bundle["legs"])
            ticket_updates.append({"ticket_id": ticket.id, "label": "Live booking", "payload": root_payload})
            ticket_creates.append({"label": "Changed booking", "payload": changed_payload})
        elif scenario == "sector":
            remaining_components = _subtract_components(financials, affected_components)
            changed_components = {
                "base": _round_money(affected_components["base"] + extra_components["base"]),
                "k3": _round_money(affected_components["k3"] + extra_components["k3"]),
                "other": _round_money(affected_components["other"] + extra_components["other"]),
                "mu": affected_components["mu"],
                "total": 0.0,
                "non_markup_total": 0.0,
            }
            changed_components["non_markup_total"] = _round_money(changed_components["base"] + changed_components["k3"] + changed_components["other"])
            changed_components["total"] = _round_money(changed_components["non_markup_total"] + changed_components["mu"])
            root_payload = _ticket_payload_from_parts(source_ticket, passengers, remaining_segments["segments"], remaining_components, "live", pnr=ticket.pnr, parent_ticket_id=ticket.parent_ticket_id, status_note="Remaining sectors after sector change", leg_structure=remaining_segments["legs"])
            changed_payload = _ticket_payload_from_parts(source_ticket, passengers, selected_segments["segments"], changed_components, "changed", pnr=new_pnr or _default_child_pnr(ticket.pnr, "SCHG"), parent_ticket_id=ticket.id, status_note="Changed sector split", leg_structure=selected_segments["legs"])
            ticket_updates.append({"ticket_id": ticket.id, "label": "Live booking", "payload": root_payload})
            ticket_creates.append({"label": "Changed sector booking", "payload": changed_payload})
        else:
            unaffected_components = _subtract_components(financials, selected_passenger_components)
            live_selected_components = _subtract_components(selected_passenger_components, affected_components)
            changed_components = {
                "base": _round_money(affected_components["base"] + extra_components["base"]),
                "k3": _round_money(affected_components["k3"] + extra_components["k3"]),
                "other": _round_money(affected_components["other"] + extra_components["other"]),
                "mu": affected_components["mu"],
                "total": 0.0,
                "non_markup_total": 0.0,
            }
            changed_components["non_markup_total"] = _round_money(changed_components["base"] + changed_components["k3"] + changed_components["other"])
            changed_components["total"] = _round_money(changed_components["non_markup_total"] + changed_components["mu"])
            root_payload = _ticket_payload_from_parts(source_ticket, remaining_passengers, full_segments_bundle["segments"], unaffected_components, "live", pnr=ticket.pnr, parent_ticket_id=ticket.parent_ticket_id, status_note="Remaining passengers after passenger + sector change", leg_structure=full_segments_bundle["legs"])
            live_split_payload = _ticket_payload_from_parts(source_ticket, selected_passengers, remaining_segments["segments"], live_selected_components, "live", pnr=_default_child_pnr(ticket.pnr, "LIVE"), parent_ticket_id=ticket.id, status_note="Live split for remaining sectors", leg_structure=remaining_segments["legs"])
            changed_payload = _ticket_payload_from_parts(source_ticket, selected_passengers, selected_segments["segments"], changed_components, "changed", pnr=new_pnr or _default_child_pnr(ticket.pnr, "PSCHG"), parent_ticket_id=ticket.id, status_note="Changed passenger + sector split", leg_structure=selected_segments["legs"])
            ticket_updates.append({"ticket_id": ticket.id, "label": "Remaining passengers booking", "payload": root_payload})
            ticket_creates.append({"label": "Live split booking", "payload": live_split_payload})
            ticket_creates.append({"label": "Changed split booking", "payload": changed_payload})

    selected_routes = []
    for leg_idx in sector_indices:
        segment_group = legs[leg_idx]
        first_seg = segments[segment_group[0]]
        last_seg = segments[segment_group[-1]]
        selected_routes.append(f"{(first_seg.get('departure') or {}).get('airport', '---')} → {(last_seg.get('arrival') or {}).get('airport', '---')}")

    summary = {
        "action_type": action_type,
        "scenario": scenario,
        "affected_passengers": [{"name": passengers[idx].get("name", f"Passenger {idx + 1}"), "system_ticket_number": passengers[idx].get("system_ticket_number")} for idx in passenger_indices],
        "affected_sectors": selected_routes,
        "affected_fare": affected_components,
        "fees": {"operation_fee": fee, "extra_fare": extra_components},
        "financial_impact": {
            "refund_amount": _round_money(affected_components["total"] - fee) if action_type == "cancel" else 0,
            "additional_collection": _round_money(extra_components["total"] + fee) if action_type == "change" else 0,
        },
        "resulting_bookings": [{
            "label": item["label"],
            "pnr": item["payload"]["pnr"],
            "ticket_status": item["payload"]["ticket_status"],
            "passenger_count": len(_json_list(item["payload"]["passengers_data"])),
            "sector_count": len(_json_list(item["payload"]["segments_data"])),
            "grand_total": item["payload"]["grand_total"],
        } for item in (ticket_updates + ticket_creates)],
        "new_ticket_required": action_type == "change",
        "attachment_token": attachment_token,
        "remarks": (data.get("remarks") or "").strip(),
    }

    return {
        "summary": summary,
        "ticket_updates": ticket_updates,
        "ticket_creates": ticket_creates,
        "scenario": scenario,
        "agg_id": source_ticket["last_aggregator"],
        "booking_by": source_ticket["last_booked_by"],
        "fee": fee,
        "affected_components": affected_components,
        "extra_components": extra_components,
        "attachment_token": attachment_token,
        "remarks": (data.get("remarks") or "").strip(),
    }


def _execute_operation(ticket, plan, action_type):
    before_state = []
    created_tickets = []
    updated_ticket_ids = []
    root_ticket_id = ticket.id

    for item in plan["ticket_updates"]:
        current = Ticket.query.filter_by(id=item["ticket_id"], **get_org_scope()).first()
        before_state.append(_serialize_ticket_model(current))
        _apply_ticket_payload(current, item["payload"])
        updated_ticket_ids.append(current.id)

    for item in plan["ticket_creates"]:
        new_ticket = Ticket(user_id=session["user_id"], organization_id=session.get('organization_id'))
        _apply_ticket_payload(new_ticket, item["payload"])
        db.session.add(new_ticket)
        db.session.flush()
        created_tickets.append(new_ticket)

    root_after = Ticket.query.filter_by(id=ticket.id, **get_org_scope()).first()
    operation = TicketOperation(
        user_id=session["user_id"],
        action_type=action_type,
        scenario=plan["scenario"],
        aggregator_id=plan["agg_id"],
        preview_data=json.dumps(plan["summary"]),
        before_state=json.dumps(before_state),
        after_state=json.dumps([_serialize_ticket_model(root_after)] + [_serialize_ticket_model(item) for item in created_tickets]),
        metadata_json=json.dumps({
            "created_ticket_ids": [item.id for item in created_tickets],
            "updated_ticket_ids": updated_ticket_ids,
            "attachment_token": plan["attachment_token"],
            "remarks": plan["remarks"],
        }),
    )
    operation.ticket_id = root_ticket_id
    operation.root_ticket_id = root_ticket_id
    db.session.add(operation)
    db.session.flush()

    if plan["agg_id"]:
        order = _next_ledger_order(plan["agg_id"], session["user_id"])
        ledger_ticket_id = created_tickets[-1].id if created_tickets else ticket.id
        pnr = created_tickets[-1].pnr if created_tickets else ticket.pnr
        if action_type == "cancel":
            ledger_components = {
                "base": -plan["affected_components"]["base"],
                "k3": -plan["affected_components"]["k3"],
                "other": -plan["affected_components"]["other"],
                "mu": -plan["affected_components"]["mu"],
            }
            entry = _create_ledger_entry_from_plan(plan["agg_id"], session["user_id"], order, pnr, plan["booking_by"], _operation_entry_type(action_type, plan["scenario"]), ledger_components, plan["fee"], f"Refund processed for {plan['scenario']} cancellation", ledger_ticket_id)
        else:
            entry = _create_ledger_entry_from_plan(plan["agg_id"], session["user_id"], order, pnr, plan["booking_by"], _operation_entry_type(action_type, plan["scenario"]), plan["extra_components"], plan["fee"], f"Change confirmed for {plan['scenario']} scenario", ledger_ticket_id)
        db.session.add(OperationLedgerLink(user_id=session["user_id"], operation_id=operation.id, ledger_entry_id=entry.id))

    db.session.commit()
    if plan["agg_id"]:
        _recalc_running_balance(plan["agg_id"], session["user_id"])
    return operation, created_tickets


@app.route("/api/tickets/<ticket_id>/operations/preview", methods=["POST"])
@login_required
def preview_ticket_operation(ticket_id):
    try:
        data = request.get_json() or {}
        action_type = (data.get("action_type") or "").strip().lower()
        if action_type not in ("cancel", "change"):
            return jsonify({"error": "action_type must be cancel or change"}), 400
        ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
        if not ticket:
            return jsonify({"error": "Ticket not found"}), 404
        if not ticket.ledger_hash:
            return jsonify({"error": "Add this booking to the ledger before running cancel/change operations."}), 400
        plan = _build_operation_plan(ticket, data, action_type)
        return jsonify(plan["summary"])
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        db.session.rollback()
        return jsonify({"error": f"Preview failed: {str(exc)}"}), 500


@app.route("/api/tickets/<ticket_id>/change-attachment", methods=["POST"])
@login_required
def upload_change_attachment(ticket_id):
    ticket = Ticket.query.filter_by(id=ticket_id, **get_org_scope()).first()
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        return jsonify({"error": "Please upload the new ticket file."}), 400
    filename = secure_filename(uploaded.filename)
    token = f"{ticket_id}-{uuid.uuid4().hex[:8]}-{filename}"
    path = os.path.join(UPLOAD_FOLDER, token)
    uploaded.save(path)
    return jsonify({"attachment_token": token, "filename": filename})


# ==================== FARE RULES API ====================

FARE_RULE_FIELDS = ['airline_code', 'airline_name', 'fare_type', 'fare_display_name',
                    'baggage_cabin', 'baggage_checkin', 'baggage_pcs',
                    'seat', 'meal', 'cancellation_charges', 'change_penalty',
                    'refundability', 'notes']

def _fare_rule_to_dict(rule):
    return {
        'id': rule.id,
        'airline_code': rule.airline_code,
        'airline_name': rule.airline_name or '',
        'fare_type': rule.fare_type,
        'fare_display_name': rule.fare_display_name or '',
        'baggage_cabin': rule.baggage_cabin or '',
        'baggage_checkin': rule.baggage_checkin or '',
        'baggage_pcs': rule.baggage_pcs or '',
        'seat': rule.seat or '',
        'meal': rule.meal or '',
        'cancellation_charges': rule.cancellation_charges or '',
        'change_penalty': rule.change_penalty or '',
        'refundability': rule.refundability or '',
        'notes': rule.notes or '',
        'created_at': rule.created_at.isoformat() if rule.created_at else None,
        'updated_at': rule.updated_at.isoformat() if rule.updated_at else None,
    }


@app.route("/api/fare-rules", methods=["GET"])
def get_fare_rules():
    """List all fare rules, optionally filtered by airline_code."""
    airline_code = request.args.get('airline_code', '').strip().upper()
    query = FareRule.query
    if airline_code:
        query = query.filter_by(airline_code=airline_code)
    rules = query.order_by(FareRule.airline_code, FareRule.fare_type).all()
    return jsonify({"fare_rules": [_fare_rule_to_dict(r) for r in rules]})


@app.route("/api/fare-rules/<airline_code>/<fare_type>", methods=["GET"])
def get_fare_rule_by_airline_fare(airline_code, fare_type):
    """Get a specific fare rule by airline code + fare type."""
    rule = FareRule.query.filter_by(
        airline_code=airline_code.upper(),
        fare_type=fare_type.lower()
    ).first()
    if not rule:
        return jsonify({"error": "Not found"}), 404
    return jsonify({"fare_rule": _fare_rule_to_dict(rule)})


@app.route("/api/fare-rules/lookup", methods=["POST"])
def lookup_fare_rules():
    """Batch lookup: given airline_code and list of fare_types, return all matching rules."""
    data = request.get_json(force=True) or {}
    airline_code = (data.get('airline_code') or '').strip().upper()
    fare_types = data.get('fare_types', [])
    if not airline_code or not fare_types:
        return jsonify({"fare_rules": {}})
    fare_types_lower = [ft.lower() for ft in fare_types]
    rules = FareRule.query.filter(
        FareRule.airline_code == airline_code,
        FareRule.fare_type.in_(fare_types_lower)
    ).all()
    result = {}
    for r in rules:
        result[r.fare_type] = _fare_rule_to_dict(r)
    return jsonify({"fare_rules": result})


@app.route("/api/fare-rules", methods=["POST"])
def create_fare_rule():
    """Create a new fare rule."""
    data = request.get_json(force=True) or {}
    airline_code = (data.get('airline_code') or '').strip().upper()
    fare_type = (data.get('fare_type') or '').strip().lower()
    if not airline_code or not fare_type:
        return jsonify({"error": "airline_code and fare_type are required"}), 400

    # Check for duplicate
    existing = FareRule.query.filter_by(airline_code=airline_code, fare_type=fare_type).first()
    if existing:
        return jsonify({"error": f"Fare rule for {airline_code} / {fare_type} already exists. Use PUT to update."}), 409

    rule = FareRule(airline_code=airline_code, fare_type=fare_type)
    for field in FARE_RULE_FIELDS:
        if field in data and field not in ('airline_code', 'fare_type'):
            setattr(rule, field, (data[field] or '').strip())
    db.session.add(rule)
    db.session.commit()
    return jsonify({"fare_rule": _fare_rule_to_dict(rule)}), 201


@app.route("/api/fare-rules/<rule_id>", methods=["PUT"])
def update_fare_rule(rule_id):
    """Update an existing fare rule."""
    rule = FareRule.query.get(rule_id)
    if not rule:
        return jsonify({"error": "Not found"}), 404
    data = request.get_json(force=True) or {}
    for field in FARE_RULE_FIELDS:
        if field in data:
            setattr(rule, field, (data[field] or '').strip())
    db.session.commit()
    return jsonify({"fare_rule": _fare_rule_to_dict(rule)})


@app.route("/api/fare-rules/<rule_id>", methods=["DELETE"])
def delete_fare_rule(rule_id):
    """Delete a fare rule."""
    rule = FareRule.query.get(rule_id)
    if not rule:
        return jsonify({"error": "Not found"}), 404
    db.session.delete(rule)
    db.session.commit()
    return jsonify({"success": True})


# ==================== OWNERSHIP ROUTES ====================

OWNERSHIP_SHEET_PATH = os.path.join(os.path.dirname(__file__), "Copy of Ownership Sheet.xlsx")
OWNERSHIP_STATUS_FIELDS = {
    "proposalStatus": "proposal_status",
    "flightsStatus": "flights_status",
    "visaStatus": "visa_status",
    "hotelsStatus": "hotels_status",
    "sectorTicketsStatus": "sector_tickets_status",
    "sightseeingStatus": "sightseeing_status",
    "insuranceStatus": "insurance_status",
    "travelingStatus": "traveling_status",
    "travefyTaskListStatus": "travefy_task_list_status",
    "tripFeedbackFormStatus": "trip_feedback_form_status",
}
OWNERSHIP_TRIP_FIELDS = {
    "guestName": "guest_name",
    "pax": "pax",
    "destination": "destination",
    "startDate": "start_date",
    "endDate": "end_date",
    "owner": "owner",
    "masterSheetUrl": "master_sheet_url",
    "lastStatusUpdateDate": "last_status_update_date",
    "latestUpdate": "latest_update",
    "presentWorkAssignedTo": "present_work_assigned_to",
    "archived": "archived",
    **OWNERSHIP_STATUS_FIELDS,
}
OWNERSHIP_STATUS_VALUES = {
    "complete": "complete",
    "completed": "complete",
    "ongoing": "ongoing",
    "in progress": "ongoing",
    "pending": "pending",
    "notrequired": "notrequired",
    "not required": "notrequired",
}
OWNERSHIP_ALLOWED_STATUS_VALUES = {"pending", "ongoing", "complete", "notrequired"}
OWNERSHIP_DEFAULT_SUBTASKS = {
    "proposal": [],
    "visa": [],
    "flights": [],
    "hotels": [],
    "sectorTickets": [],
    "sightseeing": [],
    "insurance": [],
    "travefy": [],
    "travefyTaskList": [],
    "tripFeedbackForm": [],
}


def _ownership_user_id():
    return session.get("user_id")


def _normalize_owner(value):
    return str(value or "").strip()


def _normalize_ownership_status(value, default="pending"):
    if value is None:
        return default
    text_value = str(value).strip()
    if not text_value:
        return default
    status = OWNERSHIP_STATUS_VALUES.get(text_value.lower(), text_value.lower().replace(" ", ""))
    return status if status in OWNERSHIP_ALLOWED_STATUS_VALUES else default


def _parse_ownership_date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text_value = str(value).strip()
    if not text_value:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text_value, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text_value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _ownership_json_safe(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _ownership_json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_ownership_json_safe(item) for item in value]
    return value


def _ownership_email_sender_configured():
    return bool(_OWNERSHIP_SMTP_HOST and _OWNERSHIP_SMTP_FROM)


def _ownership_parse_reminder_days(reminder):
    if not isinstance(reminder, dict):
        return None
    raw_days = reminder.get("days")
    if raw_days in (None, ""):
        raw_days = reminder.get("days_before")
    try:
        days = int(raw_days)
    except (TypeError, ValueError):
        return None
    return days if days != 0 else None


def _ownership_trip_reminder_records(trip):
    reminders = trip.reminders_json if isinstance(trip.reminders_json, list) else []
    normalized = []
    for reminder in reminders:
        days = _ownership_parse_reminder_days(reminder)
        if days is None:
            continue
        normalized.append({
            "id": str(reminder.get("id") or uuid.uuid4()),
            "days": days,
            "label": str(reminder.get("label") or f"{abs(days)} days {'before' if days > 0 else 'after'}").strip(),
            "emailSentFor": str(reminder.get("emailSentFor") or reminder.get("email_sent_for") or "").strip(),
            "emailSentAt": str(reminder.get("emailSentAt") or reminder.get("email_sent_at") or "").strip(),
        })
    return normalized


def _ownership_reminder_due_date(trip, reminder):
    if not isinstance(reminder, dict):
        return None
    days = _ownership_parse_reminder_days(reminder)
    if days is None:
        return None
    if days > 0:
        base_date = trip.start_date or trip.end_date
        if not base_date:
            return None
        return base_date - timedelta(days=days)
    base_date = trip.end_date or trip.start_date
    if not base_date:
        return None
    return base_date + timedelta(days=abs(days))


def _update_ownership_trip_next_reminder_due_date(trip):
    reminders = _ownership_trip_reminder_records(trip)
    next_due_date = None
    for reminder in reminders:
        due_date = _ownership_reminder_due_date(trip, reminder)
        if due_date is None:
            continue
        sent_for = str(reminder.get("emailSentFor") or "").strip()
        if sent_for and sent_for == due_date.isoformat():
            continue
        if next_due_date is None or due_date < next_due_date:
            next_due_date = due_date
    trip.next_reminder_due_date = next_due_date
    return next_due_date


def _ownership_trip_email_recipients(trip):
    recipients = []

    def _append(address):
        normalized = str(address or "").strip()
        if normalized and normalized not in recipients:
            recipients.append(normalized)

    for address in _OWNERSHIP_REMINDER_RECIPIENTS:
        _append(address)

    return recipients


def _ownership_format_trip_summary(trip):
    parts = [f"Guest: {trip.guest_name or 'Unknown'}"]
    if trip.destination:
        parts.append(f"Destination: {trip.destination}")
    if trip.start_date:
        parts.append(f"Start: {trip.start_date.isoformat()}")
    if trip.end_date:
        parts.append(f"End: {trip.end_date.isoformat()}")
    if trip.owner:
        parts.append(f"Owner: {trip.owner}")
    if trip.present_work_assigned_to:
        parts.append(f"Assigned to: {trip.present_work_assigned_to}")
    if trip.latest_update:
        parts.append(f"Latest update: {trip.latest_update}")
    return "\n".join(parts)


def _ownership_trip_status_summary(trip):
    return [
        ("Proposal", trip.proposal_status or "pending"),
        ("Flights", trip.flights_status or "pending"),
        ("Visa", trip.visa_status or "pending"),
        ("Hotels", trip.hotels_status or "pending"),
        ("Sector tickets", trip.sector_tickets_status or "pending"),
        ("Sightseeing", trip.sightseeing_status or "pending"),
        ("Insurance", trip.insurance_status or "pending"),
        ("Traveling", trip.traveling_status or "pending"),
        ("Travefy tasks", trip.travefy_task_list_status or "pending"),
        ("Feedback form", trip.trip_feedback_form_status or "pending"),
    ]


def _ownership_trip_subtask_groups(trip):
    groups = trip.subtasks_json if isinstance(trip.subtasks_json, dict) else {}
    return groups if groups else {}


def _ownership_format_subtask_line(item):
    if not isinstance(item, dict):
        return None
    text = str(item.get("text") or "").strip()
    if not text:
        return None
    status = "Done" if item.get("done") else "Open"
    assignee = str(item.get("assignee") or "").strip()
    due_date = str(item.get("dueDate") or "").strip()
    fragments = [status]
    if assignee:
        fragments.append(f"Assignee: {assignee}")
    if due_date:
        fragments.append(f"Due: {due_date}")
    return f"- {text} ({'; '.join(fragments)})"


def _ownership_build_reminder_email(trip, reminders):
    reminder_lines = []
    for reminder in reminders:
        due_date = reminder.get("dueDate")
        due_text = due_date.isoformat() if hasattr(due_date, "isoformat") else str(due_date)
        label = reminder.get("label") or f"{abs(reminder.get('days', 0))} days {'before' if reminder.get('days', 0) > 0 else 'after'}"
        reminder_lines.append(f"- {label} (due {due_text})")

    subject = f"Ownership reminder: {trip.guest_name or 'Trip'}"
    if len(reminders) == 1:
        subject = f"Ownership reminder: {trip.guest_name or 'Trip'} - {reminders[0].get('label') or 'Reminder'}"

    status_lines = [
        f"- {label}: {status}"
        for label, status in _ownership_trip_status_summary(trip)
    ]
    subtask_lines = []
    for group_name, items in _ownership_trip_subtask_groups(trip).items():
        if not isinstance(items, list) or not items:
            continue
        subtask_lines.append(f"{group_name}:")
        for item in items:
            formatted = _ownership_format_subtask_line(item)
            if formatted:
                subtask_lines.append(f"  {formatted}")
    if not subtask_lines:
        subtask_lines.append("- No subtasks recorded")

    text_body = (
        f"Hello,\n\n"
        f"You have an ownership reminder for the following trip:\n\n"
        f"{_ownership_format_trip_summary(trip)}\n\n"
        f"Status snapshot:\n"
        f"{chr(10).join(status_lines)}\n\n"
        f"Task details:\n"
        f"{chr(10).join(subtask_lines)}\n\n"
        f"Due reminder(s):\n"
        f"{chr(10).join(reminder_lines)}\n\n"
        f"Please review the trip in the Ownership dashboard.\n"
    )

    html_body = "<html><body style=\"font-family:Arial,sans-serif;line-height:1.5;color:#111827;\">"
    html_body += "<p>Hello,</p>"
    html_body += "<p>You have an ownership reminder for the following trip:</p>"
    html_body += "<pre style=\"background:#f8fafc;border:1px solid #e5e7eb;padding:12px;border-radius:8px;white-space:pre-wrap;\">"
    html_body += _ownership_format_trip_summary(trip)
    html_body += "</pre>"
    html_body += "<p><strong>Status snapshot:</strong></p><ul>"
    html_body += "".join(f"<li>{line[2:] if line.startswith('- ') else line}</li>" for line in status_lines)
    html_body += "</ul>"
    html_body += "<p><strong>Task details:</strong></p><pre style=\"background:#f8fafc;border:1px solid #e5e7eb;padding:12px;border-radius:8px;white-space:pre-wrap;\">"
    html_body += chr(10).join(subtask_lines)
    html_body += "</pre>"
    html_body += "<p><strong>Due reminder(s):</strong></p><ul>"
    html_body += "".join(f"<li>{reminder_line[2:] if reminder_line.startswith('- ') else reminder_line}</li>" for reminder_line in reminder_lines)
    html_body += "</ul><p>Please review the trip in the Ownership dashboard.</p></body></html>"

    return subject, text_body, html_body


def _send_ownership_email(recipients, subject, text_body, html_body=None):
    if not recipients:
        return False, "no_recipients"
    if not _ownership_email_sender_configured():
        return False, "smtp_not_configured"

    message = EmailMessage()
    message["From"] = _OWNERSHIP_SMTP_FROM
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message.set_content(text_body)
    if html_body:
        message.add_alternative(html_body, subtype="html")

    smtp = None
    try:
        if _OWNERSHIP_SMTP_USE_SSL:
            smtp = smtplib.SMTP_SSL(_OWNERSHIP_SMTP_HOST, _OWNERSHIP_SMTP_PORT, timeout=_OWNERSHIP_SMTP_TIMEOUT)
        else:
            smtp = smtplib.SMTP(_OWNERSHIP_SMTP_HOST, _OWNERSHIP_SMTP_PORT, timeout=_OWNERSHIP_SMTP_TIMEOUT)
            if _OWNERSHIP_SMTP_USE_TLS:
                smtp.starttls(context=ssl.create_default_context())
        if _OWNERSHIP_SMTP_USERNAME:
            smtp.login(_OWNERSHIP_SMTP_USERNAME, _OWNERSHIP_SMTP_PASSWORD)
        smtp.send_message(message)
        return True, None
    except Exception as exc:
        return False, exc
    finally:
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:
                try:
                    smtp.close()
                except Exception:
                    pass


def _ownership_scan_and_send_reminders():
    if not _ownership_email_sender_configured():
        return {"sent": 0, "skipped": 0, "reason": "smtp_not_configured"}

    lock_owner = None
    redis_client = getattr(_dashboard_cache, "_redis", None)
    redis_lock_key = _dashboard_cache.namespaced("ownership:reminders:lock")
    if redis_client is not None:
        try:
            token = uuid.uuid4().hex
            locked = redis_client.set(redis_lock_key, token, nx=True, ex=max(_OWNERSHIP_REMINDER_SCAN_SECONDS * 2, 60))
            if not locked:
                return {"sent": 0, "skipped": 0, "reason": "locked"}
            lock_owner = ("redis", token)
        except Exception:
            lock_owner = None

    if lock_owner is None and not _ownership_reminder_lock.acquire(blocking=False):
        return {"sent": 0, "skipped": 0, "reason": "locked"}
    if lock_owner is None:
        lock_owner = ("local", None)

    sent_count = 0
    skipped_count = 0
    try:
        with app.app_context():
            today = datetime.utcnow().date()
            reminder_query = _ownership_query().filter(
                OwnershipTrip.next_reminder_due_date.isnot(None),
                OwnershipTrip.next_reminder_due_date <= today,
            )
            trips = reminder_query.options(
                load_only(
                    OwnershipTrip.id,
                    OwnershipTrip.user_id,
                    OwnershipTrip.guest_name,
                    OwnershipTrip.owner,
                    OwnershipTrip.destination,
                    OwnershipTrip.start_date,
                    OwnershipTrip.end_date,
                    OwnershipTrip.last_status_update_date,
                    OwnershipTrip.master_sheet_url,
                    OwnershipTrip.latest_update,
                    OwnershipTrip.present_work_assigned_to,
                    OwnershipTrip.next_reminder_due_date,
                    OwnershipTrip.reminders_json,
                    OwnershipTrip.subtasks_json,
                    OwnershipTrip.archived,
                ),
                defer(OwnershipTrip.raw_sheet_data),
            ).all()
            for trip in trips:
                reminder_records = _ownership_trip_reminder_records(trip)
                if not reminder_records:
                    skipped_count += 1
                    continue

                due_reminders = []
                normalized_records = []
                for reminder in reminder_records:
                    due_date = _ownership_reminder_due_date(trip, reminder)
                    reminder["dueDate"] = due_date
                    normalized_records.append(reminder)
                    if due_date is None:
                        continue
                    sent_for = str(reminder.get("emailSentFor") or "").strip()
                    if sent_for == due_date.isoformat():
                        continue
                    if due_date > today:
                        continue
                    due_reminders.append(reminder)

                if not due_reminders:
                    continue

                recipients = _ownership_trip_email_recipients(trip)
                if not recipients:
                    skipped_count += 1
                    continue

                subject, text_body, html_body = _ownership_build_reminder_email(trip, due_reminders)
                sent, error = _send_ownership_email(recipients, subject, text_body, html_body)
                if not sent:
                    app.logger.warning(
                        "Ownership reminder email failed for trip %s: %s",
                        trip.id,
                        error,
                    )
                    continue

                sent_at = datetime.utcnow().isoformat() + "Z"
                for reminder in normalized_records:
                    due_date = reminder.get("dueDate")
                    if due_date is not None and reminder in due_reminders:
                        reminder["emailSentFor"] = due_date.isoformat()
                        reminder["emailSentAt"] = sent_at
                trip.reminders_json = [
                    {
                        "id": reminder["id"],
                        "days": reminder["days"],
                        "label": reminder["label"],
                        **({"emailSentFor": reminder["emailSentFor"]} if reminder.get("emailSentFor") else {}),
                        **({"emailSentAt": reminder["emailSentAt"]} if reminder.get("emailSentAt") else {}),
                    }
                    for reminder in normalized_records
                ]
                _update_ownership_trip_next_reminder_due_date(trip)
                db.session.add(trip)
                try:
                    db.session.commit()
                except Exception as exc:
                    db.session.rollback()
                    app.logger.warning("Failed to persist ownership reminder send state for trip %s: %s", trip.id, exc)
                    continue
                sent_count += 1
        return {"sent": sent_count, "skipped": skipped_count}
    finally:
        if lock_owner and lock_owner[0] == "redis":
            try:
                current_token = redis_client.get(redis_lock_key)
                if current_token == lock_owner[1]:
                    redis_client.delete(redis_lock_key)
            except Exception:
                pass
        elif lock_owner and lock_owner[0] == "local":
            try:
                _ownership_reminder_lock.release()
            except Exception:
                pass


def _ownership_reminder_worker():
    if _OWNERSHIP_REMINDER_INITIAL_DELAY_SECONDS:
        time_module.sleep(_OWNERSHIP_REMINDER_INITIAL_DELAY_SECONDS)
    while True:
        try:
            result = _ownership_scan_and_send_reminders()
            if result.get("sent"):
                app.logger.info("Ownership reminders sent: %s", result["sent"])
        except Exception:
            app.logger.exception("Ownership reminder worker failed")
        time_module.sleep(_OWNERSHIP_REMINDER_SCAN_SECONDS)


def _ensure_ownership_reminder_worker():
    global _ownership_reminder_thread_started
    with _ownership_reminder_worker_start_lock:
        if _ownership_reminder_thread_started:
            return
        worker = threading.Thread(target=_ownership_reminder_worker, name="ownership-reminder-worker", daemon=True)
        worker.start()
        _ownership_reminder_thread_started = True


def _ownership_request_version(payload):
    try:
        version = int(payload.get("version"))
    except (TypeError, ValueError, AttributeError):
        return None
    return version if version > 0 else None


def _ownership_query():
    org_id = session.get("organization_id")
    query = OwnershipTrip.query
    if org_id:
        return query.filter(db.or_(OwnershipTrip.organization_id == org_id, OwnershipTrip.organization_id.is_(None)))
    return query


def _ownership_cache_version_store_key():
    return _dashboard_cache.namespaced("ownership:cache:version")


def _ownership_cache_version():
    try:
        value = _dashboard_cache.get_int(_ownership_cache_version_store_key(), default=1)
    except Exception:
        value = 1
    with _ownership_cache_version_state["lock"]:
        _ownership_cache_version_state["value"] = value
        _ownership_cache_version_state["last_sync_at"] = time_module.time()
        return value


def _ownership_sync_state_row():
    state = db.session.get(OwnershipSyncState, "global")
    if state is None:
        state = OwnershipSyncState(id="global", version=_ownership_cache_version())
        db.session.add(state)
        db.session.flush()
    with _ownership_cache_version_state["lock"]:
        _ownership_cache_version_state["value"] = int(state.version or 1)
        _ownership_cache_version_state["last_sync_at"] = time_module.time()
    return state


def _bump_ownership_sync_version():
    try:
        version = _dashboard_cache.incr(_ownership_cache_version_store_key())
    except Exception:
        version = 1
    with _ownership_cache_version_state["lock"]:
        _ownership_cache_version_state["value"] = version
        _ownership_cache_version_state["last_sync_at"] = time_module.time()
    return version


def _ownership_cache_get(kind):
    key = _ownership_cache_key(kind)
    return _dashboard_cache.get_json(key), key


def _ownership_cache_set(key, payload):
    _dashboard_cache.set_json(key, payload, _OWNERSHIP_CACHE_TTL_SECONDS)


def _invalidate_ownership_cache():
    return _bump_ownership_sync_version()


def _request_ownership_sender_id(payload=None):
    sender_id = ""
    if isinstance(payload, dict):
        sender_id = str(payload.pop("senderId", "") or "").strip()
    if not sender_id:
        sender_id = str(request.headers.get("X-Ownership-Sender-Id") or "").strip()
    return sender_id


def _backfill_ownership_master_sheet_urls():
    try:
        rows = OwnershipTrip.query.filter(
            db.or_(
                OwnershipTrip.master_sheet_url.is_(None),
                OwnershipTrip.master_sheet_url == "",
            ),
            OwnershipTrip.raw_sheet_data.isnot(None),
        ).all()
    except Exception:
        return

    changed = False
    for trip in rows:
        raw_data = trip.raw_sheet_data if isinstance(trip.raw_sheet_data, dict) else None
        if raw_data is None and isinstance(trip.raw_sheet_data, str):
            try:
                raw_data = json.loads(trip.raw_sheet_data)
            except Exception:
                raw_data = None
        if not isinstance(raw_data, dict):
            continue
        master_url = str(raw_data.get("masterSheetUrl") or "").strip()
        if master_url:
            trip.master_sheet_url = master_url
            changed = True
    if changed:
        db.session.commit()


def _backfill_ownership_next_reminder_due_dates():
    try:
        rows = OwnershipTrip.query.options(
            load_only(
                OwnershipTrip.id,
                OwnershipTrip.start_date,
                OwnershipTrip.end_date,
                OwnershipTrip.reminders_json,
                OwnershipTrip.next_reminder_due_date,
            )
        ).filter(
            OwnershipTrip.reminders_json.isnot(None),
        ).all()
    except Exception:
        return

    changed = False
    for trip in rows:
        next_due_date = _update_ownership_trip_next_reminder_due_date(trip)
        if trip.next_reminder_due_date != next_due_date:
            trip.next_reminder_due_date = next_due_date
            changed = True
    if changed:
        db.session.commit()


def _ownership_cache_key(kind, version=None):
    version = _ownership_cache_version() if version is None else version
    user_id = _ownership_user_id() or "anonymous"
    return f"ownership:{kind}:user:{user_id}:v:{version}"


_OWNERSHIP_TRIP_COLUMN_CACHE = {}


def _ownership_trip_has_column(column_name):
    cached = _OWNERSHIP_TRIP_COLUMN_CACHE.get(column_name)
    if cached is not None:
        return cached
    try:
        columns = {column["name"] for column in inspect(db.engine).get_columns("ownership_trip")}
        result = column_name in columns
    except Exception:
        result = False
    _OWNERSHIP_TRIP_COLUMN_CACHE[column_name] = result
    return result


def _drop_ownership_column_if_exists(column_name):
    try:
        columns = {column["name"] for column in inspect(db.engine).get_columns("ownership_trip")}
        if column_name not in columns:
            return False
        db.session.execute(text(f"ALTER TABLE ownership_trip DROP COLUMN {column_name}"))
        db.session.commit()
        _OWNERSHIP_TRIP_COLUMN_CACHE.pop(column_name, None)
        return True
    except Exception as exc:
        db.session.rollback()
        app.logger.warning("Could not drop obsolete ownership column %s: %s", column_name, exc)
        return False


def _drop_index_if_exists(index_name):
    try:
        db.session.execute(text(f"DROP INDEX IF EXISTS {index_name}"))
        db.session.commit()
        return True
    except Exception as exc:
        db.session.rollback()
        app.logger.warning("Could not drop obsolete index %s: %s", index_name, exc)
        return False


def _ownership_cache_upsert_trip(trip):
    cached, cache_key = _ownership_cache_get("trips")
    if cached is None:
        return
    trip_payload = trip.to_dict()
    cached_trips = cached.get("trips") if isinstance(cached, dict) else None
    if not isinstance(cached_trips, list):
        return
    for idx, cached_trip in enumerate(cached_trips):
        if cached_trip.get("id") == trip.id:
            cached_trips[idx] = trip_payload
            break
    else:
        cached_trips.insert(0, trip_payload)
    _ownership_cache_set(cache_key, cached)


def _ownership_cache_delete_trip(trip_id):
    cached, cache_key = _ownership_cache_get("trips")
    if cached is None:
        return
    cached_trips = cached.get("trips") if isinstance(cached, dict) else None
    if not isinstance(cached_trips, list):
        return
    cached["trips"] = [trip for trip in cached_trips if trip.get("id") != trip_id]
    _ownership_cache_set(cache_key, cached)


def _ownership_trips_query():
    return _ownership_query().options(
        load_only(
            OwnershipTrip.id,
            OwnershipTrip.created_at,
            OwnershipTrip.version,
            OwnershipTrip.user_id,
            OwnershipTrip.source_row,
            OwnershipTrip.guest_name,
            OwnershipTrip.pax,
            OwnershipTrip.destination,
            OwnershipTrip.start_date,
            OwnershipTrip.end_date,
            OwnershipTrip.proposal_status,
            OwnershipTrip.flights_status,
            OwnershipTrip.visa_status,
            OwnershipTrip.hotels_status,
            OwnershipTrip.sector_tickets_status,
            OwnershipTrip.sightseeing_status,
            OwnershipTrip.insurance_status,
            OwnershipTrip.traveling_status,
            OwnershipTrip.travefy_task_list_status,
            OwnershipTrip.trip_feedback_form_status,
            OwnershipTrip.owner,
            OwnershipTrip.master_sheet_url,
            OwnershipTrip.last_status_update_date,
            OwnershipTrip.latest_update,
            OwnershipTrip.present_work_assigned_to,
            OwnershipTrip.subtasks_json,
            OwnershipTrip.reminders_json,
            OwnershipTrip.archived,
        ),
        defer(OwnershipTrip.raw_sheet_data),
    )


def _ownership_trip_response(payload, cache_status, started_at, **timings):
    response = jsonify(payload)
    response.headers["X-Cache"] = cache_status
    response.headers["X-Cache-Backend"] = _dashboard_cache.backend_name
    response.headers["X-Trip-Count"] = str(len(payload.get("trips") or []))
    total_ms = (perf_counter() - started_at) * 1000
    timing_parts = [f"total;dur={total_ms:.1f}"]
    timing_parts.extend(f"{name};dur={duration:.1f}" for name, duration in timings.items())
    response.headers["Server-Timing"] = ", ".join(timing_parts)
    return response


def _prune_ownership_realtime_events(force=False):
    now_ts = time_module.time()
    last_prune = _ownership_event_prune_state.get("last_prune_at", 0.0)
    if not force and (now_ts - last_prune) < _OWNERSHIP_EVENT_PRUNE_INTERVAL_SECONDS:
        return 0

    cutoff = datetime.utcnow() - timedelta(seconds=_OWNERSHIP_EVENT_RETENTION_SECONDS)
    try:
        result = db.session.execute(
            text(
                "DELETE FROM ownership_realtime_event "
                "WHERE created_at < :cutoff"
            ),
            {"cutoff": cutoff},
        )
        deleted = int(getattr(result, "rowcount", 0) or 0)
        if deleted:
            db.session.commit()
        _ownership_event_prune_state["last_prune_at"] = now_ts
        return deleted
    except Exception:
        db.session.rollback()
        return 0


def _publish_ownership_event(action="refresh", bump_version=True, version=None, sender_id=None, **payload):
    if version is None:
        version = _invalidate_ownership_cache() if bump_version else _ownership_cache_version()
    event_payload = {
        "eventId": uuid.uuid4().hex,
        "channel": "ownership",
        "type": "ownership-event",
        "event": action,
        "version": version,
        "timestamp": datetime.utcnow().isoformat() + "Z",
        **payload,
    }
    if sender_id:
        event_payload["senderId"] = str(sender_id)
    try:
        db.session.add(OwnershipRealtimeEvent(
            event_id=event_payload["eventId"],
            channel="ownership",
            payload_json=json.dumps(event_payload),
        ))
        db.session.commit()
        _prune_ownership_realtime_events()
    except Exception:
        db.session.rollback()
    # Deliver via Redis pubsub when available (cross-worker), else in-process queue.
    # Never both — that causes double delivery.
    redis_client = getattr(_dashboard_cache, "_redis", None)
    delivered_via_redis = False
    if redis_client is not None:
        try:
            redis_client.publish(_dashboard_cache.namespaced(_OWNERSHIP_REDIS_CHANNEL), json.dumps(event_payload))
            delivered_via_redis = True
        except Exception:
            pass
    if not delivered_via_redis:
        with _ownership_streams_lock:
            listeners = list(_ownership_streams)
        for listener in listeners:
            try:
                listener.put_nowait(event_payload)
            except queue.Full:
                continue
    return event_payload


def _employee_color(name):
    palette = ["#8b5cf6", "#3b82f6", "#ec4899", "#14b8a6", "#f59e0b", "#10b981", "#ef4444", "#06b6d4"]
    total = sum(ord(ch) for ch in (name or ""))
    return palette[total % len(palette)]


def _cascade_employee_rename(old_name, new_name):
    """When an employee's name changes, update all references across trips and subtasks."""
    if not old_name or not new_name or old_name == new_name:
        return
    from sqlalchemy.orm.attributes import flag_modified

    # 1. Update owner field on trips
    db.session.execute(
        text("UPDATE ownership_trip SET owner = :new WHERE owner = :old"),
        {"new": new_name, "old": old_name}
    )

    # 2. Update present_work_assigned_to field on trips
    db.session.execute(
        text("UPDATE ownership_trip SET present_work_assigned_to = :new WHERE present_work_assigned_to = :old"),
        {"new": new_name, "old": old_name}
    )

    # 3. Update assignee inside subtasks_json on trips
    trips = OwnershipTrip.query.filter(
        OwnershipTrip.subtasks_json.cast(db.Text).contains(old_name)
    ).all()
    for trip in trips:
        subs = trip.subtasks_json
        if not isinstance(subs, dict):
            continue
        changed = False
        for group_name, items in subs.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and item.get("assignee") == old_name:
                    item["assignee"] = new_name
                    changed = True
        if changed:
            trip.subtasks_json = subs
            flag_modified(trip, "subtasks_json")

    # 4. Update assignee inside subtasks_json on employee profiles
    emps = OwnershipEmployee.query.filter(
        OwnershipEmployee.subtasks_json.cast(db.Text).contains(old_name)
    ).all()
    for emp in emps:
        subs = emp.subtasks_json
        if not isinstance(subs, dict):
            continue
        changed = False
        for group_name, items in subs.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and item.get("assignee") == old_name:
                    item["assignee"] = new_name
                    changed = True
        if changed:
            emp.subtasks_json = subs
            flag_modified(emp, "subtasks_json")


def _ensure_ownership_employees():
    existing = {
        (employee.name or "").strip().lower(): employee
        for employee in OwnershipEmployee.query.all()
        if employee.name and employee.name.strip()
    }
    names = [
        name for (name,) in db.session.query(OwnershipTrip.owner)
        .filter(OwnershipTrip.owner.isnot(None), OwnershipTrip.owner != "")
        .distinct()
        .all()
    ]
    changed = False
    for name in sorted(set(n.strip() for n in names if n and n.strip())):
        key = name.lower()
        employee = existing.get(key)
        if employee is None:
            db.session.add(OwnershipEmployee(name=name, color=_employee_color(name), is_active=True))
            changed = True
            continue
        if not employee.is_active:
            employee.is_active = True
            changed = True
        if not employee.color:
            employee.color = _employee_color(name)
            changed = True
    if changed:
        db.session.commit()


def _apply_trip_payload(trip, payload):
    for client_field, model_field in OWNERSHIP_TRIP_FIELDS.items():
        if client_field not in payload:
            continue
        value = payload.get(client_field)
        if model_field in OWNERSHIP_STATUS_FIELDS.values():
            value = _normalize_ownership_status(value)
        elif model_field in {"start_date", "end_date", "last_status_update_date"}:
            value = _parse_ownership_date(value)
        elif model_field == "pax":
            try:
                value = max(int(value or 1), 1)
            except (TypeError, ValueError):
                value = 1
        elif model_field == "owner":
            value = _normalize_owner(value)
        elif model_field == "archived":
            value = str(value).strip().lower() in ("true", "1", "yes") if value is not None else False
        elif value is not None:
            value = str(value).strip()
        if model_field == "master_sheet_url":
            raw_sheet_data = trip.raw_sheet_data if isinstance(trip.raw_sheet_data, dict) else {}
            raw_sheet_data["masterSheetUrl"] = value or ""
            trip.raw_sheet_data = raw_sheet_data
        setattr(trip, model_field, value)

    if "subtasks" in payload:
        _replace_ownership_subtasks(trip, payload.get("subtasks") or {})
    if "reminders" in payload:
        _replace_ownership_reminders(trip, payload.get("reminders") or [])
    elif "startDate" in payload or "endDate" in payload or "lastStatusUpdateDate" in payload:
        _update_ownership_trip_next_reminder_due_date(trip)
    return trip


def _ownership_safe_int(value, default=9999):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _commit_ownership_trip_with_retry(trip_id, payload, action="updated", delete=False):
    """
    Apply a trip patch against the latest row and retry once if another
    request committed first. This keeps overlapping field edits smooth.
    """
    trip = _ownership_query().filter(OwnershipTrip.id == trip_id).first()
    if not trip:
        return None, "not_found"

    _apply_trip_payload(trip, payload)
    if not delete:
        trip.version = (trip.version or 0) + 1
    try:
        if delete:
            deleted_trip = trip.to_dict()
            db.session.delete(trip)
            db.session.commit()
            return deleted_trip, None
        db.session.commit()
        return trip.to_dict(), None
    except StaleDataError:
        db.session.rollback()
        latest_trip = _ownership_query().filter(OwnershipTrip.id == trip_id).first()
        if not latest_trip:
            return None, "not_found"

        if delete:
            deleted_trip = latest_trip.to_dict()
            db.session.delete(latest_trip)
            try:
                db.session.commit()
                return deleted_trip, None
            except StaleDataError:
                db.session.rollback()
                return None, "conflict"

        _apply_trip_payload(latest_trip, payload)
        latest_trip.version = (latest_trip.version or 0) + 1
        try:
            db.session.commit()
            return latest_trip.to_dict(), None
        except StaleDataError:
            db.session.rollback()
            return None, "conflict"


def _replace_ownership_subtasks(trip, groups):
    normalized = deepcopy(OWNERSHIP_DEFAULT_SUBTASKS)
    if not isinstance(groups, dict):
        trip.subtasks_json = normalized
        return
    for group_name, items in groups.items():
        if not isinstance(items, list):
            continue
        normalized.setdefault(str(group_name), [])
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            text_value = str(item.get("text") or "").strip()
            if not text_value:
                continue
            due_date = _parse_ownership_date(item.get("dueDate"))
            normalized[str(group_name)].append({
                "id": str(item.get("id") or uuid.uuid4()),
                "text": text_value,
                "done": bool(item.get("done")),
                "assignee": _normalize_owner(item.get("assignee")),
                "dueDate": due_date.isoformat() if due_date else "",
                "priority": _ownership_safe_int(item.get("priority"), 9999),
                "createdAt": str(item.get("createdAt") or item.get("created_at") or "").strip(),
                "updatedAt": str(item.get("updatedAt") or item.get("updated_at") or "").strip(),
                "metadata": item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
            })
    trip.subtasks_json = normalized


def _replace_ownership_reminders(trip, reminders):
    normalized = []
    if not isinstance(reminders, list):
        trip.reminders_json = normalized
        trip.next_reminder_due_date = None
        return
    seen_days = set()
    for item in reminders:
        if not isinstance(item, dict):
            continue
        try:
            days = int(item.get("days") or 0)
        except (TypeError, ValueError):
            continue
        if days <= 0 or days in seen_days:
            continue
        seen_days.add(days)
        normalized_reminder = {
            "id": str(item.get("id") or uuid.uuid4()),
            "days": days,
            "label": str(item.get("label") or f"{days} days before").strip(),
        }
        for sent_field in ("emailSentFor", "emailSentAt"):
            sent_value = str(item.get(sent_field) or "").strip()
            if sent_value:
                normalized_reminder[sent_field] = sent_value
        normalized.append(normalized_reminder)
    trip.reminders_json = normalized
    _update_ownership_trip_next_reminder_due_date(trip)


def _sheet_row_to_trip_payload(ws, row):
    values = {col: ws.cell(row, col).value for col in range(1, 20)}
    return {
        "guestName": str(values.get(2) or "").strip(),
        "pax": values.get(3) or 1,
        "destination": str(values.get(4) or "").strip(),
        "startDate": _parse_ownership_date(values.get(5)),
        "proposalStatus": _normalize_ownership_status(values.get(6)),
        "flightsStatus": _normalize_ownership_status(values.get(7)),
        "visaStatus": _normalize_ownership_status(values.get(8)),
        "hotelsStatus": _normalize_ownership_status(values.get(9)),
        "sectorTicketsStatus": _normalize_ownership_status(values.get(10)),
        "sightseeingStatus": _normalize_ownership_status(values.get(11)),
        "insuranceStatus": _normalize_ownership_status(values.get(12)),
        "travelingStatus": _normalize_ownership_status(values.get(13)),
        "travefyTaskListStatus": _normalize_ownership_status(values.get(14)),
        "tripFeedbackFormStatus": _normalize_ownership_status(values.get(15)),
        "owner": _normalize_owner(values.get(16)),
        "lastStatusUpdateDate": _parse_ownership_date(values.get(17)),
        "latestUpdate": str(values.get(18) or "").strip(),
        "presentWorkAssignedTo": _normalize_owner(values.get(19)),
        "subtasks": deepcopy(OWNERSHIP_DEFAULT_SUBTASKS),
        "reminders": [],
        "_raw": {str(col): _ownership_json_safe(value) for col, value in values.items()},
    }


def seed_ownership_from_workbook(force=False):
    if not os.path.exists(OWNERSHIP_SHEET_PATH):
        return {"created": 0, "updated": 0, "skipped": 0, "reason": "workbook_missing"}
    if not force and OwnershipTrip.query.first():
        return {"created": 0, "updated": 0, "skipped": 0, "reason": "already_seeded"}

    try:
        import openpyxl
    except Exception as exc:
        app.logger.warning("openpyxl is required to import ownership workbook: %s", exc)
        return {"created": 0, "updated": 0, "skipped": 0, "reason": "openpyxl_missing"}

    wb = openpyxl.load_workbook(OWNERSHIP_SHEET_PATH, data_only=False)
    ws = wb.active
    created = updated = skipped = 0
    changed = False
    existing_trips = {
        trip.source_row: trip
        for trip in OwnershipTrip.query.filter_by(source="ownership_sheet").all()
        if trip.source_row is not None
    }
    for row in range(3, ws.max_row + 1):
        payload = _sheet_row_to_trip_payload(ws, row)
        if not payload["guestName"]:
            skipped += 1
            continue
        trip = existing_trips.get(row)
        raw_data = payload.pop("_raw", {})
        if trip is None:
            trip = OwnershipTrip(source="ownership_sheet", source_row=row, organization_id=session.get("organization_id"))
            existing_trips[row] = trip
            created += 1
            changed = True
        else:
            if not trip.organization_id:
                trip.organization_id = session.get("organization_id")
                changed = True
            next_snapshot = {
                "id": trip.id,
                "version": trip.version or 1,
                "guestName": payload["guestName"],
                "pax": payload["pax"],
                "destination": payload["destination"],
                "startDate": payload["startDate"].isoformat() if payload["startDate"] else "",
                "endDate": "",
                "proposalStatus": payload["proposalStatus"],
                "flightsStatus": payload["flightsStatus"],
                "visaStatus": payload["visaStatus"],
                "hotelsStatus": payload["hotelsStatus"],
                "sectorTicketsStatus": payload["sectorTicketsStatus"],
                "sightseeingStatus": payload["sightseeingStatus"],
                "insuranceStatus": payload["insuranceStatus"],
                "travelingStatus": payload["travelingStatus"],
                "travefyTaskListStatus": payload["travefyTaskListStatus"],
                "tripFeedbackFormStatus": payload["tripFeedbackFormStatus"],
                "owner": payload["owner"],
                "masterSheetUrl": trip.master_sheet_url or (trip.raw_sheet_data or {}).get("masterSheetUrl") or "",
                "lastStatusUpdateDate": payload["lastStatusUpdateDate"].isoformat() if payload["lastStatusUpdateDate"] else "",
                "latestUpdate": payload["latestUpdate"],
                "presentWorkAssignedTo": payload["presentWorkAssignedTo"],
                "subtasks": payload["subtasks"],
                "reminders": payload["reminders"],
            }
            if trip.to_dict() == next_snapshot:
                skipped += 1
                continue
            updated += 1
            changed = True
        _apply_trip_payload(trip, payload)
        trip.raw_sheet_data = raw_data
        db.session.add(trip)
    db.session.commit()
    if changed:
        version = _invalidate_ownership_cache()
        _publish_ownership_event("sheet_imported", version=version)
    return {"created": created, "updated": updated, "skipped": skipped}


@app.route("/api/ownership/trips", methods=["GET"])
def get_ownership_trips():
    started_at = perf_counter()
    try:
        limit = max(int(request.args.get("limit", 0) or 0), 0)
    except (TypeError, ValueError):
        limit = 0
    try:
        offset = max(int(request.args.get("offset", 0) or 0), 0)
    except (TypeError, ValueError):
        offset = 0

    cache_kind = "trips" if not limit and not offset else f"trips:{limit}:{offset}"
    cached, cache_key = _ownership_cache_get(cache_kind)
    cached_trips = cached.get("trips") if isinstance(cached, dict) else None
    cache_has_versions = isinstance(cached_trips, list) and all(isinstance(trip, dict) and "version" in trip for trip in cached_trips)
    if cached is not None and cache_has_versions:
        return _ownership_trip_response(cached, "HIT", started_at)
    query_started_at = perf_counter()
    base_query = _ownership_trips_query().order_by(
        OwnershipTrip.start_date.desc().nullslast(),
        OwnershipTrip.source_row.asc().nullslast(),
        OwnershipTrip.created_at.desc(),
    )
    total_count = base_query.count()
    trips_query = base_query.offset(offset)
    if limit:
        trips_query = trips_query.limit(limit)
    trips = trips_query.all()
    query_ms = (perf_counter() - query_started_at) * 1000
    serialize_started_at = perf_counter()
    payload = {
        "trips": [trip.to_dict() for trip in trips],
        "cacheVersion": _ownership_cache_version(),
        "totalCount": total_count,
        "offset": offset,
        "returnedCount": len(trips),
        "hasMore": bool(limit and (offset + len(trips)) < total_count),
    }
    if limit:
        payload["limit"] = limit
    serialize_ms = (perf_counter() - serialize_started_at) * 1000
    cache_started_at = perf_counter()
    _ownership_cache_set(cache_key, payload)
    cache_ms = (perf_counter() - cache_started_at) * 1000
    return _ownership_trip_response(
        payload,
        "MISS",
        started_at,
        db=query_ms,
        serialize=serialize_ms,
        cache_write=cache_ms,
    )


@app.route("/api/ownership/trips/import-sheet", methods=["POST"])
def import_ownership_sheet():
    result = seed_ownership_from_workbook(force=True)
    return jsonify({"success": True, "result": result})


@app.route("/api/ownership/trips", methods=["POST"])
def create_ownership_trip():
    payload = request.get_json(force=True) or {}
    sender_id = _request_ownership_sender_id(payload)
    if not str(payload.get("guestName") or "").strip():
        return jsonify({"error": "Guest / trip name is required"}), 400
    trip = OwnershipTrip(user_id=_ownership_user_id(), organization_id=session.get("organization_id"))
    _apply_trip_payload(trip, payload)
    db.session.add(trip)
    db.session.commit()
    version = _invalidate_ownership_cache()
    trip_payload = trip.to_dict()
    _publish_ownership_event("trip_created", version=version, sender_id=sender_id, tripId=trip.id, trip=trip_payload)
    return jsonify({"trip": trip.to_dict(), "cacheVersion": version}), 201


@app.route("/api/ownership/trips/<trip_id>", methods=["PATCH", "PUT"])
def update_ownership_trip(trip_id):
    payload = request.get_json(force=True) or {}
    sender_id = _request_ownership_sender_id(payload)
    trip_payload, status = _commit_ownership_trip_with_retry(trip_id, payload)
    if status == "not_found":
        return jsonify({"error": "Trip not found"}), 404
    if status == "conflict":
        latest_trip = _ownership_query().filter(OwnershipTrip.id == trip_id).first()
        return jsonify({
            "error": "This trip was updated in another window. Refresh and try again.",
            "trip": latest_trip.to_dict() if latest_trip else None,
            "cacheVersion": _ownership_cache_version(),
        }), 409
    version = _invalidate_ownership_cache()
    _publish_ownership_event("trip_updated", version=version, sender_id=sender_id, tripId=trip_id, trip=trip_payload)
    return jsonify({"trip": trip_payload, "cacheVersion": version})


@app.route("/api/ownership/trips/<trip_id>", methods=["DELETE"])
def delete_ownership_trip(trip_id):
    payload = request.get_json(silent=True) or {}
    sender_id = _request_ownership_sender_id(payload)
    deleted_trip, status = _commit_ownership_trip_with_retry(trip_id, payload, delete=True)
    if status == "not_found":
        return jsonify({"error": "Trip not found"}), 404
    if status == "conflict":
        latest_trip = _ownership_query().filter(OwnershipTrip.id == trip_id).first()
        return jsonify({
            "error": "This trip was updated in another window. Refresh and try again.",
            "trip": latest_trip.to_dict() if latest_trip else None,
            "cacheVersion": _ownership_cache_version(),
        }), 409
    version = _invalidate_ownership_cache()
    _publish_ownership_event("trip_deleted", version=version, sender_id=sender_id, tripId=trip_id, trip=deleted_trip)
    return jsonify({"success": True, "cacheVersion": version})


@app.route("/api/ownership/templates", methods=["GET"])
def get_ownership_templates():
    user_id = _ownership_user_id()
    try:
        limit = max(int(request.args.get("limit", 0) or 0), 0)
    except (TypeError, ValueError):
        limit = 0
    try:
        offset = max(int(request.args.get("offset", 0) or 0), 0)
    except (TypeError, ValueError):
        offset = 0
    cached, cache_key = _ownership_cache_get(f"templates:{user_id or 'global'}:{limit}:{offset}")
    if cached is not None:
        response = jsonify(cached)
        response.headers["X-Cache"] = "HIT"
        response.headers["X-Cache-Backend"] = _dashboard_cache.backend_name
        return response
    query = OwnershipTaskTemplate.query
    if user_id:
        query = query.filter(db.or_(OwnershipTaskTemplate.user_id == user_id, OwnershipTaskTemplate.user_id.is_(None)))
    base_query = query.order_by(OwnershipTaskTemplate.name.asc())
    total_count = base_query.count()
    templates_query = base_query.offset(offset)
    if limit:
        templates_query = templates_query.limit(limit)
    templates = templates_query.all()
    payload = {
        "templates": [template.to_dict() for template in templates],
        "cacheVersion": _ownership_cache_version(),
        "totalCount": total_count,
        "offset": offset,
        "returnedCount": len(templates),
        "hasMore": bool(limit and (offset + len(templates)) < total_count),
    }
    if limit:
        payload["limit"] = limit
    _ownership_cache_set(cache_key, payload)
    response = jsonify(payload)
    response.headers["X-Cache"] = "MISS"
    response.headers["X-Cache-Backend"] = _dashboard_cache.backend_name
    return response


@app.route("/api/ownership/templates", methods=["POST"])
def create_ownership_template():
    payload = request.get_json(force=True) or {}
    sender_id = _request_ownership_sender_id(payload)
    task_group = str(payload.get("taskGroup") or "").strip()
    tasks = payload.get("tasks") or []
    generated_name = f"{task_group or 'category'}-{uuid.uuid4().hex[:8]}"
    name = str(payload.get("name") or "").strip() or generated_name
    template = OwnershipTaskTemplate(
        user_id=_ownership_user_id(),
        name=name,
        task_group=task_group,
        reminder_days=payload.get("reminderDays") or None,
    )
    for idx, text_value in enumerate(tasks):
        if isinstance(text_value, dict):
            task_text = str(text_value.get("text") or "").strip()
            task_reminder_days = text_value.get("reminderDays") or None
        else:
            task_text = str(text_value or "").strip()
            task_reminder_days = None
        if task_text:
            template.tasks.append(
                OwnershipTaskTemplateItem(
                    row_order=idx,
                    text=task_text,
                    reminder_days=task_reminder_days,
                )
            )
    db.session.add(template)
    db.session.commit()
    version = _invalidate_ownership_cache()
    template_payload = template.to_dict()
    _publish_ownership_event("template_created", version=version, sender_id=sender_id, templateId=template.id, template=template_payload)
    return jsonify({"template": template_payload, "cacheVersion": version}), 201


@app.route("/api/ownership/templates/<template_id>", methods=["DELETE"])
def delete_ownership_template(template_id):
    user_id = _ownership_user_id()
    query = OwnershipTaskTemplate.query.filter_by(id=template_id)
    if user_id:
        query = query.filter(db.or_(OwnershipTaskTemplate.user_id == user_id, OwnershipTaskTemplate.user_id.is_(None)))
    template = query.first()
    if not template:
        return jsonify({"error": "Template not found"}), 404
    deleted_template = template.to_dict()
    db.session.delete(template)
    db.session.commit()
    version = _invalidate_ownership_cache()
    _publish_ownership_event("template_deleted", version=version, sender_id=_request_ownership_sender_id(), templateId=template_id, template=deleted_template)
    return jsonify({"success": True, "cacheVersion": version})


@app.route("/api/ownership/employees", methods=["GET"])
def get_ownership_employees():
    _ensure_ownership_employees()
    try:
        limit = max(int(request.args.get("limit", 0) or 0), 0)
    except (TypeError, ValueError):
        limit = 0
    try:
        offset = max(int(request.args.get("offset", 0) or 0), 0)
    except (TypeError, ValueError):
        offset = 0
    cached, cache_key = _ownership_cache_get(f"employees:{limit}:{offset}")
    if cached is not None:
        response = jsonify(cached)
        response.headers["X-Cache"] = "HIT"
        response.headers["X-Cache-Backend"] = _dashboard_cache.backend_name
        return response
    scope = get_org_scope()
    base_query = OwnershipEmployee.query.filter_by(is_active=True, **scope)

    if session.get('role') == 'AGENCY_EMPLOYEE':
        # Restrict to their own profile
        from models import User
        user = User.query.get(session.get('user_id'))
        if user:
            conditions = [OwnershipEmployee.user_id == user.id]
            if user.email:
                conditions.append(db.func.lower(OwnershipEmployee.email) == user.email.lower())
            base_query = base_query.filter(db.or_(*conditions))
        else:
            base_query = base_query.filter(OwnershipEmployee.id == 'non-existent')

    base_query = base_query.order_by(OwnershipEmployee.name.asc())
    total_count = base_query.count()
    employees_query = base_query.offset(offset)
    if limit:
        employees_query = employees_query.limit(limit)
    employees = employees_query.all()
    payload = {
        "employees": [employee.to_dict() for employee in employees],
        "cacheVersion": _ownership_cache_version(),
        "totalCount": total_count,
        "offset": offset,
        "returnedCount": len(employees),
        "hasMore": bool(limit and (offset + len(employees)) < total_count),
    }
    if limit:
        payload["limit"] = limit
    _ownership_cache_set(cache_key, payload)
    response = jsonify(payload)
    response.headers["X-Cache"] = "MISS"
    response.headers["X-Cache-Backend"] = _dashboard_cache.backend_name
    return response


def _ownership_cache_upsert_employee(employee):
    cached, cache_key = _ownership_cache_get("employees")
    if cached is None:
        return
    cached_employees = cached.get("employees") if isinstance(cached, dict) else None
    if not isinstance(cached_employees, list):
        return
    employee_payload = employee.to_dict()
    for idx, cached_employee in enumerate(cached_employees):
        if cached_employee.get("id") == employee.id:
            cached_employees[idx] = employee_payload
            break
    else:
        cached_employees.append(employee_payload)
        cached_employees.sort(key=lambda item: (item.get("name") or "").lower())
    _ownership_cache_set(cache_key, cached)


def _ownership_cache_delete_employee(employee_id):
    cached, cache_key = _ownership_cache_get("employees")
    if cached is None:
        return
    cached_employees = cached.get("employees") if isinstance(cached, dict) else None
    if not isinstance(cached_employees, list):
        return
    cached["employees"] = [employee for employee in cached_employees if employee.get("id") != employee_id]
    _ownership_cache_set(cache_key, cached)


@app.route("/api/ownership/employees", methods=["POST"])
def create_ownership_employee():
    payload = request.get_json(force=True) or {}
    sender_id = _request_ownership_sender_id(payload)
    name = str(payload.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Employee name is required"}), 400
    scope = get_org_scope()
    employee = OwnershipEmployee.query.filter(db.func.lower(OwnershipEmployee.name) == name.lower()).filter_by(**scope).first()
    
    email = str(payload.get("email") or "").strip()

    if employee:
        employee.is_active = True
        employee.color = str(payload.get("color") or employee.color or _employee_color(name)).strip()
        if email:
            employee.email = email
    else:
        employee = OwnershipEmployee(
            name=name,
            color=str(payload.get("color") or _employee_color(name)).strip(),
            is_active=True,
            email=email or None,
            organization_id=session.get('organization_id') if session.get('role') != 'PLATFORM_SUPER_ADMIN' else None
        )
        db.session.add(employee)

    db.session.flush() # flush to get employee.id if needed
    
    db.session.commit()
    version = _invalidate_ownership_cache()
    employee_payload = employee.to_dict()
    _publish_ownership_event("employee_saved", version=version, sender_id=sender_id, employeeId=employee.id, employee=employee_payload)
    return jsonify({"employee": employee_payload, "cacheVersion": version}), 201
@app.route("/api/ownership/employees/<employee_id>", methods=["PATCH", "DELETE"])
def update_ownership_employee(employee_id):
    if request.method == "DELETE":
        employee = OwnershipEmployee.query.get(employee_id)
        if not employee:
            return jsonify({"error": "Employee not found"}), 404
        if session.get('role') != 'PLATFORM_SUPER_ADMIN' and employee.organization_id != session.get('organization_id'):
            return jsonify({"error": "Access denied"}), 403
        deleted_employee = employee.to_dict()
        employee.is_active = False
        
        # Also revoke workspace login access
        if employee.user_id:
            import models_rbac
            models_rbac.Membership.query.filter_by(
                user_id=employee.user_id, 
                organization_id=employee.organization_id
            ).delete()
            employee.user_id = None
            
        db.session.commit()
        version = _invalidate_ownership_cache()
        _ownership_cache_delete_employee(employee_id)
        _publish_ownership_event("employee_deleted", version=version, sender_id=_request_ownership_sender_id(), employeeId=employee_id, employee=deleted_employee)
        return jsonify({"success": True, "cacheVersion": version})

    payload = request.get_json(force=True) or {}
    sender_id = _request_ownership_sender_id(payload)
    employee = OwnershipEmployee.query.get(employee_id)
    if not employee:
        return jsonify({"error": "Employee not found"}), 404
    if session.get('role') != 'PLATFORM_SUPER_ADMIN' and employee.organization_id != session.get('organization_id'):
        return jsonify({"error": "Access denied"}), 403
    if "subtasks" in payload:
        employee.subtasks_json = payload["subtasks"]
    if "name" in payload:
        new_name = str(payload.get("name") or "").strip()
        old_name = employee.name
        if new_name and new_name != old_name:
            _cascade_employee_rename(old_name, new_name)
        employee.name = new_name
    if "color" in payload:
        employee.color = str(payload.get("color") or "").strip()
    if "domain" in payload:
        employee.domain = str(payload.get("domain") or "").strip()
    if "customLabels" in payload:
        employee.custom_labels_json = payload["customLabels"]
    if "isActive" in payload:
        employee.is_active = bool(payload["isActive"])
        
    email = str(payload.get("email") or "").strip()
    if "email" in payload:
        employee.email = email or None

    db.session.commit()
    version = _invalidate_ownership_cache()
    employee_payload = employee.to_dict()
    _publish_ownership_event("employee_saved", version=version, sender_id=sender_id, employeeId=employee.id, employee=employee_payload)
    return jsonify({"employee": employee_payload, "cacheVersion": version})





# SSE /api/ownership/stream endpoint removed — all clients use WebSocket via SharedWorker now.


@app.route("/api/ownership/sync-state", methods=["GET"])
def get_ownership_sync_state():
    state = _ownership_sync_state_row()
    return jsonify({
        "syncVersion": state.version or 1,
        "updatedAt": state.updated_at.isoformat() if state.updated_at else "",
    })


def _send_realtime_ws_json(ws, payload):
    try:
        ws.send(json.dumps(payload))
        return True
    except Exception:
        return False


def _deliver_pending_ownership_events(ws, last_event_db_id, should_deliver):
    try:
        pending_events = (
            OwnershipRealtimeEvent.query
            .filter(OwnershipRealtimeEvent.id > int(last_event_db_id or 0))
            .order_by(OwnershipRealtimeEvent.id.asc())
            .limit(100)
            .all()
        )
    except Exception:
        db.session.rollback()
        return last_event_db_id

    next_last_id = last_event_db_id
    for row in pending_events:
        next_last_id = row.id
        event_payload = row.to_payload()
        if not event_payload:
            continue
        if should_deliver(event_payload) and not _send_realtime_ws_json(ws, event_payload):
            break
    return next_last_id


def _resolve_ownership_event_cursor(last_event_id):
    event_id = str(last_event_id or "").strip()
    if not event_id:
        return 0
    try:
        event_row = OwnershipRealtimeEvent.query.filter_by(event_id=event_id).with_entities(OwnershipRealtimeEvent.id).first()
        return int(event_row[0]) if event_row and event_row[0] else 0
    except Exception:
        db.session.rollback()
        return 0


@app.route("/api/realtime/ws", websocket=True)
def realtime_ws():
    if WebSocketServer is None:
        return "", 503

    ws = WebSocketServer.accept(request.environ, ping_interval=25)
    if "user_id" not in session:
        try:
            ws.close(1008, "unauthorized")
        except Exception:
            pass
        return ""

    user_id = session["user_id"]
    last_event_id = (request.args.get("last_event_id") or "").strip()
    last_event_db_id = _resolve_ownership_event_cursor(last_event_id)
    listener = queue.Queue(maxsize=64)
    with _ownership_streams_lock:
        _ownership_streams.add(listener)
    with _ticket_dashboard_streams_lock:
        _ticket_dashboard_streams.setdefault(user_id, []).append(listener)

    redis_client = getattr(_dashboard_cache, "_redis", None)
    ownership_pubsub = None
    ticket_pubsub = None
    use_redis = False
    if redis_client is not None:
        try:
            ownership_pubsub = redis_client.pubsub(ignore_subscribe_messages=True)
            ownership_pubsub.subscribe(_dashboard_cache.namespaced(_OWNERSHIP_REDIS_CHANNEL))
            use_redis = True
        except Exception:
            ownership_pubsub = None
        try:
            ticket_pubsub = redis_client.pubsub(ignore_subscribe_messages=True)
            ticket_pubsub.subscribe(_ticket_dashboard_realtime_channel(user_id))
        except Exception:
            ticket_pubsub = None

    cleanup_state = {"done": False}
    ws_alive = {"value": True}  # mutable flag for receive thread

    def cleanup_ws():
        if cleanup_state["done"]:
            return
        cleanup_state["done"] = True
        ws_alive["value"] = False
        with _ownership_streams_lock:
            _ownership_streams.discard(listener)
        with _ticket_dashboard_streams_lock:
            listeners = _ticket_dashboard_streams.get(user_id) or []
            if listener in listeners:
                listeners.remove(listener)
            if not listeners and user_id in _ticket_dashboard_streams:
                _ticket_dashboard_streams.pop(user_id, None)
        for pubsub in (ownership_pubsub, ticket_pubsub):
            if pubsub is None:
                continue
            try:
                pubsub.close()
            except Exception:
                pass
        try:
            ws.close()
        except Exception:
            pass

    # Background thread to read incoming messages and detect disconnects.
    def _ws_receive_loop():
        while ws_alive["value"]:
            try:
                raw = ws.receive(timeout=5)
                if raw is None:
                    # Timeout reached, continue looping
                    continue
                # Handle client heartbeat messages (keep-alive)
                if isinstance(raw, str):
                    try:
                        msg = json.loads(raw)
                        # Client sends {"type": "heartbeat"} — just absorb it.
                    except Exception:
                        pass
            except WebSocketConnectionClosed:
                ws_alive["value"] = False
                break
            except Exception:
                # Timeout or other error — keep looping
                pass

    receive_thread = threading.Thread(target=_ws_receive_loop, daemon=True)
    receive_thread.start()

    recent_event_ids = OrderedDict()

    # Initialize last_event_db_id to the max event ID to prevent massive historic egress
    try:
        if last_event_db_id == 0:
            max_id = db.session.query(db.func.max(OwnershipRealtimeEvent.id)).scalar()
            last_event_db_id = int(max_id or 0)
    except Exception:
        db.session.rollback()
        last_event_db_id = 0

    def should_deliver(event_payload):
        """Deduplicate by eventId to prevent double delivery from queue + pubsub."""
        if not isinstance(event_payload, dict):
            return True
        event_id = event_payload.get("eventId")
        if event_id is None:
            return True
        if event_id in recent_event_ids:
            return False
        recent_event_ids[event_id] = True
        while len(recent_event_ids) > 128:
            recent_event_ids.popitem(last=False)
        return True

    try:
        if last_event_db_id:
            last_event_db_id = _deliver_pending_ownership_events(
                ws,
                last_event_db_id,
                lambda event_payload: event_payload.get("channel") == "ownership",
            )
        _send_realtime_ws_json(ws, {
            "channel": "ownership",
            "type": "ownership-event",
            "event": "ready",
            "version": _ownership_cache_version(),
            "lastEventId": last_event_id or None,
            "timestamp": datetime.utcnow().isoformat() + "Z",
        })
        _send_realtime_ws_json(ws, {
            "channel": "tickets",
            "type": "tickets-event",
            "payload": {
                "event": "connected",
                "timestamp": datetime.utcnow().isoformat() + "Z",
                "notifications": _ticket_notifications_payload(user_id),
            },
        })

        last_ping = datetime.utcnow()
        while ws_alive["value"]:
            delivered = False

            try:
                # 1. Block on the local in-memory listener queue.
                # If Redis is disabled, events arrive here.
                # We use a short timeout so we can still poll Redis pubsub.
                event_payload = listener.get(timeout=0.5)
                if should_deliver(event_payload):
                    if not _send_realtime_ws_json(ws, event_payload):
                        break
                    delivered = True
            except queue.Empty:
                pass

            # 2. Fallback DB polling (only if Redis is disabled)
            if not use_redis and not delivered:
                try:
                    last_event_db_id = _deliver_pending_ownership_events(ws, last_event_db_id, should_deliver)
                except Exception:
                    pass

            # 3. Redis pubsub for ownership events
            if ownership_pubsub is not None:
                try:
                    message = ownership_pubsub.get_message(ignore_subscribe_messages=True, timeout=0.01)
                    if message and message.get("data"):
                        event_payload = message["data"]
                        if isinstance(event_payload, str):
                            try:
                                event_payload = json.loads(event_payload)
                            except Exception:
                                event_payload = None
                        if event_payload and should_deliver(event_payload):
                            if not _send_realtime_ws_json(ws, event_payload):
                                break
                            delivered = True
                except Exception:
                    break

            # 4. Redis pubsub for ticket events
            if ticket_pubsub is not None:
                try:
                    message = ticket_pubsub.get_message(ignore_subscribe_messages=True, timeout=0.01)
                    if message and message.get("data"):
                        event_payload = message["data"]
                        if isinstance(event_payload, str):
                            try:
                                event_payload = json.loads(event_payload)
                            except Exception:
                                event_payload = None
                        if event_payload and should_deliver(event_payload):
                            if not _send_realtime_ws_json(ws, event_payload):
                                break
                            delivered = True
                except Exception:
                    break

            # 5. Heartbeat ping to client
            if not delivered and (datetime.utcnow() - last_ping).total_seconds() >= 25:
                last_ping = datetime.utcnow()
                if not _send_realtime_ws_json(ws, {
                    "channel": "system",
                    "type": "ping",
                    "version": _ownership_cache_version(),
                    "timestamp": last_ping.isoformat() + "Z",
                }):
                    break
    except WebSocketConnectionClosed:
        pass
    finally:
        cleanup_ws()

    return ""


# ==================== DATABASE INITIALIZATION ====================

def init_db():
    """Initialize the database"""
    with app.app_context():
        ensure_schema_compatibility()
        # Also initialize v2 tables
        from extensions_v2 import init_db as init_db_v2
        init_db_v2()
        print("Database initialized successfully!")


with app.app_context():
    ensure_schema_compatibility()
    try:
        _ownership_sync_state_row()
        db.session.commit()
    except Exception:
        db.session.rollback()
    upgrade_v2_itinerary_json_columns()

def apply_global_db_retry(app_instance):
    """Wraps all view functions to automatically retry on transient database OperationalError."""
    from sqlalchemy.exc import OperationalError
    from functools import wraps

    def retry_db(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                return f(*args, **kwargs)
            try:
                return f(*args, **kwargs)
            except OperationalError:
                app_instance.logger.warning("Caught OperationalError, attempting a single retry with rollback.")
                db.session.rollback()
                try:
                    from extensions_v2 import db_session
                    db_session.rollback()
                except Exception:
                    pass
                return f(*args, **kwargs)
        return decorated

    for endpoint, view_func in app_instance.view_functions.items():
        if endpoint != "static":
            app_instance.view_functions[endpoint] = retry_db(view_func)

apply_global_db_retry(app)

@app.route('/organizations')
@login_required
@role_required('PLATFORM_SUPER_ADMIN')
def organizations_page():
    return render_template('organizations.html')

@app.route('/workspace/settings')
@login_required
@role_required('AGENCY_ADMIN', 'CLIENT_ADMIN')
def workspace_settings_page():
    return render_template('workspace_settings.html')

if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=5000, debug=True)

