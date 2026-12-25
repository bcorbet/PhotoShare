# Through Your Eyes · Wedding PhotoShare

A self-hosted wedding photo album for **Lindsay & Dylon · January 23, 2027**. Guests scan a table-card QR code, open the mobile-friendly website, and upload photos without creating accounts. Photos stay on your NAS. No paid photo-sharing service, external fonts, analytics, or cloud image storage.

## Included

- Multiple-photo selection, drag and drop, upload progress, optional name and note, and retry of failed files.
- JPG (including multi-image phone JPEGs detected as MPO), PNG, WebP, and iPhone HEIC support. Videos are not supported in this version.
- Original files preserved, plus smaller, correctly oriented JPEG previews without EXIF location metadata.
- Shared gallery with full-screen previews. **Hosts can turn the guest gallery on or off in admin settings**, and can also pause uploads. Both switches survive restarts.
- Password-protected host dashboard, individual original downloads, QR image download, and printable table cards with an “I spy” photo checklist.
- Optional wedding access code, upload limits, storage cap, login throttling, CSRF protection, and a non-root Docker container.
- SQLite metadata and files in one persistent data folder. No separate database server.

## Start on your NAS with Docker Compose

Requires Docker with the Compose plugin on a Linux x86-64 or ARM64 NAS. From a checkout of this folder:

```sh
cp .env.example .env
```

Edit `.env`:

1. Set `ADMIN_PASSWORD` to a long, unique password. The container will not start with an empty password.
2. Set `SITE_URL` to the **exact address guests can reach**, such as `https://photos.yourdomain.com`. This determines the printed QR code. Use a dedicated hostname at `/`, not a URL subpath.
3. Set `PHOTO_DATA_PATH` to a local NAS folder if desired, such as `/volume1/docker/wedding-photos/data`.
4. Set `GUEST_CODE` if you want to restrict the album to guests who know a code. Without a code, anyone with the URL can upload and, if enabled, see the gallery.
5. For HTTPS, set `COOKIE_SECURE=true`.

Prepare the data folder. The container runs as UID/GID **1000:1000**, so grant that account read/write permission using your NAS permissions UI, or on a Linux NAS:

```sh
mkdir -p data
sudo chown 1000:1000 data
docker compose up -d --build
```

If using a different `PHOTO_DATA_PATH`, prepare that directory instead. Use NAS ACLs or adjust the Dockerfile UID/GID if your NAS uses a different account. Keep this folder writable only by trusted NAS accounts.

Open `http://YOUR-NAS-IP:8080`, then `/admin` to sign in with `ADMIN_PASSWORD`. Toggle the guest gallery, view photos, and print your table cards there. The guest gallery starts enabled. Turn it off before sharing if you want a private collection.

To update after pulling changes:

```sh
docker compose up -d --build
```

`docker compose down` stops the service; the bind-mounted data folder remains intact. Never delete that folder to update the app.

## Reach the album from guests’ phones

A QR code is just a link; it does not make your NAS accessible from outside your network. Use your NAS HTTPS reverse proxy with a dedicated hostname and valid TLS certificate, forwarding to port 8080. A LAN address works only while guests are on the same reachable Wi-Fi. Keep the NAS management interface private.

At the reverse proxy, allow request bodies at least **32 MB** for the default 30 MB photo limit, and a request timeout of **180 seconds**. For nginx, the relevant settings are `client_max_body_size 32m;` and `proxy_read_timeout 180s;`. Configure equivalent limits in your NAS UI. If increasing `MAX_FILE_MB`, increase the proxy body limit too. Forward the original host header. This app does not trust forwarded client-IP headers: by default, login/upload rate limits are shared by requests arriving from the same proxy IP. The upload allowance is 300 files per 15 minutes per source IP; size this deployment and test it with your expected guest traffic before the wedding.

Before printing, set `SITE_URL`, recreate the container, and scan the code with a phone **on cellular data**. Verify upload and gallery access. The dashboard warns if the code still points to localhost. Print at 100% scale on Letter or A4, and cut along the card edges. The two panels are separate cards; place them together or use them as artwork for the front and back.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `ADMIN_PASSWORD` | Empty, admin disabled | Host login; required by Compose |
| `SITE_URL` | `http://localhost:8080` | Guest-accessible root URL encoded in QR |
| `COUPLE_NAMES` | `Lindsay & Dylon` | Display names |
| `WEDDING_DATE` | `January 23, 2027` | Display date |
| `PORT` | `8080` | Host listening port |
| `PHOTO_DATA_PATH` | `./data` | NAS bind-mount path, Compose only |
| `DATA_DIR` | `./data` locally; `/data` in Docker | Application storage directory |
| `GUEST_CODE` | Empty | Optional guest code |
| `COOKIE_SECURE` | `false` | Require HTTPS for session cookies |
| `MAX_FILE_MB` | `30` | Maximum original file size |
| `MAX_STORAGE_GB` | `20` | Combined tracked originals + preview cap |

The monogram, names, date, and printed first-dance prompt follow the configured couple names and wedding date. Change the environment variables to reuse the app for another celebration.

## Local development

Use Python 3.14 (matching Docker) and a virtual environment:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
ADMIN_PASSWORD='choose-a-local-password' .venv/bin/python app.py
```

Open `http://localhost:8080`. The local command reads environment variables; `.env` is read automatically by **Docker Compose**, not by `app.py`. Set variables in your shell for local development. With no `ADMIN_PASSWORD`, uploads work but the host dashboard is disabled.

```sh
.venv/bin/python -m unittest discover -s tests -v
```

## Data and backups

```text
data/
  album.sqlite3       # Names, notes, settings, upload sizes
  album.sqlite3-wal   # SQLite may create sidecar files while running
  .session-key        # Persistent cookie-signing secret; keep private
  originals/          # Untouched uploaded originals, UUID filenames
  previews/           # Browser-friendly JPEGs, stripped of EXIF
  temporary/          # In-progress uploads
```

Back up the **whole data directory**, preferably with the container stopped for a consistent copy. Originals retain camera metadata, including location when present. Only hosts can download originals through the app; guests see previews when the gallery is enabled. Turning the gallery off blocks future gallery and preview requests, but cannot revoke photos someone already saved. The storage cap covers committed photo files, not database files or concurrent uploads; leave extra free NAS space. Interrupted processes may leave temporary or orphaned files, which count toward actual disk use even though not in the tracked cap.

Host passwords and optional guest codes are deployment secrets. Changing one does not invalidate existing sessions. To invalidate all sessions, stop the app, delete `data/.session-key`, and restart. Uploaded names/notes are guest-provided and shown without moderation when the gallery is on. Hosts can pause uploads or hide the gallery. Photo deletion, bulk ZIP downloads, deduplication, and video uploads are not implemented in this initial release; originals can be copied directly from the NAS.

## Git and sharing

This repository is intended to hold application code and deployment templates. `.env`, uploaded photos, the database, and `.venv` are excluded from Git and the Docker build context. Review changes before committing:

```sh
git add .
git commit -m "Create self-hosted wedding photo album"
```

Create an empty private or public repository on your Git host, then use its supplied remote URL:

```sh
git remote add origin YOUR_REPOSITORY_URL
git push -u origin main
```

No remote repository or deployment is created automatically. Code is MIT licensed; uploaded photos remain their owners’ content.

## Implementation references

Built with [Flask’s bounded file upload handling](https://flask.palletsprojects.com/en/stable/patterns/fileuploads/), [Pillow image processing](https://pillow.readthedocs.io/en/stable/reference/ImageOps.html), and [Gunicorn](https://gunicorn.org/reference/settings/).
