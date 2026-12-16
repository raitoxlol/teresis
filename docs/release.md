# Stage a local release

0.8.0 is an unpublished candidate. The public install links stay on their published versions.
The version in `pyproject.toml` must match `src/teresis/__init__.py`, `src/teresis/plugin.yaml`
and both the server and package versions in `server.json`. The registry file is a draft.
Nothing here publishes to GitHub, PyPI, the MCP registry, Homebrew or Hermes.

## Prepare the inputs once

Use a Python 3.12 environment with `build` and `setuptools>=77` installed. The offline build
below was tested with `build==1.6.1` and `setuptools==84.2.1`.

Save the two public entries in a separate directory. These commands need a network connection
once. They fetch the exact Git blobs reviewed for this candidate from the
[Homebrew tap](https://github.com/raitoxlol/homebrew-tap/blob/main/Formula/teresis.rb) (0.6.5)
and the [Hermes catalog](https://github.com/NousResearch/hermes-agent/blob/main/plugin-catalog/teresis.yaml)
(0.6.1). You can also copy the same files from local checkouts.

```sh
export TMPDIR="$HOME/.cache/teresis-release-tmp"
entries="$TMPDIR/public"
mkdir -p "$entries/Formula" "$entries/plugin-catalog"
curl -fsSL -H 'Accept: application/vnd.github.raw+json' \
  https://api.github.com/repos/raitoxlol/homebrew-tap/git/blobs/dbaf8a74e23cda748685bdab2490f68dc772ef91 \
  -o "$entries/Formula/teresis.rb"
curl -fsSL -H 'Accept: application/vnd.github.raw+json' \
  https://api.github.com/repos/NousResearch/hermes-agent/git/blobs/385bf90b3fa30c4518144b2108d9771e88c37574 \
  -o "$entries/plugin-catalog/teresis.yaml"
```

## Build and stage offline

Run at the root of the final committed checkout. Use a fresh output directory each time.

```sh
export TMPDIR="$HOME/.cache/teresis-release-tmp"
run=$(mktemp -d "$TMPDIR/candidate.XXXXXXXX")
python scripts/build_release.py --no-isolation --out "$run/release"
(cd "$run/release" && sha256sum -c SHA256SUMS)
python scripts/stage_downstream.py --commit "$(git rev-parse HEAD)" \
  --entries "$TMPDIR/public" --release "$run/release" --out "$run/staged"
diff -ru "$TMPDIR/public" "$run/staged"
```

The build checks the wheel and source distribution metadata, compares the package in all
three archives with the checkout and runs the wheel and standalone app. `release/` contains
only the wheel, source distribution, `teresis.pyz` and `SHA256SUMS`.

Staging checks the source commit, both input digests, the archives and their checksums again.
The final `diff` should report five changed lines and exit 1.

- `staged/Formula/teresis.rb` uses the local source distribution's file URL and SHA-256.
- `staged/plugin-catalog/teresis.yaml` pins the full local commit and plugin version.
  Its docs link opens the local plugin README.

Keep these drafts local. The candidate commit may exist only on this machine. Rebuild and
restage after source changes. A new build can change the archive digest. Before any future
submission, review the live entries for changes, verify that the final commit is public,
and replace the file URLs with verified links to that commit's docs and the published archive.
Check the downloaded archive against the formula digest.
