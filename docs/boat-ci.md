# Linux checks on Boat

GitHub hosts every job by default. To try [Boat CI](https://docs.boat.dev/ci)
for Linux x86-64 checks, use a branch in this repository before merging the
workflow change.

1. Check that the Boat account includes CI. Run `boat ci connect` and grant the
   GitHub app access only to `raitoxlol/teresis`. Check the linked repositories
   with `boat ci repos --account raitoxlol`.
2. Public repositories are off by default. Check `boat ci public raitoxlol`
   first, since the setting applies to the whole account. For an installation
   limited to Teresis, run `boat ci public raitoxlol on --users raitoxlol`.
   Keep the allowlist in Boat even though the workflows also check the actor.
   A pull request can change its own workflow.
3. Set the repository Actions variable `BOAT_CI` to `true`. Push a change to
   the workflows on an owner-authored pull request. Check `boat ci --repo
   raitoxlol/teresis` and GitHub Actions for the runner and results. Verify
   the Studio browser test, native builds and downloadable artifacts before
   merging.

After enabling, Linux x86-64 checks use Boat for owner pushes to main and
owner-authored pull requests from the same repository started or rerun by
the owner. Forks, other contributors, ARM Linux, macOS, manual downloads,
release tags and PyPI publishing stay on GitHub runners.

To switch back, delete the variable and start a fresh run. A queued job
already assigned to Boat cannot switch runners mid-run.
