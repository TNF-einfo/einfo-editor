"""Selftests of the submit program and the root tools, moved out of the source files (spec 022).

The submit program ships with them and runs them on `--selfcheck`, which the editors' shells run after every update.
Run them through the modules' own entries from the repository root, e.g. `python einfo_submit.py --selfcheck`; a test
module run directly cannot find the module it tests.
Fixtures use placeholders: no unpublished manuscripts, colleagues' names or data, credentials or internal hosts.
"""
