# PhotoShare · Through Your Eyes

A self-hosted wedding photo album for **Lindsay & Dylon · January 23, 2027**. Guests scan a table-card QR code, open the mobile-friendly website, and upload photos without creating accounts. Photos stay on your NAS. No paid photo-sharing service, external fonts, analytics, or cloud image storage.

## Included

- Multiple-photo selection, drag and drop, upload progress, optional name and note, and retry of failed files.
- JPG (including multi-image phone JPEGs detected as MPO), PNG, WebP, and iPhone HEIC support. Videos are not supported in this version.
- Original files preserved, plus smaller, correctly oriented JPEG previews without EXIF location metadata.
- Shared gallery with full-screen previews. **Hosts can turn the guest gallery on or off in admin settings**, and can also pause uploads. Both switches survive restarts.
- Password-protected host dashboard, individual original downloads, QR image download, and printable table cards with an “I spy” photo checklist.
- Admin folder picker to browse/create a NAS photo folder and choose where new uploads are saved. Existing photos keep their locations and stay in the gallery.
- Host photo manager with previews, original downloads, confirmed deletion to Trash, and restoration. Available even when the guest gallery is off.
- Optional wedding access code, upload limits, storage cap, login throttling, CSRF protection, and a non-root Docker container.
- SQLite metadata in a persistent app data folder, plus a selectable NAS photo library. No separate database server.

## Deploy a prebuilt image in Dockhand

The registry image name is `ghcr.io/bcorbet/photoshare:latest`. It is built by the **Build and publish container** GitHub Actions workflow after app tests and a real Docker smoke test pass. Main-branch builds update `latest`; every build also gets an immutable `sha-<12-character-commit>` tag. Pushing a `v1.0.0` tag publishes `:1.0.0`. Images are built for Linux AMD64 and ARM64; the Docker smoke test runs on AMD64 with UID/GID `999:10`.

In Dockhand, create a regular/local stack and paste the contents of [`compose.image.yaml`](compose.image.yaml). No Git checkout, build context, or Dockerfile is needed on the NAS. Add these stack variables for the UGREEN deployment:

```env
PUID=999
PGID=10
PORT=8088
PHOTO_DATA_PATH=/volume2/docker/photoshare/data
PHOTO_LIBRARY_PATH=/volume1/Media/PhotoShare
SITE_URL=https://weddingphotos.corbet4.com
COOKIE_SECURE=false
```

Add `ADMIN_PASSWORD` as a secret in Dockhand. Optional settings such as `GUEST_CODE`, `COUPLE_NAMES`, `WEDDING_DATE`, and the upload/storage limits work the same way as with a source build. `COOKIE_SECURE=false` allows the initial LAN HTTP test; change it to `true` and recreate the container once Caddy serves the public HTTPS address. The `user` entry in the Compose file applies the `PUID`/`PGID` values; environment variables alone do not change the image's runtime user.

The first image must finish publishing before the NAS can pull it. GitHub creates new container packages as private, even if their source repository is public. For anonymous pulls, open the `photoshare` package under the `bcorbet` account, choose **Package settings → Change visibility → Public**, and confirm. Package visibility is independent of the source repository's visibility. For a private image instead, configure the `ghcr.io` registry in Dockhand with your GitHub username and a token with `read:packages` access. Never put registry tokens or passwords in the Compose file or Git repository.

When replacing an existing Git-built deployment, stop the previous stack first so the port is free and only one instance uses the data directory. Keep both NAS bind-mount paths, the container UID/GID, and the admin password unchanged. Deploy the local image stack and verify `/healthz`, guest uploads, and host access. This keeps the database, session key, settings, and existing photos. The new stack may use a different name. Folder permissions still need to allow the selected NAS account to write.

For updates, pull the new image and recreate/redeploy the container in Dockhand. Keep both NAS data folders. A restart alone keeps using the old image. Use a version or SHA tag instead of `latest` when you want to hold a tested release for the wedding.

## Build from source on your NAS

Requires Docker with the Compose plugin on a Linux x86-64 or ARM64 NAS. From a checkout of this folder:

```sh
cp .env.example .env
```

Edit `.env`:

1. Set `ADMIN_PASSWORD` to a long, unique password. The container will not start with an empty password.
2. Set `SITE_URL` to the initial address guests can reach, such as `https://photos.yourdomain.com`. Hosts can later change **Website URL** in the admin dashboard; a saved admin value takes precedence over this environment default. Use a dedicated hostname at `/`, not a URL subpath.
3. Set `PHOTO_DATA_PATH` to an app data folder, such as `/volume1/docker/wedding-photos/data`. This holds the database, settings, and photos saved before a library folder is selected.
4. Set `PHOTO_LIBRARY_PATH` to the **parent NAS folder you want to browse in admin**, such as `/volume1/WeddingPhotos`. Use a separate folder from the app data directory. You can choose/create subfolders within this parent after signing in.
5. Set `GUEST_CODE` if you want to restrict the album to guests who know a code. Without a code, anyone with the URL can upload and, if enabled, see the gallery.
6. For HTTPS, set `COOKIE_SECURE=true`.
7. Set `PUID` and `PGID` to the numeric UID/GID of the NAS account that has read/write access to both storage folders. For example, if your NAS account is UID 999 and GID 10, set `PUID=999` and `PGID=10`.

Prepare both folders. The container runs as UID/GID **1000:1000** by default; Compose's `user` setting overrides this with your `PUID` and `PGID`. Grant the selected account read/write permission using your NAS permissions UI, or on a Linux NAS with the default paths and default identity:

```sh
mkdir -p data photos
sudo chown 1000:1000 data photos
docker compose up -d --build
```

If using custom paths or IDs, use those directories and IDs instead. Keep these folders writable only by trusted NAS accounts. Existing subfolders selected in admin must also allow read/write access. `PUID`/`PGID` are Compose substitution variables for the `user` field: merely passing them as environment variables to an image does not change its runtime identity. With a standalone `docker run`, use `--user UID:GID` instead.

In Dockhand, add `PUID` and `PGID` to the **stack environment variables**, then pull/sync the latest Git stack and redeploy so the updated Compose file recreates the container with the selected identity. A restart alone does not apply a changed container user. If the dedicated app data folder was previously assigned to another UID/GID, correct its ownership to match; avoid recursively changing ownership of an existing shared picture library.

Open `http://YOUR-NAS-IP:8080`, then `/admin` to sign in with `ADMIN_PASSWORD`. Toggle the guest gallery, view photos, and print your table cards there. The guest gallery starts enabled. Turn it off before sharing if you want a private collection.

To update after pulling changes:

```sh
docker compose up -d --build
```

`docker compose down` stops the service; the bind-mounted data folder remains intact. Never delete that folder to update the app.

## Review and delete photos in admin

Open **Admin → Manage photos** to browse the collection, open larger previews, and download originals. The manager is host-only and works even when the guest gallery is disabled. Album and Trash are paginated separately.

Click **Delete photo** to open a confirmation showing the selected photo and filename. Click **Yes, delete photo** to remove it from the album, or **Cancel** to leave it alone. Without JavaScript, the same link opens a separate confirmation page. A GET request or an unconfirmed POST never deletes a photo. All changes require a host session and a CSRF token.

Deletion moves the photo into the app's **Trash**. It disappears from guest listings and subsequent guest requests for its preview are blocked, including a previously known preview URL. Hosts can still review and download it in Trash, then click **Restore photo** to return it to the album. Already downloaded or displayed copies cannot be revoked.

Trash is recoverable: the original files, preview files, name, and note remain in their current NAS folders; only their album status changes. They still count toward the storage cap. Nothing is automatically purged, and permanent deletion/freeing disk space is not implemented in the admin UI. Deletion/restoration status survives restarts and image updates. The database upgrades automatically for existing albums without moving any photos.

## Choose where photos are saved

In **Admin → Photo storage → Choose photo folder**:

1. Browse into an existing folder, or enter a new folder name and click **Create folder**.
2. Click **Save new photos here**. The app checks that it can create/write its photo subfolders before saving the setting.
3. Future uploads go into that folder’s `originals/` and `previews/` subfolders. In-progress uploads may finish in the previously selected folder.

The selection persists across restarts. Existing photos stay in their original folders and remain accessible in the gallery and host downloads. You can switch back using **Use original app data folder**. Choosing an existing NAS folder does not import unrelated photos from that folder into the album.

The picker displays container paths, such as `/photos / Lindsay and Dylon Wedding`; Docker maps these to the NAS folder on the left side of the volume mapping. For example, `/volume1/Media/PhotoShare:/photos` saves that selected folder under `/volume1/Media/PhotoShare/Lindsay and Dylon Wedding`. The app does not need to know the NAS path. Older `PHOTO_STORAGE_LABEL` environment values are ignored, so a stale display label cannot misrepresent the mount.

The picker is limited to the parent mounted through `PHOTO_LIBRARY_PATH` (seen as `/photos` inside Docker). It lists directories, excludes the app’s managed subfolders, and rejects symlinks and paths outside that parent. To make another parent available, update `PHOTO_LIBRARY_PATH` in `.env` and recreate the container. Keep the mount and existing directory tree stable after uploads have been saved: if you change the parent path, existing photo subfolders must remain accessible at their recorded relative paths. Admin selection does not move or copy photos between folders.

For an existing deployment, keep `PHOTO_DATA_PATH` unchanged, add/prepare `PHOTO_LIBRARY_PATH`, and rebuild. The database upgrades automatically; existing originals and gallery previews remain in place. Until you choose a library folder, uploads continue in the original app data folder.

## Reach the album from guests’ phones

A QR code is just a link; it does not make your NAS accessible from outside your network. Use your NAS HTTPS reverse proxy with a dedicated hostname and valid TLS certificate, forwarding to port 8080. A LAN address works only while guests are on the same reachable Wi-Fi. Keep the NAS management interface private.

Change the QR code destination in **Admin → Website URL** (inside the QR card panel), then click **Save website URL**. The dashboard QR, subsequent QR downloads, and newly opened printable table cards update immediately without a container restart. The address is saved in the database and survives updates and restarts. `SITE_URL` remains the initial default until a host saves a URL in admin. Use the full `http://` or `https://` origin, optionally with a port; page paths, credentials, query strings, and fragments are rejected.

This setting does not create DNS records, change Caddy routes, or change cookie security. Configure DNS and Caddy for the new hostname separately, verify the site opens over HTTPS, then enable `COOKIE_SECURE=true` for the deployment. Already printed or downloaded QR codes keep the address encoded when they were created: reprint them, or keep the old hostname working with a redirect to the new site. Reload any already-open print tab after saving a new address.

At the reverse proxy, allow request bodies at least **32 MB** for the default 30 MB photo limit, and a request timeout of **180 seconds**. For nginx, the relevant settings are `client_max_body_size 32m;` and `proxy_read_timeout 180s;`. Configure equivalent limits in your NAS UI. If increasing `MAX_FILE_MB`, increase the proxy body limit too. Forward the original host header. This app does not trust forwarded client-IP headers: by default, login/upload rate limits are shared by requests arriving from the same proxy IP. The upload allowance is 300 files per 15 minutes per source IP; size this deployment and test it with your expected guest traffic before the wedding.

Before printing, save the correct **Website URL** in admin and scan the code with a phone **on cellular data**. Verify upload and gallery access. The dashboard warns if the code points to a loopback address. Open **Admin → Print layouts & preview** to choose the original bookmark, a flat 3×5 or 4×6 card, or a folded 3×5 or 4×6 table tent. Tent dimensions describe the **whole card before folding**: a 3×5 blank makes two 3×2½-inch faces; a 4×6 blank makes two 4×3-inch faces. The back panel prints upside down so both faces read upright after folding.

The studio includes a scaled print-sheet preview and a folded-tent preview with a front/back switch. Choose QR + photo ideas or QR only, show/hide cut and fold guides, and save your preferred settings as defaults. The QR always uses the current Website URL. Letter/A4 sheets fit four 3×5 cards or two 4×6 cards (landscape); the bookmark fits two per portrait sheet. Flat QR and photo-idea designs are separate cards, not automatic duplex printing. Precut-stock mode uses exact card-size pages and puts flat QR/ideas designs on separate pages.

Use **Print / Save PDF**, select **100% / Actual size**, turn browser headers/footers off, and match the selected paper size and orientation. Precut stock requires a printer that supports that size; otherwise print Letter/A4 and cut out the cards. Print folded tents on one side, then fold across the dashed middle line. Scan a printed sample before producing the batch.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `ADMIN_PASSWORD` | Empty, admin disabled | Host login; required by Compose |
| `SITE_URL` | `http://localhost:8080` | Initial QR destination; overridden by Website URL saved in admin |
| `COUPLE_NAMES` | `Lindsay & Dylon` | Display names |
| `WEDDING_DATE` | `January 23, 2027` | Display date |
| `PORT` | `8080` | Host listening port |
| `PUID` | `1000` | Container user ID, Compose only |
| `PGID` | `1000` | Container group ID, Compose only |
| `PHOTO_DATA_PATH` | `./data` | App metadata and original photo folder, Compose only |
| `PHOTO_LIBRARY_PATH` | `./photos` | NAS parent folder available in the admin picker, Compose only |
| `DATA_DIR` | `./data` locally; `/data` in Docker | Application storage directory |
| `PHOTO_STORAGE_ROOT` | `DATA_DIR/photo-folders` locally; `/photos` in Compose | Allowed root for the folder picker |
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
photos/               # PHOTO_LIBRARY_PATH; available in the admin folder picker
  Lindsay and Dylon/  # Example folder selected in admin
    originals/        # Untouched uploaded originals
    previews/         # Browser-friendly JPEG previews
    temporary/        # In-progress uploads for this folder
```

Back up **the whole app data directory and every selected photo folder in the library**, preferably with the container stopped for a consistent copy. Local development uses `data/photo-folders/` as the picker root unless `PHOTO_STORAGE_ROOT` is set. Originals retain camera metadata, including location when present. Only hosts can download originals through the app; guests see previews when the gallery is enabled. Turning the gallery off blocks future gallery and preview requests, but cannot revoke photos someone already saved. The storage cap covers committed photo files across all selected folders, not database files or concurrent uploads; leave extra free NAS space. Interrupted processes may leave temporary or orphaned files, which count toward actual disk use even though not in the tracked cap.

Host passwords and optional guest codes are deployment secrets. Changing one does not invalidate existing sessions. To invalidate all sessions, stop the app, delete `data/.session-key`, and restart. Uploaded names/notes are guest-provided and shown immediately when the gallery is on. Hosts can pause uploads, hide the guest gallery, or move individual photos to Trash through the photo manager. Permanent deletion, bulk ZIP downloads, deduplication, and video uploads are not implemented; originals can be copied directly from the NAS.

## Git and sharing

Source repository: [bcorbet/PhotoShare](https://github.com/bcorbet/PhotoShare).

This repository holds application code and deployment templates. `.env`, uploaded photos, the database, and `.venv` are excluded from Git and the Docker build context. Review changes before committing:

```sh
git add .
git commit -m "Describe your changes"
git push origin main
```

To get a new checkout:

```sh
git clone https://github.com/bcorbet/PhotoShare.git
```

Configure NAS deployment separately. For a normal image-based Dockhand stack, use `compose.image.yaml`. For a Git-backed stack that builds on the NAS, use branch `main` and the root `compose.yaml`, with image building enabled. Set passwords in Dockhand’s secret variables, and set NAS paths in the stack’s environment variables. Code is MIT licensed; uploaded photos remain their owners’ content.

## Implementation references

Built with [Flask’s bounded file upload handling](https://flask.palletsprojects.com/en/stable/patterns/fileuploads/), [Pillow image processing](https://pillow.readthedocs.io/en/stable/reference/ImageOps.html), and [Gunicorn](https://gunicorn.org/reference/settings/).
