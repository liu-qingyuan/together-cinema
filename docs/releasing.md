# Publishing checklist

Source releases are published at https://github.com/liu-qingyuan/together-cinema. The application source is MIT; third-party assets keep their own licenses.

## Publishing a release

GitHub Releases carry the source and are published by `.github/workflows/release.yml`
when a `vX.Y.Z` tag is pushed. Nothing else publishes them; normal pushes never do.
The one prebuilt binary is the entry service image (see below); the Python images are
still built on each server.

1. On a branch, add a bilingual section at the top of `CHANGELOG.md`, Chinese
   first, with the same facts in the same order in both blocks:
   ```markdown
   ## X.Y.Z — 中文副标题 / English subtitle

   ### 中文

   - ...
   - 已知限制：...

   ### English

   - ...
   - Known limitations: ...
   ```
   The body (both blocks) becomes the release body as written, and the release
   title is `Together Cinema X.Y.Z · 中文副标题 / English subtitle`. Say what is
   stable, optional and known broken (including Quark), and end each block with a
   known-limitations line. The check refuses a section that has the two-part
   subtitle or a language block but not all of them, puts English first, or leaves
   a block empty; older English-only sections (`## X.Y.Z — subtitle`, no blocks)
   remain valid. Preview it with `python3 scripts/release_notes.py vX.Y.Z`.
2. Merge to `main` and wait for green CI on the merge commit.
3. Tag that commit and push only the tag:
   ```sh
   git tag vX.Y.Z <sha> && git push origin vX.Y.Z
   ```
4. The workflow re-runs the full CI (`ci.yml`) on the tagged commit and checks that
   the tag equals the newest CHANGELOG version and that the commit is on `main`.
   Only when both pass does it push the entry service image (`gateway-image`) and then
   create the release, marked latest. It refuses to overwrite a release that already
   exists for the tag.

If the workflow fails, no release is created. Read the failed job:

- **ci**: a test or smoke failed on the tagged commit. Delete the tag
  (`git push origin :refs/tags/vX.Y.Z && git tag -d vX.Y.Z`), fix on `main`, and tag
  the fixed commit. Re-run the workflow instead only for a flaky failure.
- **check**: the tag does not match the newest CHANGELOG section, the section has
  no subtitle or text, its language blocks are incomplete, or the commit is not on
  `main`. Delete the tag, fix the
  CHANGELOG or tag a commit on `main`, and push the tag again.
- **gateway-image**: building or pushing the image failed; no release is created.
  Architecture images already pushed by digest stay untagged and harmless; re-run the
  failed jobs once the cause is gone.
- **publish**: a release for the tag already exists (delete it by hand only if it is
  wrong) or the GitHub API failed; re-run the failed job once the cause is gone.

### Entry service image (GHCR)

`.github/workflows/gateway-image.yml` builds `gateway/` on native amd64 and arm64
runners and pushes one multi-architecture image to
`ghcr.io/liu-qingyuan/together-cinema-gateway`:

- every push to `main` that changes `gateway/`: tags `main` and `sha-<commit>`;
- every release (called by `release.yml` after `ci` and `check`): `X.Y.Z`, `X.Y` and
  `latest`. `compose.gateway.yml` and `./install.sh` pull `latest`, so a release tag is
  what users receive.

Once, after the first push: open the package's settings on GitHub and make it
**public**, or anonymous `docker pull` (and so `./install.sh`) fails. CI never pulls it:
it builds the image locally and runs the installer with `GATEWAY_IMAGE` /
`GATEWAY_PULL_POLICY=never`, checks the image stays under 20 MB, and runs the smoke and
HTTP contract with and without the entry service.

Before tagging, still check by hand:

- Inspect every tracked file and `git diff`; never include `.env`, ACCESS.txt, private films, deployment dumps, local paths, keys, image archives or personal logs. `scripts/check_release.py` in CI catches only a few patterns.
- CI runs the tests, installer contracts and Docker health/login/media smoke; run the public-profile auth smoke yourself.
- Record tested architecture; do not claim ARM64/AMD64/TLS issuance/real mobile results that were not executed.
- Review `THIRD_PARTY_NOTICES.md` and runtime binary license obligations before publishing container binaries.
- Keep private vulnerability reporting enabled and the maintainers/support policy current.
- Verify clone URLs and release links against the release commit.

Growth comes after this: a 30-second original demo, good screenshots, bilingual docs, fast first issue responses and consistent releases. There is no promise of a star count and no plan for purchased/artificial stars.

## Versioned production releases (Linux, Compose + Nginx)

For installations with a versioned `watch` image, a loopback port, and Nginx serving
the release's static homepage and scenes, use **deploy/release_live.py** as the update
entry point. It replaces the manual “switch, then clean the server” procedure.
The ordinary installer remains data-preserving; it is not the updater for this layout.
Current staged releases keep the Python package in `cinema/` and the static root in
`web/`. The release tool selects each release's static root independently, so it can
still check or roll back to older releases whose homepage was at the release root.

1. On a trusted workstation, select a reviewed commit with green CI. Stage its
   Docker build inputs in a **new** `releases/<first 12 hex of commit>` under the
   deployment root. Export from Git, not the working tree; never include private
   .env, data, subtitles, dumps or Docker volumes. For example:
   ```sh
   rev=$(git rev-parse HEAD)
   short=$(git rev-parse --short=12 "$rev")
   git archive "$rev" -- Dockerfile .dockerignore requirements.txt cinema web |
     ssh "$DEPLOY_HOST" "cd '$DEPLOY_ROOT' && mkdir 'releases/$short' && tar xf - -C 'releases/$short'"
   ```
2. Install the trusted release tool and its matching `scripts/smoke.py` together
   (preserve the deploy/ and scripts/ layout). On the service host invoke:
   ```sh
   python3 deploy/release_live.py --root "$DEPLOY_ROOT" --nginx-site "$NGINX_SITE" \
     --public-url "$PUBLIC_ORIGIN" --revision "$rev"
   ```
   Use `--check-current` instead of `--revision` to test the running version
   without switching versions or deleting images. Run during an idle window:
   the release refuses to switch while there are established playback-service connections by default. Operators who accept a brief interruption may pass `--allow-connected` to switch without waiting for disconnection. Canary, public playback verification and rollback are unchanged.
3. The canary uses an isolated network and tmpfs, uploads only a generated movie,
   checks its media range, decodes frames, and joins its own WebSocket room.
   After the switch the public gate checks health, exact homepage/CSS bytes,
   a 206 range, and decodes the entire served opening clip input to two frames.
   It does not select a film or upload anything to production.
4. Only after success: remove this run's private builder/cache if created, the
   exact superseded app tag if no other container (including stopped containers)
   or configured service uses it, and this run's scratch configuration copies.
   On hosts without Buildx, the classic builder creates no separate BuildKit
   cache; Docker retains current/shared ancestors. Last, it runs
   `docker builder prune --all --force`: build cache only, so images in use or
   tagged (the live release, digest-pinned danmu-api/coturn) are never removed;
   the next build of any project on the host just re-downloads its layers. Never
   run image/system/volume prune, enumerate files to purge by age, or delete
   volumes or version directories.
5. Canary failure leaves the old service untouched. Failed activation or live
   verification restores and verifies the previous config and image. Failed
   cleanup does **not** roll back a good release. On failure inspect the printed
   private scratch directory (including builder name where applicable) and candidate
   tag before retrying. No SSH credentials or production targets belong in CI.
