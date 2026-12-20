# Did packing the batch slow down the engine?

This is a follow-up to the [daily replay](refresh.md), after seeing
two runs taken at different times. Rebuilding took 199.0 ms in an early
run and 273.0 ms in the release run. Refreshing took 32.9 and 42.8 ms.
The release run also varied substantially across days. Comparing those
figures cannot isolate the effect of the new layout.

Keep both observations. Compare the versions immediately before and
after the allocation work (`a91eb11` and `a0595f6`) in alternating order,
using the same CPython version, build settings, journal and revisions.
Open the journal once per process. One process works at a time. Reuse
the same seven updates and subject list. Run four trials per date to
balance both which build and which operation goes first. Time with and
without copying the full Python dictionary. Include unchanged revisions
and a rewrite of every live record as separate controls. Check the
answers against SQL and compare the exact changed entries across builds.
Publish the observations even if reducing allocations costs time.
Do not use this run to choose a different algorithm.
