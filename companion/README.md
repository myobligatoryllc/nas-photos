# NAS Photos Companion Image

Docker image (`myobligatoryllc/nas-photos-companion`) for connecting the NAS Photos apps to
Immich on your NAS without port forwarding or a public URL.

## Compose block

```yaml
name: nasphotos-connect
services:
  connect:
    image: myobligatoryllc/nas-photos-companion:latest
    pull_policy: always
    container_name: nasphotos-connect
    network_mode: host
    restart: always
    volumes:
      - ./state:/state
    environment:
      TARGET: 127.0.0.1:2283
```

## How it works

- **No self-updater and nothing downloaded at start:** `dumbpipe` v0.40.2 (verified by SHA-256 at
  build time for both `linux/amd64` and `linux/arm64`) and the tiny local proxy (`proxy.go`) are
  baked into the image.
- **Same connect code when moving from the pasted compose file:** `start.sh` reads `/state/secret`
  (creating a 32-byte random hex key atomically with `umask 077` only when absent), refuses
  symlinks, never overwrites an unreadable or unexpected key, never prints the key, and leaves
  older files in `/state` untouched.
- **Least privilege:** `start.sh` reads `/state/secret` as root (since an existing `./state` folder
  belongs to root), then drops privileges via `su-exec` to a dedicated unprivileged UID/GID
  (`10001:10001`, not `nobody`) before launching `companion-proxy` and `dumbpipe`. `IROH_SECRET`
  is scoped only to `dumbpipe` and unset in PID 1.
- **Version check (`GET /nas-photos-companion/version`):** `companion-proxy` listens on an
  ephemeral loopback port (`127.0.0.1:0`) between `dumbpipe` and `TARGET`. It compares incoming
  bytes as they arrive with no read deadline: if a connection begins with
  `GET /nas-photos-companion/version HTTP/1.0` or `HTTP/1.1`, it replies `200 OK` with the baked-in
  version and closes; on the first diverging byte, it connects to `TARGET` and forwards both
  directions byte-for-byte with no timeout.
- **Supervision & fast stop:** PID 1 forwards `SIGTERM`/`SIGINT` immediately so `docker compose up -d`
  does not stall, and exits non-zero if either `companion-proxy` or `dumbpipe` exits so
  `restart: always` brings the container back.

## Updating

Run on your NAS in the project folder, or choose **Update** in your NAS's Docker app:

```sh
docker compose pull && docker compose up -d
```

## Release workflow and trust boundary

`.github/workflows/companion-image.yml` runs on tags named `docker-vX.Y.Z`:

1. **`verify`** (no Docker Hub credentials): validates the annotated tag name and verifies its SSH
   signature against the repository's release signer (`server/allowed-signers`).
2. **`test`** (no Docker Hub credentials): lints `start.sh`, runs `go test`, builds the image
   locally, boots it against an empty `state` directory, verifies `GET /nas-photos-companion/version`,
   `/state/secret` permissions, and clean `SIGTERM` shutdown.
3. **`publish`** (`docker-hub` environment, `DOCKERHUB_TOKEN`, concurrency 1): builds and pushes
   multi-arch (`linux/amd64`, `linux/arm64`) for the exact verified commit, tagging `<version>`
   and moving `latest` only when `<version>` is the highest existing `docker-v*` tag.

**What the signature check guards against:** GitHub Actions executes the workflow file from the
tagged commit itself. Anyone with write/tag-push access to the repository could push a tag whose
commit removes the verification step. The in-workflow signature check therefore guards against
accidental or mis-signed releases, not against compromised repository push access; defending
against compromised push access requires repository tag rulesets or environment protections
configured outside the workflow files.
