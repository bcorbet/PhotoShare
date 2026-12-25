"""A small, self-hosted wedding photo album."""
import hashlib
import hmac
import io
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
import uuid
import warnings
from contextlib import contextmanager
from functools import wraps
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, session, url_for
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener
import qrcode
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.utils import secure_filename


class InsufficientStorage(HTTPException):
    code = 507
    description = "The album has reached its storage limit. Please let the hosts know."


register_heif_opener()
Image.MAX_IMAGE_PIXELS = 60_000_000
warnings.simplefilter("error", Image.DecompressionBombWarning)


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        DATA_DIR=os.environ.get("DATA_DIR", str(Path(__file__).parent / "data")),
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", ""),
        GUEST_CODE=os.environ.get("GUEST_CODE", ""),
        SITE_URL=os.environ.get("SITE_URL", "http://localhost:8080").rstrip("/"),
        COUPLE_NAMES=os.environ.get("COUPLE_NAMES", "Lindsay & Dylon"),
        WEDDING_DATE=os.environ.get("WEDDING_DATE", "January 23, 2027"),
        MAX_FILE_MB=int(os.environ.get("MAX_FILE_MB", "30")),
        MAX_STORAGE_GB=float(os.environ.get("MAX_STORAGE_GB", "20")),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
        # Multipart decoding needs room for a 64 KiB chunk plus boundary bytes.
        # This bounds text fields and parser buffering, not streamed file sizes.
        MAX_FORM_MEMORY_SIZE=512 * 1024,
        MAX_FORM_PARTS=8,
    )
    if test_config:
        app.config.update(test_config)
    data = Path(app.config["DATA_DIR"])
    for folder in (data, data / "originals", data / "previews", data / "temporary"):
        folder.mkdir(parents=True, exist_ok=True)
    secret_file = data / ".session-key"
    # Exclusive creation keeps the cookie key stable across concurrent workers.
    try:
        fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    app.secret_key = secret_file.read_text()
    app.config["MAX_CONTENT_LENGTH"] = (app.config["MAX_FILE_MB"] + 1) * 1024 * 1024
    parsed_url = urlsplit(app.config["SITE_URL"])
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc or parsed_url.query or parsed_url.fragment or parsed_url.path not in ("", "/"):
        raise ValueError("SITE_URL must be an http(s) origin without a path, query, or fragment")
    initials = [name.strip()[0].upper() for name in re.split(r"\s*(?:&|\band\b)\s*", app.config["COUPLE_NAMES"], flags=re.IGNORECASE) if name.strip()][:2]

    @contextmanager
    def db():
        conn = sqlite3.connect(data / "album.sqlite3", timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    with db() as conn:
        conn.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS photos (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, original_name TEXT NOT NULL,
                guest TEXT NOT NULL, caption TEXT NOT NULL, size INTEGER NOT NULL,
                created INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT OR IGNORE INTO settings VALUES ('gallery_enabled', 'true');
            INSERT OR IGNORE INTO settings VALUES ('uploads_enabled', 'true');
            CREATE TABLE IF NOT EXISTS rate_limits (key TEXT PRIMARY KEY, count INTEGER, expires INTEGER);
        """)

    def settings():
        with db() as conn:
            return {row["key"]: row["value"] == "true" for row in conn.execute("SELECT * FROM settings")}

    def guest_allowed():
        return not app.config["GUEST_CODE"] or session.get("guest") or session.get("admin")

    def gallery_allowed():
        return guest_allowed() and (settings()["gallery_enabled"] or session.get("admin"))

    def csrf():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def limit(action, maximum, period=900):
        # Only trust REMOTE_ADDR; forwarded headers require a trusted proxy configuration.
        key = hmac.new(app.secret_key.encode(), f"{action}:{request.remote_addr}".encode(), hashlib.sha256).hexdigest()
        now = int(time.time())
        with db() as conn:
            conn.execute("DELETE FROM rate_limits WHERE expires < ?", (now,))
            conn.execute("INSERT INTO rate_limits VALUES (?, 1, ?) ON CONFLICT(key) DO UPDATE SET count=count+1", (key, now + period))
            count = conn.execute("SELECT count FROM rate_limits WHERE key=?", (key,)).fetchone()[0]
        if count > maximum:
            abort(429, "Too many attempts. Please try again in 15 minutes.")

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("admin"):
                return redirect(url_for("admin_login"))
            return view(*args, **kwargs)
        return wrapped

    @app.before_request
    def protect_changes():
        if request.method == "POST":
            supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf", "")
            if not session.get("csrf") or not hmac.compare_digest(supplied, session["csrf"]):
                abort(400, "Your session expired. Refresh the page and try again.")

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' blob:; style-src 'self'; script-src 'self'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.context_processor
    def template_context():
        return dict(couple=app.config["COUPLE_NAMES"], initials=initials, wedding_date=app.config["WEDDING_DATE"], csrf=csrf, max_file_mb=app.config["MAX_FILE_MB"])

    @app.get("/healthz")
    def health():
        with db() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}

    @app.get("/")
    def index():
        if not guest_allowed():
            return render_template("login.html", admin=False)
        return render_template("index.html", **settings())

    @app.post("/unlock")
    def unlock():
        limit("guest-login", 20)
        if not hmac.compare_digest(request.form.get("password", ""), app.config["GUEST_CODE"]):
            return render_template("login.html", admin=False, error="That wedding code doesn’t match. Please try again."), 401
        session["guest"] = True
        return redirect(url_for("index"))

    @app.get("/api/photos")
    def photos():
        if not gallery_allowed():
            abort(403, "The shared gallery is currently private.")
        try:
            page = max(1, int(request.args.get("page", 1)))
        except ValueError:
            abort(400, "Invalid page.")
        if page > 1_000_000:
            abort(400, "Invalid page.")
        with db() as conn:
            rows = conn.execute("SELECT id, guest, caption FROM photos ORDER BY created DESC, rowid DESC LIMIT 25 OFFSET ?", ((page - 1) * 24,)).fetchall()
        return {"photos": [dict(row) for row in rows[:24]], "has_more": len(rows) > 24}

    @app.post("/api/upload")
    def upload():
        if not guest_allowed():
            abort(403, "Enter the wedding code before uploading.")
        if not settings()["uploads_enabled"]:
            abort(403, "Uploads are paused. Please check back later.")
        limit("upload", 300)
        files = request.files.getlist("photo")
        if len(files) != 1 or not files[0].filename:
            abort(400, "Choose one photo per upload.")
        photo = files[0]
        photo_id = uuid.uuid4().hex
        temporary = data / "temporary" / photo_id
        preview = data / "previews" / f"{photo_id}.jpg"
        original = None
        committed = False
        try:
            photo.save(temporary)
            size = temporary.stat().st_size
            if size > app.config["MAX_FILE_MB"] * 1024 * 1024:
                abort(413, f"Each photo must be under {app.config['MAX_FILE_MB']} MB.")
            with Image.open(temporary) as image:
                image_format = image.format
                # Phone JPEGs may contain an auxiliary image (e.g. an HDR map).
                # Pillow identifies these JPEG containers as MPO.
                extension = {"JPEG": ".jpg", "MPO": ".jpg", "PNG": ".png", "WEBP": ".webp", "HEIF": ".heic"}.get(image_format)
                if not extension:
                    abort(415, f"This {image_format or 'unknown'} image isn’t supported. Please choose a JPG, PNG, WebP, or HEIC photo.")
                image.verify()
            with Image.open(temporary) as image:
                # Display the main photograph, preserving every frame in the original.
                image.seek(0)
                image.load()
                image.thumbnail((1600, 1600))
                display = ImageOps.exif_transpose(image).convert("RGB")
                # The preview contains no location or camera metadata; original stays intact.
                display.save(preview, "JPEG", quality=85)
            original = data / "originals" / f"{photo_id}{extension}"
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                used = conn.execute("SELECT COALESCE(SUM(size), 0) FROM photos").fetchone()[0]
                if used + size + preview.stat().st_size > app.config["MAX_STORAGE_GB"] * 1024**3:
                    raise InsufficientStorage()
                temporary.replace(original)
                conn.execute("INSERT INTO photos VALUES (?, ?, ?, ?, ?, ?, ?)", (
                    photo_id, original.name, secure_filename(photo.filename)[:180] or f"photo{extension}",
                    request.form.get("guest", "").strip()[:80], request.form.get("caption", "").strip()[:300],
                    size + preview.stat().st_size, int(time.time()),
                ))
            committed = True
            return {"id": photo_id, "message": "A little piece of our day, saved. Thank you!"}, 201
        except (UnidentifiedImageError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            abort(415, "We couldn’t read this photo. Try another image, up to 60 megapixels.")
        except OSError:
            app.logger.exception("Photo processing or storage failed")
            abort(503, "We couldn’t process or save this photo. Please try another, or let the hosts know.")
        finally:
            temporary.unlink(missing_ok=True)
            if not committed:
                preview.unlink(missing_ok=True)
                if original:
                    original.unlink(missing_ok=True)

    @app.get("/photos/<photo_id>/<kind>")
    def photo_file(photo_id, kind):
        if not gallery_allowed():
            abort(403)
        with db() as conn:
            row = conn.execute("SELECT filename, original_name FROM photos WHERE id=?", (photo_id,)).fetchone()
        if row is None:
            abort(404)
        if kind == "preview":
            return send_file(data / "previews" / f"{photo_id}.jpg", mimetype="image/jpeg")
        if kind == "original" and session.get("admin"):
            return send_file(data / "originals" / row["filename"], as_attachment=True, download_name=row["original_name"])
        abort(403)

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if not app.config["ADMIN_PASSWORD"]:
            return render_template("error.html", message="Set ADMIN_PASSWORD in your server environment to enable the host dashboard."), 503
        if request.method == "POST":
            limit("admin-login", 10)
            if hmac.compare_digest(request.form.get("password", ""), app.config["ADMIN_PASSWORD"]):
                session.clear()
                session["admin"] = True
                return redirect(url_for("admin"))
            return render_template("login.html", admin=True, error="That password doesn’t match. Please try again."), 401
        return render_template("login.html", admin=True)

    @app.post("/admin/logout")
    def logout():
        session.clear()
        return redirect(url_for("index"))

    @app.route("/admin", methods=["GET", "POST"])
    @admin_required
    def admin():
        if request.method == "POST":
            with db() as conn:
                for key in ("gallery_enabled", "uploads_enabled"):
                    conn.execute("UPDATE settings SET value=? WHERE key=?", ("true" if request.form.get(key) == "on" else "false", key))
            return redirect(url_for("admin", saved=1))
        with db() as conn:
            stats = conn.execute("SELECT COUNT(*) AS total, COALESCE(SUM(size), 0) AS bytes FROM photos").fetchone()
        return render_template("admin.html", **settings(), stats=stats, site_url=app.config["SITE_URL"], storage_gb=app.config["MAX_STORAGE_GB"], local_url=parsed_url.hostname in ("localhost", "127.0.0.1"))

    @app.get("/admin/qr.png")
    @admin_required
    def qr():
        output = io.BytesIO()
        qrcode.make(app.config["SITE_URL"] + "/", box_size=12, border=4).save(output, format="PNG")
        output.seek(0)
        return send_file(output, mimetype="image/png", download_name="wedding-photo-qr.png")

    @app.get("/admin/print")
    @admin_required
    def print_card():
        return render_template("print.html", site_url=app.config["SITE_URL"], guest_code=app.config["GUEST_CODE"], local_url=parsed_url.hostname in ("localhost", "127.0.0.1"))

    @app.errorhandler(HTTPException)
    def handle_error(error):
        message = error.description
        if error.code == 413 and message == RequestEntityTooLarge.description:
            message = f"The upload exceeded a request size limit. Photos can be up to {app.config['MAX_FILE_MB']} MB each; keep names and notes short."
        if request.path.startswith("/api/"):
            return jsonify(error=message), error.code
        return render_template("error.html", message=message), error.code

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=int(os.environ.get("PORT", "8080")))
