"""Exercise a real running container. Used by CI; creates photos in the test album."""
import http.cookiejar
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

from PIL import Image


def main(base_url):
    client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def get(path):
        with client.open(base_url + path, timeout=30) as response:
            return response.read()

    def csrf(path="/"):
        return re.search(rb'name="csrf-token" content="([^"]+)"', get(path)).group(1).decode()

    def post(path, token, **fields):
        request = urllib.request.Request(base_url + path, data=urllib.parse.urlencode({"csrf": token, **fields}).encode())
        with client.open(request, timeout=30) as response:
            return response.read()

    image = io.BytesIO()
    Image.effect_noise((1200, 1600), 90).convert("RGB").save(
        image, "MPO", save_all=True, quality=95, append_images=[Image.new("RGB", (60, 80), "gray")],
    )
    original = image.getvalue()
    assert len(original) > 512 * 1024, "Fixture must exercise streamed multipart parsing"

    def upload(token):
        boundary = uuid.uuid4().hex
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="phone.jpeg"\r\n'
            f'Content-Type: image/jpeg\r\n\r\n'
        ).encode() + original + f'\r\n--{boundary}--\r\n'.encode()
        request = urllib.request.Request(base_url + "/api/upload", data=body, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}", "X-CSRF-Token": token,
        })
        with client.open(request, timeout=60) as response:
            assert response.status == 201
            return json.load(response)["id"]

    def guest_denied(path, status=403):
        guest = urllib.request.build_opener()
        try:
            guest.open(base_url + path, timeout=30).close()
        except urllib.error.HTTPError as error:
            try:
                assert error.code == status, f"Expected {status}, got {error.code}"
            finally:
                error.close()
        else:
            raise AssertionError(f"Guest unexpectedly accessed {path}")

    token = csrf()
    first = upload(token)
    guest_denied(f"/photos/{first}/original")
    post("/admin/login", token, password="container-smoke-only")
    token = csrf("/admin/storage")
    qr_before = get("/admin/qr.png")
    post("/admin/site-url", token, site_url="https://weddingphotos.example.com/")
    assert get("/admin/qr.png") != qr_before
    assert b"https://weddingphotos.example.com" in get("/admin/print")
    for layout in ("bookmark", "card-3x5", "card-4x6", "tent-3x5", "tent-4x6"):
        printed = get("/admin/print?format=" + layout + "&paper=card")
        assert b"https://weddingphotos.example.com" in printed
        assert b"print-artwork" in printed
    assert b".compact-face" in get("/static/print.css")
    post("/admin/storage", token, action="create", folder=".", name="CI wedding")
    post("/admin/storage", token, action="select", folder="CI wedding")
    second = upload(token)
    for photo_id in (first, second):
        assert get(f"/photos/{photo_id}/original") == original
        with Image.open(io.BytesIO(get(f"/photos/{photo_id}/preview"))) as preview:
            assert preview.format == "JPEG"
            assert not preview.getexif()
    assert len(json.loads(get("/api/photos"))["photos"]) == 2
    assert b"Yes, delete photo" in get(f"/admin/photos/{first}/delete")
    assert len(json.loads(get("/api/photos"))["photos"]) == 2
    post(f"/admin/photos/{first}/delete", token, confirm="delete")
    assert len(json.loads(get("/api/photos"))["photos"]) == 1
    guest_denied(f"/photos/{first}/preview", status=404)
    assert get(f"/photos/{first}/original") == original
    assert first.encode() in get("/admin/photos?view=trash")
    post(f"/admin/photos/{first}/restore", token)
    assert len(json.loads(get("/api/photos"))["photos"]) == 2
    post("/admin", token, uploads_enabled="on")
    guest_denied("/api/photos")
    guest_denied(f"/photos/{second}/preview")
    assert len(json.loads(get("/api/photos"))["photos"]) == 2
    assert b"phone.jpeg" in get("/admin/photos")
    print("Container verified: uploads, originals, QR updates, storage selection, gallery privacy, and confirmed photo deletion/restoration.")


if __name__ == "__main__":
    main(sys.argv[1].rstrip("/"))
