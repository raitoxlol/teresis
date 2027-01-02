# Publish Teresis to PyPI

[Teresis 0.7.1](https://pypi.org/project/teresis/0.7.1/) was the first PyPI release.
Install the latest version with `pip install teresis` or see the [0.9.0 release](https://github.com/raitoxlol/teresis/releases/tag/v0.9.0).

## One-time Trusted Publishing setup

1. In the repository's [GitHub Environments settings](https://github.com/raitoxlol/teresis/settings/environments), create an environment named `pypi`. Under deployment branches and tags, allow only tags matching `v*`, not branches. Add required reviewers if available and appropriate.
2. Sign in to PyPI and open [Account → Publishing](https://pypi.org/manage/account/publishing/). Under **Add a new pending publisher**, select **GitHub** and enter:

   | Field | Value |
   | --- | --- |
   | PyPI project name | `teresis` |
   | Owner | `raitoxlol` |
   | Repository name | `teresis` |
   | Workflow name | `publish-pypi.yml` |
   | Environment name | `pypi` |

   Click **Add**. The first upload creates the project and converts the pending publisher into a regular one. If you already own the project, add the same GitHub publisher under [Teresis → Publishing](https://pypi.org/manage/project/teresis/settings/publishing/) instead. No PyPI API token or GitHub secret is needed.

## Prepare and rehearse a candidate

Run `python3 scripts/prepare_release.py --bump X.Y.Z` with the next version. This updates all seven version fields together. Run it without arguments to check them. Add the release notes to the changelog. Regenerate the C++ and Blood sources using Python 3.14 with Unicode 16.

```bash
python3.14 scripts/build_agent_guard.py
python3.14 experiments/blood/build_shared.py
PYTHONPATH=src:tests python3.14 -m unittest test_zipapp.PackageFilesTest test_agent_program.SharedSource
```

Include both generated files in the candidate PR. The Blood version identifies the source build. Its experimental release and downloads are separate from the stable tag.

For a rehearsal, use **Run workflow** on the candidate branch in [Publish to PyPI](https://github.com/raitoxlol/teresis/actions/workflows/publish-pypi.yml) and [Build the agent program](https://github.com/raitoxlol/teresis/actions/workflows/agent-program.yml). Verify both runs used the intended commit. Manual runs build artifacts without uploading to PyPI or creating a GitHub release.

## Release checklist

Run these checks on the candidate before tagging.

- Install the native wheel and exercise the [private profile copy](agent-engine.md#copy-an-existing-private-profile) in a disposable Hermes home. Compare the dry run, copied facts and retained versions. Verify the original settings and SQLite data are unchanged.
- Install the native wheel and PyYAML in a disposable Hermes environment. Set `HERMES_NATIVE_SOURCE` to the matching Hermes checkout and record its commit. Run `PYTHONPATH=tests python -m unittest -v test_hermes_studio_native test_hermes_agent test_ui_agent test_journal_memory test_hermes_migrate`. Check that both real manager tests ran. They cover delayed edits, batches, a restart, a Studio edit and a stale save.
- Check a pure Python install with an existing SQLite profile. Verify the native wheels on Linux and Apple Silicon, standalone C++ and optional Blood journal compatibility, and the release workflows above. Keep the stable tag unchanged until these pass.

1. Finalize the changelog date and release link, merge the PR and verify that CI passed on the intended commit. When ready to publish, push a new version tag from that commit.

   ```bash
   git switch main
   git pull --ff-only
   git tag -a "v${version}" -m "Teresis ${version}"
   git push origin "refs/tags/v${version}"
   ```

   Set `version` to the new version without the `v` prefix before running these commands.

2. Monitor [Publish to PyPI](https://github.com/raitoxlol/teresis/actions/workflows/publish-pypi.yml) and approve the `pypi` deployment if reviewers are configured. The workflow validates a source distribution, a universal pure-Python wheel and native CPython 3.10–3.14 wheels for Linux x86-64 and AArch64 and macOS arm64. Pull requests affecting packaging or the engine run the build jobs without publishing. Only a version tag push can publish; a GitHub Release made from the existing tag won't upload a second time.
3. The same tag starts [Build the agent program](https://github.com/raitoxlol/teresis/actions/workflows/agent-program.yml). Once all three jobs pass, download the artifacts from that run with `gh run download`. [Assemble and verify the GitHub downloads](#github-downloads) and attach all eight files to the GitHub Release.
4. Once [PyPI lists the new version](https://pypi.org/project/teresis/#history), verify `uvx "teresis==${version}" --version`. Then submit `server.json` to the [MCP Registry](https://modelcontextprotocol.io/registry/quickstart) from the same tagged checkout, after authenticating as the GitHub owner (`mcp-publisher login github`, then `mcp-publisher publish`). The Registry checks that the exact PyPI version exists and that its description contains the `mcp-name` ownership marker from the README. Clients can launch the registered server with `uvx "teresis==${version}" serve`.
5. From the clean tagged checkout, run `python3 scripts/prepare_release.py --catalog ../hermes-agent/plugin-catalog/teresis.yaml`. The release summary also lists the version, commit and README link. Review the disclosure for new data access, then run `python3 scripts/validate_plugin_catalog.py plugin-catalog/teresis.yaml plugin-catalog/removed.yaml` inside Hermes. Update the existing catalog PR if open. Confirm the public catalog points to the tagged commit before announcing availability.
6. Check the website download links, README and both llms files against the published release. Verify an upgrade in a disposable profile. Save a fact before updating, reopen the same database and scope, recall it, correct it and check history. For legacy shared profiles, first follow the [shared database instructions](../src/teresis/README.md) so older USER facts remain visible.

## GitHub downloads

From the same clean checkout, with Python's `build` installed and `TERESIS_BUILD_MMAP` unset, run `python scripts/build_release.py --out dist` in an empty output directory. Its `SHA256SUMS` covers the wheel, source archive and zip app. GitHub needs a separate manifest covering the zip app and the three standalone downloads with their individual checksums.

On Linux, put the three C++ archives and their `.sha256` files in a fresh `downloads/` directory. Set `version` to the package version without the leading `v`. Run from the repository root and attach the contents of `downloads/` only after all checks pass.

```bash
(
  set -eu
  (cd dist && sha256sum -c SHA256SUMS)
  test "$(python dist/teresis.pyz --version)" = "teresis $version"
  cp dist/teresis.pyz downloads/
  cd downloads
  files=()
  for platform in linux-arm64 linux-x86_64 macos-arm64; do
    archive="teresis-agent-$version-$platform.tar.gz"
    sha256sum "$archive" | cmp - "$archive.sha256"
    files+=("$archive" "$archive.sha256")
  done
  sha256sum "${files[@]}" teresis.pyz > SHA256SUMS
  sha256sum -c SHA256SUMS
)
```
