# Release

A release gives people images that are built already. They download one small file, and need neither Git nor
the 10 to 15 minutes of building. The images are for Intel and AMD (amd64) and for ARM, such as a Mac with an M chip.

## Make one

1. Start the workflow "Release" by hand on GitHub, under Actions. It builds the images on both kinds of computer,
   installs LakeDojo with them and runs the checks of closed notebooks and apps. It publishes nothing.
2. Tag the commit and push the tag: `git tag v0.2.0 && git push origin v0.2.0`. The workflow does the same
   again, puts the images on GitHub's registry (ghcr.io), and makes a draft of the release with `compose.yml`.
3. The first time only: GitHub keeps new images private. Make the four packages `lakedojo-app`, `lakedojo-apps`,
   `lakedojo-notebooks-python` and `lakedojo-notebooks-rust` public in their settings.
4. Read the draft and publish it.

Tags publish only in the public repository, `echolima203/lakedojo`. A version stays as it is. For a correction, make
a new one.

## Install one

In a new, empty folder:

```sh
curl -fLO https://github.com/echolima203/lakedojo/releases/latest/download/compose.yml
docker compose up -d --wait
```

| To do this | Run |
| --- | --- |
| Update | make a backup, then the same two commands again |
| Install without Rust, which downloads less | `LAKEDOJO_NOTEBOOKS=python docker compose up -d --wait` |
| Change from a copy that you built | put this `compose.yml` in place of the one there, then `docker compose up -d --wait` |

The other settings in the README work the same. The data is in the same Docker volumes, so it stays.
After the first release, put these two commands in the README, before the way with Git.

## Licences

Whoever shares an image also shares the packages in it, so it has to carry their licences. Every image has them in
`/licenses`: `PACKAGES.txt` lists each package with its licence and where the text is.

```sh
docker compose exec app cat /licenses/PACKAGES.txt
```

- `licences.py` makes that list while an image is built. The build stops when a Python package has no licence or no text.
- `notebooks/rust/licences.sh` keeps the licences of the crates, and stops in the same way.
- The build of the web pages writes `licenses.md` for the packages in them.
- Debian's packages, some of them under the GPL, are unchanged. The list says where the source of each version is.
- The databases and the storage come from their own makers' images, so LakeDojo doesn't share those.
