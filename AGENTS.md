# Notes for agents

## Anything people see

Read [`DESIGN.md`](DESIGN.md) before you make or change a page, a picture, a slide, a link preview or
a screen for Teresis. The website's look is the project's look: reuse its colours, type, parts and
art. Don't start a new visual style unless the maintainer asks for one.

## Testing with several agents

- While iterating, run the smallest relevant test group. For example, from the repository root
  run `PYTHONPATH=src python -W error::ResourceWarning -m unittest discover -s tests -p 'test_*session*.py'`
  for session changes. Check the test count and skips. Native tests need the compiled extension.
- On a shared revision, agree who will run the complete suites. Share the commit, local changes,
  Python version, build options and result. Reuse a pass only for matching inputs. Keep the full
  CI matrix and rerun affected checks after edits.
- Keep timing runs separate from builds and test suites on the same host. Record the load and
  scratch location. Check free space and quota before large trials. Use a roomy `TMPDIR` for
  builds and report whether the benchmark used memory or disk.
- If a hosted runner never starts, check the job annotations before changing code. Retry just
  the failed jobs when capacity returns. If a model is at capacity, save the review inputs,
  respect any retry delay and avoid starting several copies of the same review. Report any
  missing review and keep the requested reviewer or model unless a fallback was authorized.
