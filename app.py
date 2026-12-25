"""A small, self-hosted wedding photo album."""
import hashlib
import hmac
import io
import json
import ipaddress
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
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
from printing import CONTENTS, FORMATS, PAPERS, options_from, print_plan


class InsufficientStorage(HTTPException):
    code = 507
    description = "The album has reached its storage limit. Please let the hosts know."


register_heif_opener()
Image.MAX_IMAGE_PIXELS = 60_000_000
warnings.simplefilter("error", Image.DecompressionBombWarning)


def normalize_site_url(value):
    """Accept a website origin, without credentials, paths, or URL parameters."""
    value = value.strip()
    if not value or len(value) > 2048 or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value) or any(char in value for char in ("\\", "?", "#")):
        raise ValueError("Enter a complete website address, such as https://weddingphotos.corbet4.com, without a page path or URL parameters.")
    parsed = urlsplit(value)
    port = parsed.port  # Also validates malformed or out-of-range ports.
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.path not in ("", "/") or parsed.netloc.endswith(":") or port == 0:
        raise ValueError("Use an http:// or https:// website address without a page path, login details, or URL parameters.")
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    if ":" in host:
        host = f"[{ipaddress.IPv6Address(host)}]"
    elif not re.fullmatch(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.?", host):
        raise ValueError("Enter a valid website hostname or IP address.")
    return f"{parsed.scheme}://{host}" + (f":{port}" if port is not None else "")


def is_loopback_url(value):
    host = urlsplit(value).hostname
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        DATA_DIR=os.environ.get("DATA_DIR", str(Path(__file__).parent / "data")),
        PHOTO_STORAGE_ROOT=os.environ.get("PHOTO_STORAGE_ROOT", ""),
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", ""),
        GUEST_CODE=os.environ.get("GUEST_CODE", ""),
        SITE_URL=os.environ.get("SITE_URL", "http://localhost:8080"),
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
    data = Path(app.config["DATA_DIR"]).resolve()
    for folder in (data, data / "originals", data / "previews", data / "temporary"):
        folder.mkdir(parents=True, exist_ok=True)
    storage_root = Path(app.config["PHOTO_STORAGE_ROOT"] or data / "photo-folders").resolve()
    storage_root.mkdir(parents=True, exist_ok=True)
    if storage_root == data or storage_root.is_relative_to(data / "originals") or storage_root.is_relative_to(data / "previews") or storage_root.is_relative_to(data / "temporary") or data.is_relative_to(storage_root):
        raise ValueError("PHOTO_STORAGE_ROOT must be separate from the app data and its managed photo directories")
    # Display the actual path visible to the app. Host bind-mount paths are
    # Docker configuration and may change independently of saved folders.
    storage_label = str(storage_root)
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
    app.config["SITE_URL"] = normalize_site_url(app.config["SITE_URL"])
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
            INSERT OR IGNORE INTO settings VALUES ('photo_folder', '');
            CREATE TABLE IF NOT EXISTS rate_limits (key TEXT PRIMARY KEY, count INTEGER, expires INTEGER);
        """)
        if "folder" not in {row["name"] for row in conn.execute("PRAGMA table_info(photos)")}:
            conn.execute("ALTER TABLE photos ADD COLUMN folder TEXT NOT NULL DEFAULT ''")
        if "deleted_at" not in {row["name"] for row in conn.execute("PRAGMA table_info(photos)")}:
            conn.execute("ALTER TABLE photos ADD COLUMN deleted_at INTEGER DEFAULT NULL")

    def settings():
        with db() as conn:
            return {row["key"]: row["value"] == "true" for row in conn.execute("SELECT * FROM settings WHERE key IN ('gallery_enabled', 'uploads_enabled')")}

    def active_folder():
        with db() as conn:
            return conn.execute("SELECT value FROM settings WHERE key='photo_folder'").fetchone()[0]

    def current_site_url():
        with db() as conn:
            saved = conn.execute("SELECT value FROM settings WHERE key='site_url'").fetchone()
        return saved[0] if saved else app.config["SITE_URL"]

    def page_number(value):
        try:
            page = max(1, int(value))
        except (ValueError, TypeError):
            abort(400, "Invalid page.")
        if page > 1_000_000:
            abort(400, "Invalid page.")
        return page

    def find_photo(photo_id):
        with db() as conn:
            row = conn.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
        if row is None:
            abort(404, "This photo could not be found.")
        return row

    def browse_folder(value):
        """Resolve only real directories inside the explicitly configured photo mount."""
        if not value or Path(value).is_absolute() or "\\" in value or "\0" in value:
            abort(400, "Choose a folder from the available photo folders.")
        parts = Path(value).parts
        if any(part == ".." or part.startswith(".") or part.casefold() in {"originals", "previews", "temporary"} for part in parts):
            abort(400, "Choose a folder from the available photo folders.")
        candidate = storage_root
        for part in parts:
            candidate = candidate / part
            if candidate.is_symlink():
                abort(400, "Linked folders cannot be selected. Choose a folder inside the photo storage area.")
        if not candidate.resolve().is_relative_to(storage_root):
            abort(400, "Choose a folder inside the photo storage area.")
        if not candidate.is_dir():
            abort(404, "This photo folder is unavailable. Check its NAS mount and permissions.")
        return candidate

    def photo_base(value):
        # Empty identifies photos saved in the original app data folder, before
        # the picker was introduced. Existing files never need to be moved.
        return data if value == "" else browse_folder(value)

    def prepare_photo_folder(base):
        for name in ("originals", "previews", "temporary"):
            folder = base / name
            if folder.is_symlink():
                abort(400, "The photo folder contains linked storage directories. Choose another folder.")
            folder.mkdir(exist_ok=True)
            # Actually write, rather than guessing based on mode bits or NAS ACLs.
            with tempfile.TemporaryFile(dir=folder) as probe:
                probe.write(b"PhotoShare storage check")
                probe.flush()

    def folder_label(value):
        if value == "":
            return "Original app data folder"
        return storage_label if value == "." else f"{storage_label} / {value}"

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
        page = page_number(request.args.get("page", 1))
        with db() as conn:
            rows = conn.execute("SELECT id, guest, caption FROM photos WHERE deleted_at IS NULL ORDER BY created DESC, rowid DESC LIMIT 25 OFFSET ?", ((page - 1) * 24,)).fetchall()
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
        destination = active_folder()
        base = photo_base(destination)
        temporary = base / "temporary" / photo_id
        preview = base / "previews" / f"{photo_id}.jpg"
        original = None
        committed = False
        try:
            prepare_photo_folder(base)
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
            original = base / "originals" / f"{photo_id}{extension}"
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                used = conn.execute("SELECT COALESCE(SUM(size), 0) FROM photos").fetchone()[0]
                if used + size + preview.stat().st_size > app.config["MAX_STORAGE_GB"] * 1024**3:
                    raise InsufficientStorage()
                temporary.replace(original)
                conn.execute("INSERT INTO photos (id, filename, original_name, guest, caption, size, created, folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
                    photo_id, original.name, secure_filename(photo.filename)[:180] or f"photo{extension}",
                    request.form.get("guest", "").strip()[:80], request.form.get("caption", "").strip()[:300],
                    size + preview.stat().st_size, int(time.time()), destination,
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
        row = find_photo(photo_id)
        if row["deleted_at"] is not None and not session.get("admin"):
            abort(404)
        base = photo_base(row["folder"])
        if kind == "preview":
            return send_file(base / "previews" / f"{photo_id}.jpg", mimetype="image/jpeg")
        if kind == "original" and session.get("admin"):
            return send_file(base / "originals" / row["filename"], as_attachment=True, download_name=row["original_name"])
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

    def render_admin(site_url_error=None, submitted_url=None):
        with db() as conn:
            stats = conn.execute("SELECT COUNT(*) - COUNT(deleted_at) AS total, COUNT(deleted_at) AS trashed, COALESCE(SUM(size), 0) AS bytes FROM photos").fetchone()
        site_url = current_site_url()
        return render_template("admin.html", **settings(), stats=stats, site_url=site_url,
                               site_url_input=site_url if submitted_url is None else submitted_url, site_url_error=site_url_error,
                               storage_gb=app.config["MAX_STORAGE_GB"], photo_folder=folder_label(active_folder()), local_url=is_loopback_url(site_url))

    @app.route("/admin", methods=["GET", "POST"])
    @admin_required
    def admin():
        if request.method == "POST":
            with db() as conn:
                for key in ("gallery_enabled", "uploads_enabled"):
                    conn.execute("UPDATE settings SET value=? WHERE key=?", ("true" if request.form.get(key) == "on" else "false", key))
            return redirect(url_for("admin", saved=1))
        return render_admin()

    @app.post("/admin/site-url")
    @admin_required
    def save_site_url():
        submitted = request.form.get("site_url", "")
        try:
            normalized = normalize_site_url(submitted)
        except (ValueError, UnicodeError):
            return render_admin(site_url_error="Enter a valid http:// or https:// address with no login details, page path, or URL parameters. Example: https://weddingphotos.corbet4.com", submitted_url=submitted), 400
        with db() as conn:
            conn.execute("INSERT INTO settings (key, value) VALUES ('site_url', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (normalized,))
        return redirect(url_for("admin", url_saved=1))

    @app.get("/admin/photos")
    @admin_required
    def admin_photos():
        view = request.args.get("view", "album")
        if view not in ("album", "trash"):
            abort(400, "Choose Album or Trash.")
        requested_page = page_number(request.args.get("page", 1))
        with db() as conn:
            counts = conn.execute("SELECT COUNT(*) - COUNT(deleted_at) AS active, COUNT(deleted_at) AS trashed FROM photos").fetchone()
            count = counts["trashed"] if view == "trash" else counts["active"]
            total_pages = max(1, (count + 23) // 24)
            page = min(requested_page, total_pages)
            condition = "deleted_at IS NOT NULL" if view == "trash" else "deleted_at IS NULL"
            ordering = "deleted_at DESC, rowid DESC" if view == "trash" else "created DESC, rowid DESC"
            rows = conn.execute(f"SELECT * FROM photos WHERE {condition} ORDER BY {ordering} LIMIT 24 OFFSET ?", ((page - 1) * 24,)).fetchall()
        return render_template("photos.html", photos=rows, view=view, counts=counts, page=page, total_pages=total_pages)

    @app.route("/admin/photos/<photo_id>/delete", methods=["GET", "POST"])
    @admin_required
    def delete_photo(photo_id):
        page = page_number(request.form.get("page", 1) if request.method == "POST" else request.args.get("page", 1))
        photo = find_photo(photo_id)
        if request.method == "POST":
            if request.form.get("confirm") != "delete":
                return render_template("photo_delete.html", photo=photo, page=page, error="Please confirm that you want to delete this photo."), 400
            with db() as conn:
                # Keep the original files and metadata so a host can undo a mistake.
                conn.execute("UPDATE photos SET deleted_at=? WHERE id=? AND deleted_at IS NULL", (int(time.time()), photo_id))
            return redirect(url_for("admin_photos", page=page, deleted=1))
        if photo["deleted_at"] is not None:
            return redirect(url_for("admin_photos", view="trash"))
        return render_template("photo_delete.html", photo=photo, page=page)

    @app.post("/admin/photos/<photo_id>/restore")
    @admin_required
    def restore_photo(photo_id):
        page = page_number(request.form.get("page", 1))
        photo = find_photo(photo_id)
        if photo["deleted_at"] is not None:
            base = photo_base(photo["folder"])
            if not (base / "originals" / photo["filename"]).is_file() or not (base / "previews" / f"{photo_id}.jpg").is_file():
                abort(503, "This photo’s files are unavailable. Check the NAS folder and its permissions, then try restoring again.")
            with db() as conn:
                conn.execute("UPDATE photos SET deleted_at=NULL WHERE id=?", (photo_id,))
        return redirect(url_for("admin_photos", view="trash", page=page, restored=1))

    @app.route("/admin/storage", methods=["GET", "POST"])
    @admin_required
    def storage():
        if request.method == "POST":
            action = request.form.get("action", "")
            selected = request.form.get("folder", ".")
            if action == "select":
                base = photo_base(selected)
                try:
                    prepare_photo_folder(base)
                except OSError:
                    abort(503, "This folder cannot be written to. Grant the app read/write access in your NAS folder permissions, then try again. Your saved location has not changed.")
                with db() as conn:
                    conn.execute("UPDATE settings SET value=? WHERE key='photo_folder'", (selected,))
                return redirect(url_for("storage", folder=selected or ".", saved=1))
            if action == "create":
                parent = browse_folder(selected)
                name = request.form.get("name", "").strip()
                if not name or len(name) > 80 or name.startswith(".") or any(char in name for char in ("/", "\\", "\0")) or name.casefold() in {"originals", "previews", "temporary"}:
                    abort(400, "Enter a folder name of up to 80 characters, without slashes, leading dots, or the reserved names originals, previews, and temporary.")
                try:
                    (parent / name).mkdir()
                except FileExistsError:
                    abort(409, "A file or folder with this name already exists. Choose another name.")
                except OSError:
                    abort(503, "A folder could not be created here. Check the NAS folder permissions.")
                return redirect(url_for("storage", folder=(parent / name).relative_to(storage_root).as_posix()))
            abort(400, "Choose a folder action.")

        relative = request.args.get("folder", ".")
        base = browse_folder(relative)
        relative = base.relative_to(storage_root).as_posix()
        try:
            children = sorted((child for child in base.iterdir() if not child.is_symlink() and child.is_dir() and not child.name.startswith(".") and child.name.casefold() not in {"originals", "previews", "temporary"}), key=lambda child: child.name.casefold())
        except OSError:
            abort(503, "This folder cannot be browsed. Check the NAS folder permissions.")
        return render_template("storage.html", current=folder_label(active_folder()), root_label=storage_label, relative=relative,
                               parent=base.parent.relative_to(storage_root).as_posix() if base != storage_root else None,
                               children=[{"name": child.name, "path": child.relative_to(storage_root).as_posix()} for child in children])

    @app.get("/admin/qr.png")
    @admin_required
    def qr():
        output = io.BytesIO()
        qrcode.make(current_site_url() + "/", box_size=12, border=4).save(output, format="PNG")
        output.seek(0)
        return send_file(output, mimetype="image/png", download_name="wedding-photo-qr.png")

    @app.get("/admin/print")
    @admin_required
    def print_card():
        with db() as conn:
            saved = conn.execute("SELECT value FROM settings WHERE key='print_preferences'").fetchone()
        try:
            defaults = json.loads(saved[0]) if saved else {}
            if not isinstance(defaults, dict):
                defaults = {}
        except (ValueError, TypeError):
            defaults = {}
        try:
            options = options_from(request.args, defaults)
            plan = print_plan(options)
        except ValueError as error:
            abort(400, str(error))
        site_url = current_site_url()
        return render_template("print.html", site_url=site_url, guest_code=app.config["GUEST_CODE"], local_url=is_loopback_url(site_url),
                               options=options, plan=plan, formats=FORMATS, papers=PAPERS, contents=CONTENTS)

    @app.post("/admin/print/preferences")
    @admin_required
    def save_print_preferences():
        try:
            options = options_from(request.form)
            print_plan(options)
        except ValueError as error:
            abort(400, str(error))
        with db() as conn:
            conn.execute("INSERT INTO settings (key, value) VALUES ('print_preferences', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(options),))
        return redirect(url_for("print_card", saved=1))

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
