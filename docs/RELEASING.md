# Making a release

1. In a pull request, set the version in `src/getthatvid/_version.py`, for example `1.0.0` or `1.0.0rc1`. Merge it.
2. Tag that commit on `main` and push the tag. The tag is the version with a `v`; a release candidate may have a dash:

   ```powershell
   git switch main
   git pull
   git tag v1.0.0-rc1
   git push origin v1.0.0-rc1
   ```

3. The [Release workflow](../.github/workflows/release.yml) runs all tests, builds and tests the installer, and saves a **draft** release. It stops if the tag doesn't match the version, the commit isn't on `main`, or the `SENTRY_DSN` secret is missing.
4. Open the draft on the [releases page](https://github.com/muizzusman/get-that-vid/releases). Rewrite the notes for users: they start as a list of commit titles.
5. Download the installer from the draft and go through [QA.md](QA.md).
6. Publish the draft. Tags with `rc`, `a` or `b` are marked as pre-releases.

If something is wrong before publishing, delete the draft and the tag, fix it, and tag again. After publishing, never reuse a version: make a new one.

To try the build without a release, open **Actions → Release → Run workflow**. The installer is in the run's `release` artifact for seven days.

## Files in a release

| File | Purpose |
|---|---|
| `GetThatVid-Setup-<version>.exe` | the installer |
| `SHA256SUMS` | checksums, for people and for the app's updater |
| `ffmpeg-<version>-source.zip` | FFmpeg's source, part of the offer in [NOTICE.md](../third_party/NOTICE.md) |

The offer also covers the libraries inside that FFmpeg build. Their exact versions are in `licenses\ffmpeg-README.txt`; their sources are **not** saved with the release.

When the bundled ffmpeg changes, update `FFMPEG_VERSION` and `FFMPEG_COMMIT` in `scripts/release.py`; a test compares them with the notice.
