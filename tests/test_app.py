import io
from pathlib import Path
import tempfile
import unittest

from PIL import Image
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


if __name__ == "__main__":
    unittest.main()
