import io
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import qrcode
from app import create_app


class AlbumTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.config = dict(TESTING=True, DATA_DIR=self.folder.name, ADMIN_PASSWORD="test-host-password", SITE_URL="https://wedding.example.com")
        self.app = create_app(self.config)
        self.client = self.app.test_client()
        self.client.get("/")

    def tearDown(self):
        self.folder.cleanup()

    def token(self, client=None):
        with (client or self.client).session_transaction() as session:
            return session["csrf"]

    def login(self):
        self.client.get("/admin/login")
        return self.client.post("/admin/login", data={"csrf": self.token(), "password": "test-host-password"})

    def delete(self, photo_id, client=None, confirm=True):
        client = client or self.client
        data = {"csrf": self.token(client)}
        if confirm:
            data["confirm"] = "delete"
        return client.post(f"/admin/photos/{photo_id}/delete", data=data)

    def image(self, image_format="JPEG", orientation=False):
        output = io.BytesIO()
        image = Image.new("RGB", (120, 80), "#b8a28b")
        exif = Image.Exif()
        if orientation:
            exif[274] = 6
            exif[315] = "Original metadata"
        image.save(output, image_format, exif=exif)
        output.seek(0)
        return output

    def upload(self, file=None, filename="memory.jpg", client=None):
        client = client or self.client
        return client.post("/api/upload", headers={"X-CSRF-Token": self.token(client)}, data={
            "photo": (file or self.image(), filename), "guest": "A guest <script>", "caption": "A happy memory",
        })

    def test_upload_preserves_original_and_removes_preview_metadata(self):
        image = self.image(orientation=True)
        original = image.getvalue()
        response = self.upload(image)
        self.assertEqual(response.status_code, 201)
        photo_id = response.json["id"]
        listing = self.client.get("/api/photos").json
        self.assertEqual(listing["photos"][0]["guest"], "A guest <script>")
        self.assertEqual(len(listing["photos"]), 1)
        preview = self.client.get(f"/photos/{photo_id}/preview")
        with Image.open(io.BytesIO(preview.data)) as image:
            self.assertEqual(image.size, (80, 120))
            self.assertFalse(image.getexif())
        preview.close()
        self.assertEqual(self.client.get(f"/photos/{photo_id}/original").status_code, 403)
        self.assertEqual(self.login().status_code, 302)
        with self.client.get(f"/photos/{photo_id}/original") as download:
            self.assertEqual(download.data, original)

    def test_gallery_toggle_blocks_listing_and_direct_preview_and_persists(self):
        photo_id = self.upload().json["id"]
        self.login()
        self.client.get("/admin")
        response = self.client.post("/admin", data={"csrf": self.token(), "uploads_enabled": "on"})
        self.assertEqual(response.status_code, 302)
        guest = self.app.test_client()
        guest.get("/")
        self.assertEqual(guest.get("/api/photos").status_code, 403)
        self.assertEqual(guest.get(f"/photos/{photo_id}/preview").status_code, 403)
        self.assertEqual(self.client.get("/api/photos").status_code, 200)
        restarted = create_app(self.config).test_client()
        self.assertEqual(restarted.get("/api/photos").status_code, 403)
        self.assertEqual(self.upload(client=guest).status_code, 201)
        self.client.post("/admin", data={"csrf": self.token(), "gallery_enabled": "on", "uploads_enabled": "on"})
        self.assertEqual(guest.get("/api/photos").status_code, 200)

    def test_pause_uploads(self):
        self.login()
        self.client.get("/admin")
        self.client.post("/admin", data={"csrf": self.token(), "gallery_enabled": "on"})
        self.assertEqual(self.upload().status_code, 403)

    def test_invalid_image_and_storage_limit_leave_no_files(self):
        self.assertEqual(self.upload(io.BytesIO(b"<script>bad</script>"), "fake.jpg").status_code, 415)
        self.app.config["MAX_STORAGE_GB"] = 0
        self.assertEqual(self.upload().status_code, 507)
        for folder in ("originals", "previews", "temporary"):
            self.assertEqual(list((Path(self.folder.name) / folder).iterdir()), [])

    def test_request_limit_and_actual_file_limit(self):
        self.app.config["MAX_CONTENT_LENGTH"] = 1000
        self.assertEqual(self.client.post("/api/upload", headers={"X-CSRF-Token": self.token()}, data={"photo": (io.BytesIO(b"a" * 2000), "huge.jpg")}).status_code, 413)
        self.app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
        self.app.config["MAX_FILE_MB"] = 0
        self.assertEqual(self.upload().status_code, 413)

    def test_phone_sized_photo_streams_past_multipart_memory_limit(self):
        stream = io.BytesIO()
        Image.effect_noise((1200, 1600), 90).convert("RGB").save(stream, "JPEG", quality=95)
        original = stream.getvalue()
        self.assertGreater(len(original), 1024 * 1024)
        self.assertGreater(len(original), self.app.config["MAX_FORM_MEMORY_SIZE"])
        stream.seek(0)
        response = self.upload(stream)
        self.assertEqual(response.status_code, 201, response.json)
        photo_id = response.json["id"]
        self.assertEqual((Path(self.folder.name) / "originals" / f"{photo_id}.jpg").read_bytes(), original)
        self.assertEqual(len(self.client.get("/api/photos").json["photos"]), 1)

    def test_file_size_boundary_is_independent_of_parser_memory(self):
        self.app.config["MAX_FILE_MB"] = 1
        original = self.image().getvalue()
        allowed = original + b"\0" * (1024 * 1024 - len(original))
        self.assertEqual(self.upload(io.BytesIO(allowed)).status_code, 201)
        rejected = self.upload(io.BytesIO(allowed + b"\0"))
        self.assertEqual(rejected.status_code, 413)
        self.assertIn("1 MB", rejected.json["error"])
        self.assertEqual(len(list((Path(self.folder.name) / "originals").iterdir())), 1)

    def test_oversized_text_field_stays_bounded(self):
        response = self.client.post("/api/upload", headers={"X-CSRF-Token": self.token()}, data={
            "photo": (self.image(), "memory.jpg"), "caption": "x" * (self.app.config["MAX_FORM_MEMORY_SIZE"] + 1),
        })
        self.assertEqual(response.status_code, 413)
        self.assertEqual(list((Path(self.folder.name) / "originals").iterdir()), [])

    def test_csrf_admin_login_and_qr(self):
        self.assertEqual(self.client.post("/admin", data={"gallery_enabled": "on"}).status_code, 400)
        self.assertEqual(self.client.get("/admin/qr.png").status_code, 302)
        self.assertEqual(self.client.post("/admin/login", data={"csrf": self.token(), "password": "wrong"}).status_code, 401)
        self.login()
        self.assertEqual(self.client.get("/admin").status_code, 200)
        qr = self.client.get("/admin/qr.png")
        self.assertEqual(qr.mimetype, "image/png")
        with Image.open(io.BytesIO(qr.data)) as image:
            self.assertGreater(image.width, 200)
        qr.close()
        card = self.client.get("/admin/print")
        self.assertIn(b"https://wedding.example.com", card.data)
        self.assertIn(b"Lindsay", card.data)
        self.assertEqual(self.client.post("/admin/logout", data={"csrf": self.token()}).status_code, 302)
        self.assertEqual(self.client.get("/admin").status_code, 302)

    def test_admin_website_url_updates_qr_and_printed_cards_and_persists(self):
        self.login()
        self.client.get("/admin")
        with self.client.get("/admin/qr.png") as response:
            before = response.data
        response = self.client.post("/admin/site-url", data={"csrf": self.token(), "site_url": "  HTTPS://WeddingPhotos.Corbet4.com/  "})
        self.assertEqual(response.status_code, 302)
        page = self.client.get(response.location)
        self.assertIn(b"Website URL saved", page.data)
        self.assertIn(b'value="https://weddingphotos.corbet4.com"', page.data)
        with self.client.get("/admin/qr.png") as response:
            self.assertNotEqual(response.data, before)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            expected = qrcode.make("https://weddingphotos.corbet4.com/", box_size=12, border=4).get_image()
            with Image.open(io.BytesIO(response.data)) as actual:
                self.assertEqual(actual.size, expected.size)
                self.assertEqual(actual.tobytes(), expected.tobytes())
        card = self.client.get("/admin/print")
        self.assertIn(b"https://weddingphotos.corbet4.com", card.data)
        self.assertNotIn(b"https://wedding.example.com", card.data)
        # A saved host choice survives restarts and takes precedence over env defaults.
        restarted = create_app({**self.config, "SITE_URL": "https://another-default.example"}).test_client()
        restarted.get("/admin/login")
        restarted.post("/admin/login", data={"csrf": self.token(restarted), "password": "test-host-password"})
        self.assertIn(b'value="https://weddingphotos.corbet4.com"', restarted.get("/admin").data)
        self.assertEqual(restarted.get("/").status_code, 200)

    def test_website_url_uses_environment_until_saved(self):
        self.login()
        self.assertIn(b'value="https://wedding.example.com"', self.client.get("/admin").data)
        restarted = create_app({**self.config, "SITE_URL": "https://new-default.example"}).test_client()
        restarted.get("/admin/login")
        restarted.post("/admin/login", data={"csrf": self.token(restarted), "password": "test-host-password"})
        self.assertIn(b'value="https://new-default.example"', restarted.get("/admin").data)

    def test_website_url_requires_admin_and_csrf(self):
        response = self.client.post("/admin/site-url", data={"csrf": self.token(), "site_url": "https://untrusted.example"})
        self.assertEqual(response.status_code, 302)
        self.login()
        self.client.get("/admin")
        self.assertEqual(self.client.post("/admin/site-url", data={"site_url": "https://untrusted.example"}).status_code, 400)
        self.assertIn(b'value="https://wedding.example.com"', self.client.get("/admin").data)

    def test_invalid_website_urls_leave_qr_and_other_settings_unchanged(self):
        self.login()
        self.client.get("/admin")
        with self.client.get("/admin/qr.png") as response:
            original = response.data
        for value in ("", "javascript:alert(1)", "ftp://example.com", "//example.com", "https://user:password@example.com", "https://example.com/photos", "https://example.com/?token=secret", "https://example.com/#photos", "https://example.com/extra/", "https://bad host.example", "https://example.com:invalid", "https://example.com:65536", "https://example.com:0", "https://example.com:", "https://example.com\\evil", "https://example.com\n/path", 'https://example.com/\" onfocus=\"alert(1)', "https://" + "x" * 70 + ".com"):
            with self.subTest(url=value):
                response = self.client.post("/admin/site-url", data={"csrf": self.token(), "site_url": value})
                self.assertEqual(response.status_code, 400)
                self.assertIn(b"Enter a valid", response.data)
        with self.client.get("/admin/qr.png") as response:
            self.assertEqual(response.data, original)
        self.assertEqual(self.client.get("/api/photos").status_code, 200)
        self.assertEqual(self.upload().status_code, 201)

    def test_local_website_url_warning_follows_saved_address(self):
        self.login()
        self.client.get("/admin")
        for value in ("http://localhost:8088", "http://127.0.0.1:8088", "http://[::1]:8088/"):
            response = self.client.post("/admin/site-url", data={"csrf": self.token(), "site_url": value})
            self.assertEqual(response.status_code, 302)
            self.assertIn(b"This QR code points to this computer only", self.client.get("/admin").data)
            self.assertIn(b"Save a guest-accessible Website URL", self.client.get("/admin/print").data)
        response = self.client.post("/admin/site-url", data={"csrf": self.token(), "site_url": "http://192.168.1.50:8088/"})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(b"This QR code points to this computer only", self.client.get("/admin").data)
        self.assertIn(b"http://192.168.1.50:8088", self.client.get("/admin/print").data)

    def test_guest_code_protects_uploads_and_previews(self):
        self.app.config["GUEST_CODE"] = "celebrate"
        self.assertEqual(self.client.get("/api/photos").status_code, 403)
        self.assertEqual(self.upload().status_code, 403)
        response = self.client.post("/unlock", data={"csrf": self.token(), "password": "celebrate"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.upload().status_code, 201)
        guest = self.app.test_client()
        photo_id = self.client.get("/api/photos").json["photos"][0]["id"]
        self.assertEqual(guest.get(f"/photos/{photo_id}/preview").status_code, 403)

    def test_login_rate_limit(self):
        for _ in range(10):
            self.assertEqual(self.client.post("/admin/login", data={"csrf": self.token(), "password": "wrong"}).status_code, 401)
        self.assertEqual(self.client.post("/admin/login", data={"csrf": self.token(), "password": "wrong"}).status_code, 429)

    def test_heic_support(self):
        response = self.upload(self.image("HEIF"), "iphone.heic")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(self.client.get("/api/photos").json["photos"]), 1)

    def test_standard_jpeg_filename(self):
        self.assertEqual(self.upload(filename="IMG_0130.jpeg").status_code, 201)

    def test_phone_mpo_jpeg_preserves_original_and_previews_primary_image(self):
        stream = io.BytesIO()
        primary = Image.new("RGB", (120, 80), "red")
        auxiliary = Image.new("RGB", (30, 20), "gray")
        primary.save(stream, "MPO", save_all=True, append_images=[auxiliary])
        original = stream.getvalue()
        stream.seek(0)
        with Image.open(stream) as image:
            self.assertEqual(image.format, "MPO")
            self.assertEqual(image.n_frames, 2)
        response = self.upload(io.BytesIO(original), "IMG_0130.jpeg")
        self.assertEqual(response.status_code, 201, response.json)
        photo_id = response.json["id"]
        self.assertEqual((Path(self.folder.name) / "originals" / f"{photo_id}.jpg").read_bytes(), original)
        with self.client.get(f"/photos/{photo_id}/preview") as response:
            with Image.open(io.BytesIO(response.data)) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertEqual(image.size, (120, 80))
                red, green, blue = image.getpixel((60, 40))
                self.assertGreater(red, 240)
                self.assertLess(green, 15)
                self.assertLess(blue, 15)
        self.assertEqual(len(self.client.get("/api/photos").json["photos"]), 1)

    def test_gallery_pagination(self):
        for _ in range(26):
            self.assertEqual(self.upload().status_code, 201)
        first = self.client.get("/api/photos").json
        second = self.client.get("/api/photos?page=2").json
        self.assertEqual(len(first["photos"]), 24)
        self.assertTrue(first["has_more"])
        self.assertEqual(len(second["photos"]), 2)
        self.assertFalse(second["has_more"])
        self.assertFalse(set(p["id"] for p in first["photos"]) & set(p["id"] for p in second["photos"]))

    def test_filename_cannot_escape_data_folder(self):
        self.assertEqual(self.upload(filename="../../outside.jpg").status_code, 201)
        files = list((Path(self.folder.name) / "originals").iterdir())
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0].name, r"^[a-f0-9]{32}\.jpg$")

    def storage_post(self, action, folder=".", **extra):
        return self.client.post("/admin/storage", data={"csrf": self.token(), "action": action, "folder": folder, **extra})

    def test_storage_picker_requires_host_login_and_csrf(self):
        self.assertEqual(self.client.get("/admin/storage").status_code, 302)
        self.assertEqual(self.storage_post("select").status_code, 302)
        self.login()
        self.client.get("/admin/storage")
        self.assertEqual(self.client.post("/admin/storage", data={"action": "select", "folder": "."}).status_code, 400)
        self.assertEqual(self.client.get("/admin/storage").status_code, 200)

    def test_storage_change_preserves_old_photos_and_survives_restart(self):
        old = self.upload().json["id"]
        self.login()
        self.client.get("/admin/storage")
        root = Path(self.folder.name) / "photo-folders"
        for name in ("Ceremony", "Reception"):
            response = self.storage_post("create", name=name)
            self.assertEqual(response.status_code, 302)
            self.assertTrue((root / name).is_dir())
            self.assertEqual(self.client.get(response.location).status_code, 200)
        self.assertEqual(self.storage_post("select", "Ceremony").status_code, 302)
        ceremony = self.upload().json["id"]
        self.assertTrue((root / "Ceremony" / "originals" / f"{ceremony}.jpg").is_file())
        self.assertEqual(self.storage_post("select", "Reception").status_code, 302)
        reception = self.upload().json["id"]
        self.assertTrue((root / "Reception" / "originals" / f"{reception}.jpg").is_file())
        for photo_id in (old, ceremony, reception):
            with self.client.get(f"/photos/{photo_id}/preview") as response:
                self.assertEqual(response.status_code, 200)
            with self.client.get(f"/photos/{photo_id}/original") as response:
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.data.startswith(b"\xff\xd8"))
        restarted = create_app(self.config).test_client()
        restarted.get("/")
        new = self.upload(client=restarted).json["id"]
        self.assertTrue((root / "Reception" / "originals" / f"{new}.jpg").is_file())
        self.assertTrue((Path(self.folder.name) / "originals" / f"{old}.jpg").is_file())
        self.assertEqual(len(restarted.get("/api/photos").json["photos"]), 4)

    def test_storage_picker_blocks_traversal_files_and_symlinks(self):
        self.login()
        self.client.get("/admin/storage")
        root = Path(self.folder.name) / "photo-folders"
        (root / "file.txt").write_text("Not a folder")
        with tempfile.TemporaryDirectory() as external:
            (root / "linked").symlink_to(external, target_is_directory=True)
            (root / "Allowed").mkdir()
            (root / "Allowed" / "escape").symlink_to(external, target_is_directory=True)
            for forbidden in ("..", "../originals", external, "linked", "Allowed/escape", "originals", ".hidden", "folder\\outside"):
                with self.subTest(folder=forbidden):
                    self.assertEqual(self.storage_post("select", forbidden).status_code, 400)
                    self.assertEqual(self.client.get("/admin/storage", query_string={"folder": forbidden}).status_code, 400)
            self.assertEqual(self.storage_post("select", "file.txt").status_code, 404)
            self.assertEqual(self.storage_post("select", "missing").status_code, 404)
            page = self.client.get("/admin/storage").data
            self.assertNotIn(b">linked<", page)
            self.assertNotIn(b"file.txt", page)
            self.assertEqual(list(Path(external).iterdir()), [])

    def test_storage_permission_failure_keeps_previous_destination(self):
        self.login()
        self.client.get("/admin/storage")
        self.storage_post("create", name="Restricted")
        with patch("app.tempfile.TemporaryFile", side_effect=PermissionError("Read-only NAS folder")):
            response = self.storage_post("select", "Restricted")
        self.assertEqual(response.status_code, 503)
        photo_id = self.upload().json["id"]
        self.assertTrue((Path(self.folder.name) / "originals" / f"{photo_id}.jpg").is_file())
        self.assertIn(b"Original app data folder", self.client.get("/admin/storage").data)

    def test_storage_folder_creation_and_switching_back(self):
        self.login()
        self.client.get("/admin/storage")
        for name in ("../escape", "/absolute", ".hidden", "previews", "temporary", "", "a" * 81):
            self.assertEqual(self.storage_post("create", name=name).status_code, 400)
        self.assertEqual(self.storage_post("create", name="Wedding & friends").status_code, 302)
        self.assertEqual(self.storage_post("create", name="Wedding & friends").status_code, 409)
        self.assertEqual(self.storage_post("select", "Wedding & friends").status_code, 302)
        self.assertIn(b"Wedding &amp; friends", self.client.get("/admin/storage").data)
        self.assertEqual(self.storage_post("select", "").status_code, 302)
        photo_id = self.upload().json["id"]
        self.assertTrue((Path(self.folder.name) / "originals" / f"{photo_id}.jpg").is_file())

    def test_legacy_database_migrates_without_moving_photos(self):
        photo_id = self.upload().json["id"]
        conn = sqlite3.connect(Path(self.folder.name) / "album.sqlite3")
        with conn:
            conn.execute("ALTER TABLE photos DROP COLUMN folder")
            conn.execute("ALTER TABLE photos DROP COLUMN deleted_at")
            conn.execute("DELETE FROM settings WHERE key='photo_folder'")
        conn.close()
        restarted = create_app(self.config).test_client()
        restarted.get("/")
        self.assertEqual(restarted.get("/api/photos").json["photos"][0]["id"], photo_id)
        with restarted.get(f"/photos/{photo_id}/preview") as response:
            self.assertEqual(response.status_code, 200)
        newer = self.upload(client=restarted).json["id"]
        for item in (photo_id, newer):
            self.assertTrue((Path(self.folder.name) / "originals" / f"{item}.jpg").is_file())

    def test_separate_nas_mount_is_used_for_every_upload_file(self):
        old = self.upload().json["id"]
        with tempfile.TemporaryDirectory() as mounted_folder:
            app = create_app({**self.config, "PHOTO_STORAGE_ROOT": mounted_folder, "PHOTO_STORAGE_LABEL": "/NAS/Wedding photos"})
            host = app.test_client()
            host.get("/admin/login")
            host.post("/admin/login", data={"csrf": self.token(host), "password": "test-host-password"})
            host.get("/admin/storage")
            response = host.post("/admin/storage", data={"csrf": self.token(host), "action": "select", "folder": "."})
            self.assertEqual(response.status_code, 302)
            photo_id = self.upload(client=host).json["id"]
            self.assertTrue((Path(mounted_folder) / "originals" / f"{photo_id}.jpg").is_file())
            self.assertTrue((Path(mounted_folder) / "previews" / f"{photo_id}.jpg").is_file())
            self.assertEqual(list((Path(mounted_folder) / "temporary").iterdir()), [])
            for page in ("/admin/storage", "/admin"):
                rendered = host.get(page).data
                self.assertIn(str(Path(mounted_folder).resolve()).encode(), rendered)
                self.assertNotIn(b"/NAS/Wedding photos", rendered)
            with host.get(f"/photos/{old}/preview") as response:
                self.assertEqual(response.status_code, 200)
            with host.get(f"/photos/{photo_id}/original") as response:
                self.assertEqual(response.status_code, 200)

    def test_admin_photo_manager_works_with_guest_gallery_off(self):
        photo_id = self.upload(filename="wedding.jpeg").json["id"]
        self.login()
        self.client.get("/admin")
        self.client.post("/admin", data={"csrf": self.token(), "uploads_enabled": "on"})
        response = self.client.get("/admin/photos")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"wedding.jpeg", response.data)
        self.assertIn(b"A guest &lt;script&gt;", response.data)
        self.assertIn(b"Delete photo", response.data)
        self.assertIn(b"Manage photos", self.client.get("/admin").data)
        with self.client.get(f"/photos/{photo_id}/preview") as response:
            self.assertEqual(response.status_code, 200)
        guest = self.app.test_client()
        self.assertEqual(guest.get("/api/photos").status_code, 403)

    def test_photo_delete_requires_explicit_confirmation(self):
        photo_id = self.upload().json["id"]
        self.login()
        self.client.get("/admin")
        response = self.client.get(f"/admin/photos/{photo_id}/delete")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Yes, delete photo", response.data)
        self.assertIn(b"Cancel", response.data)
        self.assertEqual(len(self.client.get("/api/photos").json["photos"]), 1)
        self.assertEqual(self.delete(photo_id, confirm=False).status_code, 400)
        self.assertEqual(len(self.client.get("/api/photos").json["photos"]), 1)
        self.assertEqual(self.delete(photo_id).status_code, 302)
        self.assertEqual(len(self.client.get("/api/photos").json["photos"]), 0)

    def test_deleted_photo_hidden_from_guests_and_files_preserved(self):
        original = self.image().getvalue()
        photo_id = self.upload(io.BytesIO(original)).json["id"]
        self.login()
        self.client.get("/admin")
        self.assertEqual(self.delete(photo_id).status_code, 302)
        guest = self.app.test_client()
        self.assertEqual(guest.get("/api/photos").json["photos"], [])
        self.assertEqual(guest.get(f"/photos/{photo_id}/preview").status_code, 404)
        self.assertEqual(guest.get(f"/photos/{photo_id}/original").status_code, 404)
        self.assertNotIn(photo_id.encode(), self.client.get("/admin/photos").data)
        trash = self.client.get("/admin/photos?view=trash")
        self.assertIn(photo_id.encode(), trash.data)
        self.assertIn(b"Restore photo", trash.data)
        self.assertEqual((Path(self.folder.name) / "originals" / f"{photo_id}.jpg").read_bytes(), original)
        self.assertTrue((Path(self.folder.name) / "previews" / f"{photo_id}.jpg").is_file())
        with self.client.get(f"/photos/{photo_id}/original") as response:
            self.assertEqual(response.data, original)

    def test_delete_and_restore_are_persistent_and_idempotent(self):
        photo_id = self.upload().json["id"]
        self.login()
        self.client.get("/admin")
        self.assertEqual(self.delete(photo_id).status_code, 302)
        # Simulate a photo that has already been in Trash for some time.
        with closing(sqlite3.connect(Path(self.folder.name) / "album.sqlite3")) as conn:
            conn.execute("UPDATE photos SET deleted_at=1001 WHERE id=?", (photo_id,))
            conn.commit()
        self.assertEqual(self.delete(photo_id).status_code, 302)
        with closing(sqlite3.connect(Path(self.folder.name) / "album.sqlite3")) as conn:
            self.assertEqual(conn.execute("SELECT deleted_at FROM photos WHERE id=?", (photo_id,)).fetchone()[0], 1001)
        restarted = create_app(self.config).test_client()
        self.assertEqual(restarted.get("/api/photos").json["photos"], [])
        restarted.get("/admin/login")
        restarted.post("/admin/login", data={"csrf": self.token(restarted), "password": "test-host-password"})
        self.assertIn(photo_id.encode(), restarted.get("/admin/photos?view=trash").data)
        for _ in range(2):
            self.assertEqual(restarted.post(f"/admin/photos/{photo_id}/restore", data={"csrf": self.token(restarted)}).status_code, 302)
        guest = self.app.test_client()
        self.assertEqual(guest.get("/api/photos").json["photos"][0]["id"], photo_id)
        with guest.get(f"/photos/{photo_id}/preview") as response:
            self.assertEqual(response.status_code, 200)
        self.assertNotIn(photo_id.encode(), restarted.get("/admin/photos?view=trash").data)
        self.assertEqual(len(create_app(self.config).test_client().get("/api/photos").json["photos"]), 1)

    def test_photo_management_requires_host_and_csrf(self):
        photo_id = self.upload().json["id"]
        self.assertEqual(self.client.get("/admin/photos").status_code, 302)
        self.assertEqual(self.client.get(f"/admin/photos/{photo_id}/delete").status_code, 302)
        self.assertEqual(self.delete(photo_id).status_code, 302)
        self.assertEqual(self.client.post(f"/admin/photos/{photo_id}/restore", data={"csrf": self.token()}).status_code, 302)
        self.assertEqual(len(self.client.get("/api/photos").json["photos"]), 1)
        self.login()
        self.client.get("/admin")
        self.assertEqual(self.client.post(f"/admin/photos/{photo_id}/delete", data={"confirm": "delete"}).status_code, 400)
        self.assertEqual(self.client.post(f"/admin/photos/{photo_id}/restore").status_code, 400)
        self.assertEqual(self.client.get(f"/admin/photos/{photo_id}/restore").status_code, 405)
        self.assertEqual(len(self.client.get("/api/photos").json["photos"]), 1)
        self.assertEqual(self.delete("unknown-photo").status_code, 404)
        self.assertEqual(self.client.post("/admin/photos/unknown-photo/restore", data={"csrf": self.token()}).status_code, 404)

    def test_trash_keeps_storage_quota_and_missing_files_cannot_restore(self):
        photo_id = self.upload().json["id"]
        with closing(sqlite3.connect(Path(self.folder.name) / "album.sqlite3")) as conn:
            stored_size = conn.execute("SELECT size FROM photos WHERE id=?", (photo_id,)).fetchone()[0]
        self.login()
        self.client.get("/admin")
        self.delete(photo_id)
        self.app.config["MAX_STORAGE_GB"] = (stored_size * 1.5) / 1024**3
        self.assertEqual(self.upload().status_code, 507)
        (Path(self.folder.name) / "previews" / f"{photo_id}.jpg").unlink()
        response = self.client.post(f"/admin/photos/{photo_id}/restore", data={"csrf": self.token()})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.client.get("/api/photos").json["photos"], [])
        self.assertIn(photo_id.encode(), self.client.get("/admin/photos?view=trash").data)

    def test_delete_from_selected_folder_does_not_affect_other_photos(self):
        legacy = self.upload().json["id"]
        self.login()
        self.client.get("/admin/storage")
        self.storage_post("create", name="Wedding")
        self.storage_post("select", "Wedding")
        selected = self.upload().json["id"]
        self.assertEqual(self.delete(selected).status_code, 302)
        self.assertEqual([photo["id"] for photo in self.client.get("/api/photos").json["photos"]], [legacy])
        root = Path(self.folder.name) / "photo-folders" / "Wedding"
        self.assertTrue((root / "originals" / f"{selected}.jpg").is_file())
        self.assertTrue((Path(self.folder.name) / "originals" / f"{legacy}.jpg").is_file())
        self.assertEqual(self.client.post(f"/admin/photos/{selected}/restore", data={"csrf": self.token()}).status_code, 302)
        self.assertEqual(len(self.client.get("/api/photos").json["photos"]), 2)

    def test_photo_manager_pagination_and_empty_states(self):
        self.login()
        self.client.get("/admin")
        self.assertIn(b"Your first memory is on its way", self.client.get("/admin/photos").data)
        self.assertIn(b"Nothing in Trash", self.client.get("/admin/photos?view=trash").data)
        ids = [self.upload(filename=f"memory-{index}.jpg").json["id"] for index in range(26)]
        self.delete(ids[0])
        first = self.client.get("/admin/photos")
        second = self.client.get("/admin/photos?page=2")
        self.assertEqual(len(re.findall(rb"\bdata-delete-photo\b", first.data)), 24)
        self.assertEqual(len(re.findall(rb"\bdata-delete-photo\b", second.data)), 1)
        self.assertNotIn(ids[0].encode(), first.data + second.data)
        self.assertIn(b"Page 2 of 2", second.data)
        self.assertIn(b"Page 2 of 2", self.client.get("/admin/photos?page=999").data)
        self.assertEqual(self.client.get("/admin/photos?view=invalid").status_code, 400)
        self.assertEqual(self.client.get("/admin/photos?page=invalid").status_code, 400)
        self.assertEqual(self.client.get("/admin/photos?page=1000001").status_code, 400)
        self.assertIn(ids[0].encode(), self.client.get("/admin/photos?view=trash").data)


if __name__ == "__main__":
    unittest.main()
