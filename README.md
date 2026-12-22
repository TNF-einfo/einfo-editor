# einfo-cms-mcp

MCP tools that let e-info editors turn a submission into a draft post in the newsroom's Keystone CMS and read their drafts back.
Editors install it in Claude Desktop as a `.mcpb` bundle. The tools stop at drafts: they never publish, delete or edit other people's posts,
and never read member, donation, subscription or reading-history data.

## How it fits together

- `mcpb/`: the Claude Desktop shell (Node). On first use it downloads the submit program from the public
  [TNF-einfo/einfo-dist](https://github.com/TNF-einfo/einfo-dist) releases, checks its signature and SHA-256, caches it, and forwards tool
  calls to it. It also runs the per-user Google sign-in used to read Google Docs (`mcpb/submit/gdoc_auth.mjs`).
- `einfo_submit.py`, `submit_gdoc.py`, `cms.py`, `browser_session.py`: the submit program. It parses a Word file or a tab of the shared
  submission Google Doc, signs in to the CMS through a browser session, uploads photos and creates the draft.
  `submit_docx.py` is the entry the shells run on Windows; it runs `einfo_submit.py`. On Windows, `cms_login` also starts a detached watcher
  (`einfo_submit.py --watch-login`, at most 10 minutes) that closes the dedicated Chrome or Edge login window once the sign-in is done;
  `EINFO_NO_AUTOCLOSE=1` turns it off (spec 034).
- `server.py`: the same tools as a plain Python MCP server, for development.
- `cc_images.py`, `before_after.py`, `before_after_page.html`: image search and a before/after comparison page. The shell keeps the image
  tools off unless `EINFO_IMAGE_TOOLS=true`.
- `freeze/`: builds and releases the submit program (an embeddable-Python zip on Windows, PyInstaller on macOS through the
  `build-macos-submit` workflow, which only runs when started by hand).
- `templates/`: the Word submission template editors use. Text that editors see stays in Traditional Chinese.
- `tests/`: the selftests of the root modules, one `test_<module>.py` each. The modules' `--selfcheck` and `selftest`
  entries run them, and the submit program ships with its own so the frozen build can run `--selfcheck` too.

## Development

Python 3.11 or newer and Node 18 or newer.

```sh
pip install -r requirements.txt
cp .env.example .env              # test-site settings only
git config core.hooksPath .githooks
(cd mcpb && npm install)
```

Work against the test site. `einfo_submit.py` refuses to write anywhere else unless `EINFO_ALLOW_PROD=1` (`--prod`) is set, and that needs
the maintainer's approval each time.

Checks (the pre-push hook runs the first six; the `ci` workflow runs all of them, the last one on Node 18 and 22):

```sh
python server.py selfcheck
python einfo_submit.py --selfcheck
python before_after.py --selfcheck
python cc_images.py --selftest
python freeze/release.py --selftest
python freeze/build_win_py.py --selftest
python einfo_submit.py templates/交稿模板.docx --dry-run
(cd mcpb && node server/index.js selfcheck)
```

## Contributing

- Branch from `main`, keep the branch short-lived and open a pull request. The checks above have to pass before merging. GitHub
  does not run them on a pull request: the `ci` workflow is started by hand, and is run on the commit about to be released.
- Commit messages and pull request titles use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) in English,
  for example `fix(gdoc): keep captions with the image they follow`. The commit-msg hook checks commit messages;
  check a pull request title with `python .githooks/check_commit.py title "<title>"`.
- Write comments in English and explain why, not what. History belongs in commit messages and `CHANGELOG.md`.
- Never commit `.env`, OAuth tokens, service-account keys or signing keys.
- New tools stay draft-only and must not read member, donation, subscription or reading-history data.

## Releases

Only the maintainer builds and releases. The submit program is signed and published to
[TNF-einfo/einfo-dist](https://github.com/TNF-einfo/einfo-dist); the `.mcpb` shell is shared privately with the newsroom.
Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

MIT, see [LICENSE](LICENSE).
