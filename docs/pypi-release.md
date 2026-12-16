# Publish Teresis to PyPI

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

## First release

1. After merging the PR, make sure CI is green on the commit you intend to release. Push a new version tag from that commit. The first tag for this workflow is `v0.7.1`; leave the existing `v0.7.0` GitHub release unchanged.

   ```bash
   git switch main
   git pull --ff-only
   git tag -a v0.7.1 -m "Teresis 0.7.1"
   git push origin refs/tags/v0.7.1
   ```

2. Monitor [Publish to PyPI](https://github.com/raitoxlol/teresis/actions/workflows/publish-pypi.yml) and approve the `pypi` deployment if reviewers are configured. The workflow runs on version tag pushes only; a GitHub Release made from the existing tag won't upload a second time.
3. Once [PyPI lists the version](https://pypi.org/project/teresis/0.7.1/), verify `uvx teresis==0.7.1 --version`. Then submit `server.json` to the [MCP Registry](https://modelcontextprotocol.io/registry/quickstart) from the same tagged checkout, after authenticating as the GitHub owner (`mcp-publisher login github`, then `mcp-publisher publish`). The Registry checks that the exact PyPI version exists and that its description contains the `mcp-name` ownership marker from the README. Clients can launch the registered server with `uvx teresis==0.7.1 serve`.

For later releases, update the versions in `pyproject.toml`, `src/teresis/__init__.py`, `src/teresis/plugin.yaml`, and both version fields in `server.json` before tagging.
