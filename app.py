import hashlib
import hmac
import io
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, UnidentifiedImageError

# Prevent decompression bomb DoS
Image.MAX_IMAGE_PIXELS = 25_000_000

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "santa.db"

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
USE_POSTGRES = bool(DATABASE_URL)

COMMUNITY_NAME = os.getenv("COMMUNITY_NAME", "6055 чат")
INVITE_CODE = os.getenv("INVITE_CODE", "").strip()
DEFAULT_REVEAL_AT = os.getenv("REVEAL_AT", "2026-12-31T21:00:00Z")  # 00:00 MSK
MAX_IMAGE_MB = int(os.getenv("MAX_IMAGE_MB", "5"))
MAX_IMAGE_BYTES = MAX_IMAGE_MB * 1024 * 1024
ALLOWED_IMAGE_FORMATS = {
    "PNG": (".png", "image/png"),
    "JPEG": (".jpg", "image/jpeg"),
    "WEBP": (".webp", "image/webp"),
    "GIF": (".gif", "image/gif"),
}
SAFE_FILENAME_RE = re.compile(r"^[a-f0-9]{32}\.(png|jpg|webp|gif)$")

if not USE_POSTGRES:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def load_or_create_admin_key() -> str:
    env_key = os.getenv("ADMIN_KEY", "").strip()
    if env_key:
        return env_key
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    key_file = DATA_DIR / ".admin_key"
    if key_file.exists():
        saved = key_file.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    generated = secrets.token_urlsafe(24)
    key_file.write_text(generated, encoding="utf-8")
    return generated


ADMIN_KEY = load_or_create_admin_key()
ADMIN_CSRF_TOKEN = hmac.new(
    ADMIN_KEY.encode("utf-8"), b"santa-admin-csrf-v1", hashlib.sha256
).hexdigest()

app = FastAPI(
    title=f"Тайный Санта — {COMMUNITY_NAME}",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")

# In-memory rate limiters: ip -> list of timestamps
_submit_hits: dict[str, list[float]] = defaultdict(list)
_bad_code_hits: dict[str, list[float]] = defaultdict(list)
_bad_admin_hits: dict[str, list[float]] = defaultdict(list)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _prune_bucket(bucket: dict[str, list[float]], now: float, window_sec: int) -> None:
    if len(bucket) > 2000:
        stale = [k for k, ts in bucket.items() if not ts or now - ts[-1] >= window_sec]
        for k in stale:
            del bucket[k]


def is_rate_limited(bucket: dict[str, list[float]], key: str, limit: int, window_sec: int) -> bool:
    """Return True if limit is already exceeded (without recording a new hit)."""
    now = time.time()
    recent = [t for t in bucket.get(key, []) if now - t < window_sec]
    if recent:
        bucket[key] = recent
    elif key in bucket:
        del bucket[key]
    return len(recent) >= limit


def check_rate_limit(bucket: dict[str, list[float]], key: str, limit: int, window_sec: int) -> bool:
    """Record a hit and return True if allowed, False if limit exceeded."""
    now = time.time()
    _prune_bucket(bucket, now, window_sec)
    recent = [t for t in bucket[key] if now - t < window_sec]
    bucket[key] = recent
    if len(recent) >= limit:
        return False
    recent.append(now)
    return True


def get_client_ip(request: Request) -> str:
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        return cf_ip.strip()
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "")
    return request.url.scheme == "https" or proto.split(",")[0].strip().lower() == "https"


class DBWrapper:
    """Unified thin wrapper over sqlite3 and psycopg2 connections."""

    def __init__(self, conn: Any, is_pg: bool):
        self.conn = conn
        self.is_pg = is_pg

    def _adapt(self, sql: str) -> str:
        if self.is_pg:
            return sql.replace("?", "%s")
        return sql

    def execute(self, sql: str, params: tuple = ()) -> Any:
        adapted = self._adapt(sql)
        if self.is_pg:
            cur = self.conn.cursor()
            cur.execute(adapted, params)
            return cur
        return self.conn.execute(adapted, params)

    def fetchone(self, sql: str, params: tuple = ()) -> Optional[dict[str, Any]]:
        cur = self.execute(sql, params)
        row = cur.fetchone()
        if row is None:
            return None
        if self.is_pg:
            cols = [d[0] for d in cur.description]
            return dict(zip(cols, row))
        return dict(row)

    def fetchall(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        cur = self.execute(sql, params)
        rows = cur.fetchall()
        if self.is_pg:
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in rows]
        return [dict(r) for r in rows]


@contextmanager
def get_db():
    if USE_POSTGRES:
        import psycopg2

        conn = psycopg2.connect(DATABASE_URL)
        conn.autocommit = True
        try:
            yield DBWrapper(conn, is_pg=True)
        finally:
            conn.close()
    else:
        conn = sqlite3.connect(DB_PATH, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            yield DBWrapper(conn, is_pg=False)
        finally:
            conn.close()


def init_db() -> None:
    with get_db() as db:
        if USE_POSTGRES:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS cards (
                    id SERIAL PRIMARY KEY,
                    token TEXT UNIQUE NOT NULL,
                    author_name TEXT NOT NULL,
                    message TEXT NOT NULL,
                    image_filename TEXT,
                    image_mime TEXT,
                    image_data BYTEA,
                    assigned_card_id INTEGER REFERENCES cards(id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            db.execute(
                "INSERT INTO settings (key, value) VALUES ('is_shuffled', '0') ON CONFLICT (key) DO NOTHING;"
            )
            db.execute(
                "INSERT INTO settings (key, value) VALUES ('force_reveal', '0') ON CONFLICT (key) DO NOTHING;"
            )
            db.execute(
                "INSERT INTO settings (key, value) VALUES ('reveal_at', ?) ON CONFLICT (key) DO NOTHING;",
                (DEFAULT_REVEAL_AT,),
            )
        else:
            db.execute("PRAGMA journal_mode=WAL;")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS cards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token TEXT UNIQUE NOT NULL,
                    author_name TEXT NOT NULL,
                    message TEXT NOT NULL,
                    image_filename TEXT,
                    image_mime TEXT,
                    image_data BLOB,
                    assigned_card_id INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(assigned_card_id) REFERENCES cards(id)
                );
                """
            )
            # Lightweight migration for existing SQLite DBs created before image_data was added
            cols = {r["name"] for r in db.fetchall("PRAGMA table_info(cards);")}
            if "image_mime" not in cols:
                db.execute("ALTER TABLE cards ADD COLUMN image_mime TEXT;")
            if "image_data" not in cols:
                db.execute("ALTER TABLE cards ADD COLUMN image_data BLOB;")

            db.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            db.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('is_shuffled', '0');"
            )
            db.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('force_reveal', '0');"
            )
            db.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('reveal_at', ?);",
                (DEFAULT_REVEAL_AT,),
            )


init_db()


def parse_iso_utc(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_settings(db: DBWrapper) -> dict[str, str]:
    rows = db.fetchall("SELECT key, value FROM settings;")
    return {r["key"]: r["value"] for r in rows}


def upsert_setting(db: DBWrapper, key: str, value: str) -> None:
    if db.is_pg:
        db.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;
            """,
            (key, value),
        )
    else:
        db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?);",
            (key, value),
        )


def is_reveal_open(db: DBWrapper) -> tuple[bool, bool, str]:
    settings = get_settings(db)
    is_shuffled = settings.get("is_shuffled", "0") == "1"
    force_reveal = settings.get("force_reveal", "0") == "1"
    reveal_at_str = settings.get("reveal_at", DEFAULT_REVEAL_AT)
    now_utc = datetime.now(timezone.utc)
    try:
        reveal_dt = parse_iso_utc(reveal_at_str)
        time_reached = now_utc >= reveal_dt
    except ValueError:
        time_reached = False
    return (force_reveal or time_reached), is_shuffled, reveal_at_str


def perform_derangement_shuffle(db: DBWrapper, force: bool = False) -> tuple[bool, str]:
    """
    Atomically assigns each card to a distinct random card (no fixed points).
    Uses cyclic shift on shuffled IDs -> single cycle derangement.
    """
    if db.is_pg:
        db.conn.autocommit = False
        db.execute("BEGIN;")
        db.execute("LOCK TABLE cards, settings IN EXCLUSIVE MODE;")
    else:
        db.execute("BEGIN IMMEDIATE;")

    try:
        settings = get_settings(db)
        if settings.get("is_shuffled") == "1" and not force:
            db.execute("COMMIT;")
            return True, "already_shuffled"

        rows = db.fetchall("SELECT id FROM cards ORDER BY id ASC;")
        ids = [r["id"] for r in rows]
        n = len(ids)
        if n < 2:
            db.execute("COMMIT;")
            return False, "need_at_least_two_cards"

        rng = secrets.SystemRandom()
        shuffled = ids[:]
        rng.shuffle(shuffled)
        # Cyclic shift on shuffled list guarantees shuffled[i] != receivers[i]
        receivers = shuffled[1:] + shuffled[:1]

        for giver_id, given_card_id in zip(shuffled, receivers):
            db.execute(
                "UPDATE cards SET assigned_card_id = ? WHERE id = ?;",
                (given_card_id, giver_id),
            )

        upsert_setting(db, "is_shuffled", "1")
        if force:
            upsert_setting(db, "force_reveal", "1")
        db.execute("COMMIT;")
        return True, "shuffled"
    except Exception:
        db.execute("ROLLBACK;")
        raise
    finally:
        if db.is_pg:
            db.conn.autocommit = True


def validate_and_process_image(raw_bytes: bytes) -> tuple[str, str, bytes]:
    """Validate image bytes, strip EXIF, resize if huge, return (filename, mime, processed_bytes)."""
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"Картинка слишком большая (максимум {MAX_IMAGE_MB} МБ).",
        )
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = img.format
            img.verify()
    except (UnidentifiedImageError, Image.DecompressionBombError, Exception):
        raise HTTPException(
            status_code=400,
            detail="Файл не похож на корректную картинку (PNG, JPG, WEBP или GIF).",
        )

    if fmt not in ALLOWED_IMAGE_FORMATS:
        raise HTTPException(
            status_code=400,
            detail="Поддерживаются только PNG, JPG, WEBP и GIF.",
        )

    ext, mime = ALLOWED_IMAGE_FORMATS[fmt]
    filename = f"{secrets.token_hex(16)}{ext}"

    if fmt == "GIF":
        processed = raw_bytes
    else:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if fmt == "JPEG" and img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            img.thumbnail((1600, 1600))
            out = io.BytesIO()
            img.save(out, format=fmt, optimize=True)
            processed = out.getvalue()

    if not USE_POSTGRES:
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        (UPLOAD_DIR / filename).write_bytes(processed)

    return filename, mime, processed


def verify_admin(request: Request, key_param: Optional[str] = None) -> bool:
    candidate = (
        key_param
        or request.headers.get("x-admin-key")
        or request.cookies.get("santa_admin_key")
        or ""
    )
    return bool(candidate) and hmac.compare_digest(candidate, ADMIN_KEY)


def verify_admin_csrf(request: Request, csrf_token: str) -> None:
    # Header x-admin-key (e.g. API/test scripts) bypasses form CSRF, cookie auth requires CSRF token
    header_key = request.headers.get("x-admin-key")
    if header_key and hmac.compare_digest(header_key, ADMIN_KEY):
        return
    if not csrf_token or not hmac.compare_digest(csrf_token, ADMIN_CSRF_TOKEN):
        raise HTTPException(status_code=403, detail="Неверный CSRF-токен. Обнови страницу.")


@app.on_event("startup")
def on_startup() -> None:
    print("=" * 60)
    print(f"Тайный Санта ({COMMUNITY_NAME}) запущен!")
    print(f"Хранилище: {'PostgreSQL (DATABASE_URL)' if USE_POSTGRES else f'SQLite ({DB_PATH})'}")
    print(f"ADMIN_KEY: {ADMIN_KEY}")
    print(f"Админ-панель: /admin?key={ADMIN_KEY}")
    print(f"Код доступа (INVITE_CODE): {INVITE_CODE or 'отключён (свободный вход)'}")
    print("=" * 60)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    with get_db() as db:
        count = db.fetchone("SELECT COUNT(*) AS c FROM cards;")["c"]
        reveal_open, is_shuffled, reveal_at_str = is_reveal_open(db)

    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "community_name": COMMUNITY_NAME,
            "requires_invite": bool(INVITE_CODE),
            "cards_count": count,
            "reveal_open": reveal_open,
            "is_shuffled": is_shuffled,
            "reveal_at": reveal_at_str,
            "max_image_mb": MAX_IMAGE_MB,
        },
    )


@app.post("/api/submit")
async def submit_card(
    request: Request,
    author_name: str = Form(...),
    message: str = Form(""),
    invite_code: str = Form(""),
    image: Optional[UploadFile] = File(None),
):
    ip = get_client_ip(request)
    if is_rate_limited(_bad_code_hits, ip, limit=10, window_sec=600):
        raise HTTPException(
            status_code=429,
            detail="Слишком много неверных попыток кода доступа. Подожди 10 минут.",
        )

    if INVITE_CODE:
        if not hmac.compare_digest(invite_code.strip().lower(), INVITE_CODE.lower()):
            check_rate_limit(_bad_code_hits, ip, limit=10, window_sec=600)
            raise HTTPException(
                status_code=403,
                detail="Неверный код чата. Уточни код в чате у своих!",
            )

    if not check_rate_limit(_submit_hits, ip, limit=8, window_sec=600):
        raise HTTPException(
            status_code=429,
            detail="Слишком много попыток отправки. Подожди пару минут.",
        )

    clean_name = author_name.strip()
    clean_msg = message.strip()
    if not (1 <= len(clean_name) <= 50):
        raise HTTPException(status_code=400, detail="Ник должен быть от 1 до 50 символов.")
    if len(clean_msg) > 2000:
        raise HTTPException(status_code=400, detail="Поздравление не должно превышать 2000 символов.")

    with get_db() as db:
        reveal_open, is_shuffled, _ = is_reveal_open(db)
        if is_shuffled or reveal_open:
            raise HTTPException(
                status_code=400,
                detail="Приём открыток уже закрыт — мешок Деда Мороза уже перемешан!",
            )

    image_filename = None
    image_mime = None
    image_data = None
    if image and image.filename:
        raw_bytes = await image.read()
        if raw_bytes:
            image_filename, image_mime, processed = validate_and_process_image(raw_bytes)
            if USE_POSTGRES:
                image_data = processed

    if not clean_msg and not image_filename:
        raise HTTPException(
            status_code=400,
            detail="Нарисуй открытку на холсте или напиши поздравление!",
        )

    token = secrets.token_urlsafe(24)
    now_iso = datetime.now(timezone.utc).isoformat()

    with get_db() as db:
        db.execute(
            """
            INSERT INTO cards (token, author_name, message, image_filename, image_mime, image_data, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (token, clean_name, clean_msg, image_filename, image_mime, image_data, now_iso, now_iso),
        )
        total = db.fetchone("SELECT COUNT(*) AS c FROM cards;")["c"]

    return JSONResponse(
        {
            "ok": True,
            "token": token,
            "card_url": f"/card/{token}",
            "total_cards": total,
        }
    )


@app.get("/card/{token}", response_class=HTMLResponse)
def view_card(request: Request, token: str):
    with get_db() as db:
        own_card = db.fetchone(
            "SELECT id, token, author_name, message, image_filename, assigned_card_id, created_at, updated_at FROM cards WHERE token = ?;",
            (token,),
        )
        if not own_card:
            return templates.TemplateResponse(
                request,
                "card.html",
                {
                    "not_found": True,
                    "community_name": COMMUNITY_NAME,
                },
                status_code=404,
            )

        reveal_open, is_shuffled, reveal_at_str = is_reveal_open(db)
        total_cards = db.fetchone("SELECT COUNT(*) AS c FROM cards;")["c"]

        assigned_card = None
        shuffle_note = None
        if reveal_open:
            if not is_shuffled:
                ok, reason = perform_derangement_shuffle(db, force=False)
                if ok:
                    is_shuffled = True
                    own_card = db.fetchone(
                        "SELECT id, token, author_name, message, image_filename, assigned_card_id, created_at, updated_at FROM cards WHERE token = ?;",
                        (token,),
                    )
                elif reason == "need_at_least_two_cards":
                    shuffle_note = "Пока отправлена только 1 открытка — нужно минимум 2 участника для обмена!"

            if own_card["assigned_card_id"]:
                assigned_card = db.fetchone(
                    "SELECT author_name, message, image_filename, created_at FROM cards WHERE id = ?;",
                    (own_card["assigned_card_id"],),
                )

    return templates.TemplateResponse(
        request,
        "card.html",
        {
            "not_found": False,
            "community_name": COMMUNITY_NAME,
            "token": token,
            "own_card": own_card,
            "assigned_card": assigned_card,
            "reveal_open": reveal_open,
            "is_shuffled": is_shuffled,
            "reveal_at": reveal_at_str,
            "total_cards": total_cards,
            "shuffle_note": shuffle_note,
            "max_image_mb": MAX_IMAGE_MB,
        },
    )


@app.post("/api/card/{token}/update")
async def update_own_card(
    token: str,
    author_name: str = Form(...),
    message: str = Form(""),
    image: Optional[UploadFile] = File(None),
):
    clean_name = author_name.strip()
    clean_msg = message.strip()
    if not (1 <= len(clean_name) <= 50) or len(clean_msg) > 2000:
        raise HTTPException(status_code=400, detail="Проверь длину ника и текста.")

    with get_db() as db:
        reveal_open, is_shuffled, _ = is_reveal_open(db)
        if reveal_open or is_shuffled:
            raise HTTPException(
                status_code=400, detail="После перемешивания редактировать открытку нельзя."
            )
        card = db.fetchone(
            "SELECT id, image_filename FROM cards WHERE token = ?;", (token,)
        )
        if not card:
            raise HTTPException(status_code=404, detail="Открытка не найдена.")

        new_filename = card["image_filename"]
        if image and image.filename:
            raw_bytes = await image.read()
            if raw_bytes:
                new_filename, new_mime, processed = validate_and_process_image(raw_bytes)
                if not USE_POSTGRES and card["image_filename"]:
                    old_path = UPLOAD_DIR / card["image_filename"]
                    if old_path.is_file():
                        old_path.unlink()
                db.execute(
                    """
                    UPDATE cards
                    SET author_name = ?, message = ?, image_filename = ?, image_mime = ?, image_data = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (
                        clean_name,
                        clean_msg,
                        new_filename,
                        new_mime,
                        processed if USE_POSTGRES else None,
                        datetime.now(timezone.utc).isoformat(),
                        card["id"],
                    ),
                )
                return {"ok": True, "image_filename": new_filename}

        if not clean_msg and not new_filename:
            raise HTTPException(status_code=400, detail="Нужен текст или картинка.")

        db.execute(
            "UPDATE cards SET author_name = ?, message = ?, updated_at = ? WHERE id = ?;",
            (clean_name, clean_msg, datetime.now(timezone.utc).isoformat(), card["id"]),
        )
    return {"ok": True, "image_filename": new_filename}


@app.get("/uploads/{filename}")
def serve_upload(filename: str):
    if not SAFE_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid filename")

    if not USE_POSTGRES:
        path = (UPLOAD_DIR / filename).resolve()
        if path.parent != UPLOAD_DIR.resolve() or not path.is_file():
            raise HTTPException(status_code=404, detail="Not found")
        ext = path.suffix.lower()
        mime = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
        }.get(ext, "application/octet-stream")
        return Response(
            content=path.read_bytes(),
            media_type=mime,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "public, max-age=86400",
            },
        )

    with get_db() as db:
        row = db.fetchone(
            "SELECT image_mime, image_data FROM cards WHERE image_filename = ?;",
            (filename,),
        )
    if not row or not row["image_data"]:
        raise HTTPException(status_code=404, detail="Not found")
    return Response(
        content=bytes(row["image_data"]),
        media_type=row["image_mime"] or "image/png",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "public, max-age=86400",
        },
    )


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, key: Optional[str] = None, err: Optional[str] = None):
    ip = get_client_ip(request)
    if key is not None:
        if is_rate_limited(_bad_admin_hits, ip, limit=6, window_sec=600):
            raise HTTPException(status_code=429, detail="Слишком много неудачных попыток входа.")
        if hmac.compare_digest(key, ADMIN_KEY):
            resp = RedirectResponse(url="/admin", status_code=303)
            resp.set_cookie(
                "santa_admin_key",
                ADMIN_KEY,
                httponly=True,
                samesite="lax",
                secure=is_https_request(request),
                max_age=60 * 60 * 24 * 14,
            )
            return resp
        check_rate_limit(_bad_admin_hits, ip, limit=6, window_sec=600)
        return templates.TemplateResponse(
            request,
            "admin.html",
            {"authorized": False, "community_name": COMMUNITY_NAME, "login_error": "Неверный ключ администратора."},
            status_code=401,
        )

    if not verify_admin(request):
        return templates.TemplateResponse(
            request,
            "admin.html",
            {"authorized": False, "community_name": COMMUNITY_NAME, "login_error": None},
            status_code=401,
        )

    with get_db() as db:
        cards = db.fetchall(
            "SELECT id, token, author_name, message, image_filename, assigned_card_id, created_at FROM cards ORDER BY id DESC;"
        )
        reveal_open, is_shuffled, reveal_at_str = is_reveal_open(db)
        settings = get_settings(db)

    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "authorized": True,
            "community_name": COMMUNITY_NAME,
            "cards": cards,
            "reveal_open": reveal_open,
            "is_shuffled": is_shuffled,
            "reveal_at": reveal_at_str,
            "force_reveal": settings.get("force_reveal") == "1",
            "invite_code": INVITE_CODE,
            "csrf_token": ADMIN_CSRF_TOKEN,
            "err": err,
        },
    )


@app.post("/admin/login")
def admin_login(request: Request, key: str = Form(...)):
    ip = get_client_ip(request)
    if is_rate_limited(_bad_admin_hits, ip, limit=6, window_sec=600):
        raise HTTPException(status_code=429, detail="Слишком много неудачных попыток входа. Подожди 10 минут.")

    if not hmac.compare_digest(key.strip(), ADMIN_KEY):
        check_rate_limit(_bad_admin_hits, ip, limit=6, window_sec=600)
        return templates.TemplateResponse(
            request,
            "admin.html",
            {"authorized": False, "community_name": COMMUNITY_NAME, "login_error": "Неверный ключ администратора."},
            status_code=401,
        )

    resp = RedirectResponse(url="/admin", status_code=303)
    resp.set_cookie(
        "santa_admin_key",
        ADMIN_KEY,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        max_age=60 * 60 * 24 * 14,
    )
    return resp


@app.post("/admin/logout")
def admin_logout(request: Request, csrf_token: str = Form("")):
    if verify_admin(request):
        verify_admin_csrf(request, csrf_token)
    resp = RedirectResponse(url="/admin", status_code=303)
    resp.delete_cookie("santa_admin_key")
    return resp


@app.post("/admin/shuffle")
def admin_shuffle(request: Request, csrf_token: str = Form("")):
    if not verify_admin(request):
        raise HTTPException(status_code=401, detail="Unauthorized")
    verify_admin_csrf(request, csrf_token)
    with get_db() as db:
        ok, reason = perform_derangement_shuffle(db, force=True)
    if not ok:
        return RedirectResponse(url=f"/admin?err={reason}", status_code=303)
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/reset-shuffle")
def admin_reset_shuffle(request: Request, csrf_token: str = Form("")):
    if not verify_admin(request):
        raise HTTPException(status_code=401, detail="Unauthorized")
    verify_admin_csrf(request, csrf_token)
    with get_db() as db:
        db.execute("UPDATE cards SET assigned_card_id = NULL;")
        upsert_setting(db, "is_shuffled", "0")
        upsert_setting(db, "force_reveal", "0")
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/reveal-at")
def admin_set_reveal_at(request: Request, reveal_at: str = Form(...), csrf_token: str = Form("")):
    if not verify_admin(request):
        raise HTTPException(status_code=401, detail="Unauthorized")
    verify_admin_csrf(request, csrf_token)
    try:
        parse_iso_utc(reveal_at)
    except ValueError:
        raise HTTPException(status_code=400, detail="Неверный формат ISO-даты.")
    with get_db() as db:
        upsert_setting(db, "reveal_at", reveal_at.strip())
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/delete/{card_id}")
def admin_delete_card(request: Request, card_id: int, csrf_token: str = Form("")):
    if not verify_admin(request):
        raise HTTPException(status_code=401, detail="Unauthorized")
    verify_admin_csrf(request, csrf_token)
    with get_db() as db:
        row = db.fetchone(
            "SELECT image_filename FROM cards WHERE id = ?;", (card_id,)
        )
        if not USE_POSTGRES and row and row["image_filename"]:
            img_path = UPLOAD_DIR / row["image_filename"]
            if img_path.is_file():
                img_path.unlink()
        db.execute("UPDATE cards SET assigned_card_id = NULL WHERE assigned_card_id = ?;", (card_id,))
        db.execute("DELETE FROM cards WHERE id = ?;", (card_id,))
    return RedirectResponse(url="/admin", status_code=303)


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("app:app", host="0.0.0.0", port=port, reload=False)
