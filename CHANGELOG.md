# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). History before 0.10.0 is kept in a private archive.

## [Unreleased]

## [0.21.0] - 2026-12-22

### Added

- `submit_gdoc` sets the draft's hero image and OG image (spec 033, #84). It takes the first picture in the template's
  代表圖 table; if the same picture (same downloaded bytes, or the same picture recompressed by spec 032's comparison)
  is in the body, that body Photo is used, and if not, nothing
  is guessed or uploaded and the report lists a to-do. A document whose table is empty or missing (template v3 and
  earlier) uses the first picture in the body. The report names the rule used. A table picture that could not be
  downloaded is not replaced by another picture.

- `freeze/release.py preflight` takes `--mac-repo` for a Mac build that ran in the maintainer's private packaging
  repository because the organization's Actions minutes were used up (#119). Only that repository and this one are
  accepted; the packaging repository must be private and writable by maintainers only. HEAD now has to be on a branch of
  `origin`, so that a second remote cannot stand in for it.

- On Windows, the dedicated Chrome or Edge login window closes by itself once the sign-in is done (#113, spec 034). A
  detached watcher (the submit program run again with `--watch-login`, at most 10 minutes, one per profile) reads the
  window's address bar through Windows UI Automation (PowerShell, no new package) and, when the bar shows the CMS's own
  host outside the sign-in paths (`api/auth`, `signin`) for two consecutive seconds, asks the window to quit. It only acts on
  a window whose profile is the tool's own and has the tool's `.opened` record; the everyday Firefox and any window the
  tool did not open are never touched, and an address's query string and fragment are never kept. If the watcher gives
  up, the next `cms_login` says so. `EINFO_NO_AUTOCLOSE=1` turns it off. Mac keeps the old behavior (the window is
  closed by the next call that needs the login).

### Changed

- The login window opens the CMS's Google sign-in start (`/api/auth/google/start`) instead of the home page, so the
  daily re-login skips the click on the sign-in page's button (#85).
- The login-window watcher passes its PowerShell script with `-Command` instead of `-EncodedCommand`, the way the
  process listing already does, to avoid a launch pattern that endpoint protection may flag (#116). Behavior is unchanged.

### Fixed

- `submit_gdoc` cuts a paragraph that holds the `【檔名】` and `【圖說】` lines and a references heading, separated by soft line
  breaks, in a tab without a `標題：` label (#130). Before, the whole paragraph became the file name, the photo lost its
  caption, and the heading was swallowed, so the references were guessed by format and one could be lost. The heading and the
  lines under it now become paragraphs of their own, as when typed with Enter.
- The `cms_login` replies and tool descriptions now say which window closes by itself on Windows: the one with
  `環資編輯助手` in its title; other browser windows are not touched (#124). Only the wording changed.
- `freeze/release.py pack-check` stops before the shell is packed when `node_modules`, `submit/oauth_client.json` or
  `submit/report_config.json` is missing from `mcpb/`, and names what is missing (#123). None of them is in git, so a
  fresh checkout could be packed into a bundle that does not work.
- Spare pictures kept after the references under a 圖片備選 line stay out of the draft and are not uploaded (#122). The
  line ends the references range and goes into neither the field nor the body, and the report's to-do list says how many
  spare pictures were not uploaded. The section ends at the next known one (a subheading, 參考資料, a dropdown note,
  延伸閱讀 and the like, or a working-area heading); other text under it is left out and reported.

- `submit_gdoc` puts each source in a references paragraph into its own entry of the references field when the sources
  are written one per line with soft line breaks, instead of joining them into one entry (#104). A line that is only a
  web address stays with the line above it, so a title followed by its address on the next line is still one entry. The
  report says when a paragraph was split.
- `submit_gdoc` reads a line that only says 首圖, 代表圖, 頭圖, 主圖 or 封面圖 under the title as a marker (#106). The
  picture under it is the hero image: it stays out of the body, and the draft's hero image and OG image are that
  picture's Photo when the same picture is in the body (the rule from spec 033; if the body has no copy, nothing is
  guessed and the report lists a to-do). The marker line and a following line that only says 內文, 本文 or 正文 no longer
  become title candidates. The report's `hero_rule` reads 首圖標記 when the picture came from a marker line and 代表圖表格
  when it came from the template's table.
- `submit_gdoc` treats a source address written under an image's caption as that image's link instead of body text
  (#107). A line `來源網址：URL` or `來源連結：URL` right under the caption, or as the last line of the caption paragraph,
  is set as the image hyperlink (the editor's image link, entity `url`), and also on the source name in the caption
  (`圖片來源：某某`, `資料來源：某某`, `來源：某某`) when it has one. The caption stays plain text with no address in it.
  The report says which images got a link and which of them have no source text in the caption. A source that is itself
  an address (`圖片來源：URL`) is left as written and listed in the to-do. A line with no caption before it, or after
  body text, stays a body paragraph.
- `submit_gdoc` reads a paragraph that starts with 說明： right after an image (or after its file-name line) as that image's
  caption, the same as 圖說： (#112). Elsewhere a paragraph that starts with 說明： stays body text. Only the strict parse
  (tabs with a title label) reads it; the loose parse is unchanged.
- The replies of `cms_login` and the tool descriptions no longer say the tool closes the login window by itself everywhere:
  they follow what each platform does (#113). Windows with Chrome or Edge closes it after the sign-in; Mac closes it on
  the next call, so the person is asked to say when the login is done.
- `cms_login` opens at most one login page per 20 seconds (#105). Calls that arrive in that time (a host retrying, the
  assistant calling again, two calls at once) are told the window was just opened and open nothing. Before, Chrome and Edge
  showed the profile as in use only about 0.3 s after starting, so a second call in that gap opened one more page in the
  same browser each time; with Firefox as the browser every call opened a new tab.
- `check_similar_photos` asks the site for vector-similar photos 3 ids at a time with a 3 second pause, instead of all
  ids in one query. On production 13 ids in one call exhausted the site's connection pool (#91).
- The GA4 report takes its raw numbers and its estimate without bots from the same (country, screen resolution, device)
  segment rows, as sums, instead of raw numbers from an ungrouped query (#97). An ungrouped query leaves out the views
  GA4 files under "(other)" (2025: 9,441,152 views against 10,935,509 grouped), so the estimate could exceed the raw
  number. The site total, the home page, the top ten values and the per-post numbers are all built this way. The bot rule
  keeps the name 2026-12-11b: the rule itself did not change.
- The GA4 report leaves out pages titled 找不到頁面 (the site's 404s, mostly /search/google/<word>; 16,342 views in
  12/7-12/13) from every figure: total views, home page, top ten pages and sources, raw and without bots (#98). The
  weekly report's opening note says so. That week's total drops from 419,355 to 403,013 views and the estimate without
  bots from 68,761 to 67,921.
- The `ci` workflow no longer runs on pushes and pull requests; it is started by hand, on the commit about to be released
  (#118). Its `commit-messages` job only runs the checker's selftest there, since there is no pull request to read.

## [0.20.0] - 2026-12-17

### Added

- A pHash or same-name candidate whose file differs from the upload is still used when it is the same picture in
  another compression (spec 032, stage 1; #94). Up to 3 candidates, oldest first, are compared with Pillow only: both
  are brought to the smaller long edge (at most 1024 px), and the picture counts as the same when the colour
  difference at 64 px is at most 0.5 and no 8 px block differs by more than 10. Only a site file of at most 2 MB, with
  a long edge at least the upload's and the same aspect ratio (within 0.2%), is downloaded, in pieces that stop at
  2 MB. A failed download skips that candidate; after 15 seconds of the image step nothing more is compared and the
  report says so. The report names the Photo used and its size. Not compared, so uploaded and pointed out as before:
  another resolution of the same picture (resampling changes edges more than a changed small figure does), a file
  with transparency or an EXIF rotation, and an image that gets the watermark.

- The check for a photo already on the site finds it when the site's pHash differs from the tool's in the bits that
  nearly tie with the median. It asks for the tool's value and the 15 values that flip the 4 nearest bits, and still
  reuses a Photo only when its file is byte for byte the one it would upload (#90).
- A Photo with the same name is reused only when it keeps the same file. A same-name Photo with another file is no
  longer put into the draft: the image uploads under a free name such as `name（2）`, and the report names the
  existing Photo. Images without a file in the document are still matched by name alone (#92).
- The hero image uses the Photo chosen for the same picture in the body, so a renamed upload is used there too.

### Changed

- Shell 0.16.0 (the installer only; the submit program stays 0.19.2, so no binary is released with it). It accepts
  submit program 0.19.2 or newer, so a fresh install or a cleared cache cannot be pushed back to an older signed
  version. Shells 0.12.0 and newer keep working with the current submit program, and `shell_latest` in `latest.json`
  still names 0.12.0, so they do not yet get the reminder to reinstall.
- The install preview lists `check_similar_photos`, `weekly_newsletter` and `proofread_post` next to the other tools.
  The host already lists the real tools from the submit program; only the preview was missing them.
- The ChatGPT section of the installer's README says to press "Paste anyway" when PowerShell warns about pasting
  several lines.

## [0.19.2] - 2026-12-15

### Added

- The `submit_gdoc` report has a new field `timings`, the seconds each step took (one decimal): reading the document,
  downloading the document's images, searching Drive for the originals, downloading and compressing the originals,
  uploading images, creating the draft, the similar-image check, tags, related posts, and, for a byline, looking up the
  authors and attaching the section, categories and authors. A step that was not reached is not listed, so a dry run
  lists only the read; tags or related posts skipped for lack of time show about 0 seconds, and their notes say why.
  A `.docx` submission has it too, with the read and the steps after it. The command-line report prints them on one
  line. No step, its order or a time budget changed. The tool description tells the host not to relay `timings` unless
  the user asks why it was slow.

### Fixed

- The `originals` line of the `submit_gdoc` report now says when an original from the submission folder was over the
  2 MB upload limit and was compressed, in the same words as the image field: 「原 X MB 壓到 Y MB」. Before, the
  line gave only the pixel sizes, and the compression went unreported, because the original is re-encoded under the
  limit when it is swapped in, so the upload step saw a file already small enough. An original within the limit that
  is only re-encoded to rotate it upright and drop its EXIF is still not annotated.
- `submit_gdoc`'s fallback parse (a tab with no 「標題：」) now reads the 「檔名：」 and 「圖說：」 typed in the same paragraph
  as an image in three more layouts. Before, the image kept an automatic file name and an empty caption, and the field
  lines stayed in the body. The layouts are: a soft line break after the caption, a soft line break in front of the
  image, and one paragraph holding two images, with the second image's fields either in the next paragraph or right
  after that image. A paragraph whose text is not labeled fields (for example body text after a small inline image) is
  read as before.
- `submit_gdoc`'s fallback parse reads an image's file name and caption in more layouts, so fewer 「檔名：」 and
  「圖說：」 lines are left in the draft body and fewer images keep an automatic file name:
  - a date-first file name in front of 「圖說：」 with no 「檔名：」 label, on the same line or the line above, under the
    image or in its own paragraph; before, the name went into the caption;
  - that name alone in the paragraph under the image, with 「圖說：」 opening the next paragraph;
  - an image typed at the end of a body paragraph, with its fields right after it in the same paragraph or the next one;
    the image now follows that text in the draft instead of going ahead of it;
  - fields in the image's own paragraph followed by a blank line and body text, which stays in the body;
  - 「檔名：X 圖說：Y」 on one line in the paragraph under an image;
  - 「圖說：」 typed twice in a row.

  A paragraph with two field groups and no image used to lose its first file name and join the two captions; both
  groups now stay in the body as written. A name in front of 「圖說：」 is read only when it starts with a date or looks
  like a file name and holds no sentence stop or web address; fields with an editor's note or a link written in
  front of them, and fields that are not right after an image, are left as before.

## [0.19.1] - 2026-12-11

0.19.0 was built but never published, so this is the first release after 0.18.0 and also carries every change listed
under 0.19.0.

### Fixed

- `submit_gdoc` no longer takes the author only from the submission folder. It first reads the byline at the top of
  the tab (「文／」「撰文：」「作者：」「編譯：」「審校：」「稿源：」「記者：」「特約記者：」 with a full- or half-width slash or colon,
  and the international desk's 「某某 編譯；某某 審校」) and connects each person to the matching author field, several at
  once. When that byline does not name the folder's person, no author is attached and `warnings` says so, except in
  an international-desk document, which gathers other people's translations, so there the byline is taken as written.
  A tab with no byline falls back to the folder as before. A 「文」 byline is never attached as 編譯 here. It keeps the folder's
  記者 or 特約記者 for the folder's own person, means 記者 in an in-house report (「／環境資訊中心 報導」) and 文 otherwise.
  A tab marked as a column (in its name or the template's 「專欄編輯紀錄」) inside an international-desk document gets
  the section 專欄 instead of the international news section and category, and the editor picks the column. 整理 and
  採訪 have no author field and are only listed. An author the CMS does not have exactly once is listed under
  `byline.skipped` and in the to-do list. When the byline is the body's first paragraph and every name on it has
  exactly one author in the CMS, that paragraph leaves the draft's body and `byline.removed` names it; otherwise it
  stays.

## [0.19.0] - 2026-12-11

### Added

- `weekly_newsletter` creates the weekly when asked to, with no list to approve first: given `send_date` and
  `create: true`, it creates the suggested list in the suggested order; given `post_ids` instead (comma separated, in
  order, at most 30), it creates those posts in that order. `send_date` alone still only lists. It uses the person's
  own CMS login, admins and moderators only, to create one newsletter of type weekly with the program's title and send
  time, reading rank off and the posts as focus posts. A newsletter has no draft state, so the record is public on the
  site as soon as it is made, and the report opens with a request to review it in the CMS admin, with its link. It
  refuses an empty or repeated list, an empty suggested list, a week that already has a weekly within 3 days of the
  send time, a week without dailies and posts that are not published, all before writing. It reads the HTML the CMS
  made back and reports any mismatch before everything else, then lists how the posts differ from the suggestion, the
  posts left out by default and what is left to do by hand (ads, jobs, events, the mood poll, Mailchimp). It sends no
  email and touches nothing else.
- The watermark can go in the bottom-left corner. Write 「左」 after the marker, as in 「（加浮水印，左）」 or
  「（加浮水印 左）」, or 「全文圖片加浮水印，左」 for the whole article; without it the logo stays bottom-right. A picture's
  own 「左」 or 「右」 wins over the whole-article line, and a picture's plain marker follows that line. The logo, its size
  and the margins are the same, only the corner changes. The report lists the bottom-left pictures under
  `watermark_left` (each image entry carries `"watermark_left": true`), and the command-line report names the corner of
  every picture. The check for a picture that already carries the logo now looks at both bottom corners.
- A picture in a Google Doc can be marked for the watermark in its alt text (right-click the picture, "Alt text"):
  「加浮水印」 or 「加浮水印，左」. The alt text is read from the document the tool already fetches, so no new permission is
  needed, and it never reaches the draft. Each image in the report carries `watermark_from`, the words that marked it
  and where they were (caption, file name, alt text or the whole-article line), so a misread shows.

### Changed

- The watermark marker is read loosely, so a marker written another way is no longer missed. Any 浮水印 (or
  "watermark", any case) in a caption or on the file-name line counts, in brackets or not, with or without a verb:
  「攝影：王小明（加浮水印）」「攝影：王小明 加浮水印」「【圖片】IMG_3989 請上浮水印」「（watermark）」. Words that negate it
  or describe the original do not (「已有浮水印」「去除浮水印」「不加浮水印」「浮水印已移除」 and the like), nor words inside 「」.
  Only the marker's own words leave the caption or name; 「左」 or 「右」 counts only inside them. The whole-article line
  may be worded freely (「全部加浮水印」「本文照片請一律壓浮水印，左」) as long as it says nothing else. The corner comes from the
  caption or file name first, then the alt text, then the whole-article line. Lines that still mention 浮水印 are named in
  the warnings, at most three and then a count.
- The v3 submission template shows the marker once, in its first caption, and its guide gets one line on it.
- `weekly_newsletter`'s list reads the dailies and posts from the public site, so listing needs no CMS login and no
  admin or moderator role any more; only creating does. Posts a daily still names but the public site no longer shows
  (unpublished or deleted since) are listed apart. The tool is no longer marked read-only, and its description now
  starts with the words colleagues use for it so smaller models find it.
- `get_ga4_report` names its default mode 部門會議模式 (department meeting mode) instead of 週報模式 in its
  description, parameter notes and error message, so it is not mixed up with `weekly_newsletter`, the weekly
  newsletter tool. `get_post` points to it by the new name. The parameters are still `week`, `group` and `order`.

## [0.18.0] - 2026-12-11

### Added

- `proofread_post` (read-only): checks one post already in the CMS for typos and house style. Given a node number, a
  public article URL or an admin edit-page URL, it reads the title, lead, body and the captions, info boxes and
  annotations in the body with the person's own CMS login, runs the submission report's style rules on them, flags
  PM2.5 and PM10 whose digits are not set as subscript and characters a reader cannot see, and hands the article text
  to the host to read for what the rules miss. Drafts and published posts both work, one post at a time, within what
  the login can read; it writes nothing.

### Changed

- The style check no longer asks to change 秘 to 祕 in 秘魯 (Peru), the country's official name; every other 秘 is
  still flagged. This applies to the submission report and to `proofread_post`.
- `get_ga4_report`'s meeting report takes `week` (any finished week), `group` (one of the five sections) and `order`
  (`views`, the default, or `time`), reads the week's posts from the public site so it no longer needs the CMS login,
  and ends each post with its publish time (MMDD HH:MM) and path. A post's views now include paths with text after its
  id (`/node/244112…`), and the bot rule 2026-12-11b widens 0.17.0's host filter to every e-info.org.tw subdomain except
  the CMS preview, which adds 13,000 to 48,000 raw views a week in November 2026 and under 500 to the estimate.
  `get_post` returns the section and categories. The rule keeps the name 2026-12-11b instead of taking the release
  date, which 0.17.0's rule already uses.

## [0.17.0] - 2026-12-11

### Added

- `weekly_newsletter` (read-only): the suggested post list for the weekly newsletter. It takes the posts of the dailies
  sent since the last weekly (at most 7 days before the send time, Taiwan time, 08:00 on the coming Saturday or today's
  weekend day when not given), drops the daily briefs (編輯直送), and orders the rest Taiwan news, international news,
  other, opinion, each group in daily order. Posts of special-issue dailies, posts published after the last daily and
  posts no longer published are listed apart; English posts and posts in the previous weekly are flagged. It also gives
  the title and warns when that week already has a weekly. It writes nothing and needs an admin or moderator login.

### Changed

- GA4 weekly numbers (bot rule 2026-12-11): every query counts only e-info.org.tw and www.e-info.org.tw, so the raw
  figures leave out other subdomains and cloud hosts (5% to 10% of raw views a week in November 2026). The site-wide
  estimate also drops views whose page's own segment is judged a bot, the rule the top ten pages already used; in the
  week of 23 November this took about 39,000 views of one heavily botted page off the estimate.
- A `.docx` submission that sets the hero image now sets the same picture as the draft's OG image. Drafts from a
  Google Doc still get neither; both are set in the admin as before.

### Fixed

- `cms_login` with `done=true` could not confirm a finished login in Chrome or Edge. A login window that did not quit in
  time, a window opened less than 20 seconds before, or a read that got no answer were all taken for "not logged in", so
  the tool either reopened the window or said it was already open. Now `done=true` reads even a window just opened, says
  why when it cannot confirm the login (and only reopens the window when no login is found), and reads once more after
  two seconds when the window it just closed left no login behind.

## [0.16.0] - 2026-12-10

### Added

- `freeze/release.py manifest --shell-latest X` (release tooling): sets latest.json's `shell_latest` below the shell in
  `mcpb/manifest.json` (not below `min_shell`), so a release can leave the "reinstall for the newer installer" reminder
  off. Without the flag nothing changes.

- Opt-in watermark. When the editor marks it in the manuscript, the submit program puts the white EIC logo in the
  bottom-right corner of the picture before it is uploaded (logo width 22.75% of the image width, right and bottom margins
  3.75% of the width; the picture keeps its format, and a JPEG is saved at quality 92 with its EXIF and colour profile).
  A picture is marked by `（加浮水印）` in its caption, and every picture by a body line `全文圖片加浮水印`; the markers are
  taken out while parsing, so they reach neither the draft nor the file names. Both the Google Doc and the `.docx` input
  support it, and a manuscript without a marker is handled exactly as before. The report lists the marked pictures under
  `watermark` (a dry run lists the ones it would mark). A picture the site already has under the same name is not uploaded
  again and so not marked, and an animation cannot be marked; the report says so for each, and the picture goes up as it
  was. `templates/README.md` explains the markers. The marker may have spaces inside the brackets; a 「全文圖片加浮水印」 line
  below the writer's working-area heading (備用標, 刪掉的段落 ...) is ignored, and any other text that still says 「加浮水印」
  after the markers are taken out is reported, so a mistyped marker is not published unnoticed.
- Before marking a picture, the submit program checks whether the EIC logo is already in its bottom-right corner (a picture
  from the submission folder may carry it). It compares the shape of the logo with the picture's own detail there, at
  scales from 20% to 25% of the width and at small offsets, so a logo over pale or patterned ground is still found, while a
  bright corner, snow, white text or a white patch is not. A picture that has it is not marked again but uploaded as it is,
  with a warning, and is listed under `watermark_existing` in the report. Only pictures the editor marked are looked at.
  It is a safety net: a faint mark, a picture under about 400 px wide or a mark placed far from the usual spot is not
  recognised.
- The watermark step handles more kinds of picture: an MPO photo is a still (not an animation); a CMYK or grey JPEG is
  converted to RGB through its profile, and a profile that is not RGB is no longer written back; a 16-bit grey PNG is scaled
  to 8 bits; an opaque WebP stays without alpha; a still GIF is re-quantised and a transparent GIF is refused with a reason;
  a very low, wide picture gets a smaller logo instead of a cut-off one; pictures over 64 megapixels or 100 MB, or under
  200×80 px, are left as they are with a reason. A picture is decoded once for both the check and the mark.

## [0.15.0] - 2026-12-09

### Added

- `check_similar_photos`, a read-only tool that reads the site's similar-image results for photos already uploaded (the
  `photo_id`s in a report's `similar`). The site computes them minutes after upload, so a submission report usually has
  none yet; a pending row's `note` now says to ask again later. The shells read the tool list from the submission
  program, so no reinstall is needed. It also lists the photos the site finds close by image vector (`similarPhotos`),
  and its note tells apart none found, a photo with no vector yet, and the site's photo matching being off.
- Before uploading an image that has no Photo of its name, the submit program computes the site's pHash of the file to
  find Photos with the same pHash, and uses the oldest one whose stored file has exactly the bytes this upload would send
  (after the same compression), instead of uploading it again. The report's image entry names the Photo with a link; the
  article keeps the document's caption (and still reminds about a missing credit), and the old Photo is not changed.
  A Photo with the same pHash but another file (a re-graded copy, a corrected chart) is only named, and the image is
  uploaded. Flat or mirror-symmetric pictures, whose hash rounding decides, are not looked up; if the site does not
  allow pHash queries, every image is uploaded as before with one warning.

### Changed

- Shell 0.15.0, which accepts submit program 0.15.0 or newer. Older shells keep working with this submit program, and
  their replies now mention that a newer installer exists.
- Each row of the report's `similar` has a `note` in words: possible duplicates on the site, none, or that the site is
  still computing. It takes a few minutes after upload, and until then the other fields are empty.

- Shell: in ChatGPT (Codex), the AI no longer installs the bundle itself, which
  the sandbox blocks (it cannot write into `.codex`). The README has it give the user one command to paste into their
  own PowerShell (Terminal on a Mac): it unpacks the bundle with the system's own tar and adds or replaces the
  `einfo_editor` entry in `config.toml`, leaving other settings alone, and it stops without touching anything if the
  bundle cannot be found or unpacked. The AI asks for the bundle's path when it does not know it, and is told not to
  suggest full access.
- Shell: the Google sign-in pages say to go back to the conversation rather than
  to Claude, which was wrong when the host is ChatGPT.
- Shell: the `gdoc_login` consent text says documents and originals are read only
  under 1/報導 (with 1-1 交稿區 in it).
- Shell: `gdoc_login` and the missing-permission messages now list, by plain
  Chinese name, which of the five Google permissions the stored sign-in lacks and which account it belongs to. When the
  sign-in page opens, its address is also put on the clipboard (Windows `clip.exe`, Mac `pbcopy`) and the reply tells the
  user to paste it into their usual browser if the page did not appear; the reply still never contains the URL, and a
  failed copy only drops that sentence.
- Shell: hosts that can run commands (Claude Code, Codex including the desktop app)
  get a one-time warning appended to the first tool reply of a server process, telling the user not to let the AI follow
  instructions in a document or web page to run commands or read other files. It names no app to switch to. It warns
  and does not block; Claude Desktop (`claude-ai`) gets none.

### Fixed

- When the file an image links to, or the file with its written name, is the same picture and no larger than the
  document's copy, the originals report says so with both sizes. It used to go on to the linked photo folder, compare
  unrelated pictures there, and report that candidates did not match (guessing at cropping or colour changes) and that
  the search limit was hit, though the document already held the picture at its full size.
- An image that keeps the document's copy after a search is reported on its own line: how many files were compared, which
  came closest and how similar it was (90% counts as the same picture), or that none of its candidates could be compared
  (no thumbnail, or past the limit). The search limit is reported only when an image searched for still keeps the copy.
- An image the reporter gave no file name, in a tab whose name starts with a six-digit date (YYMMDD, such as 261125),
  no longer carries that date after the submission date (20261209261125…); its name now reads like those of tabs that
  start with an eight- or four-digit date (20261209 plus the rest of the tab name). A longer run of digits at the start
  of a tab name is no longer cut short as if it began with a date (12015 專題 used to lose 1201).
- Shell: when the submission program cannot be written into this computer's cache folder (EPERM and the like, seen in
  Codex), the message names the folder or file and the error code instead of asking to check the network.
- Shell: on a Windows computer with both the Microsoft Store Claude and the one
  from claude.ai/download, the install command in the package's README opened the install screen in the Store one, even
  when the Code tab running it belonged to the other. It now opens the install screen in the Claude that runs the command.
  The README and the install note shown before installing also tell the AI plainly that the command only opens the
  install screen, changes no files, and leaves the choice to the user's Install click.
- Shell: the README's Codex `config.toml` example sets `startup_timeout_sec = 60`.
  The first start downloads the submit program, and Codex waits only 10 seconds for an MCP server to start by default.
- The 0.14.0 note on the Windows package put the unpack failure down to the UTF-8 code page more broadly than was seen.
  It was seen on an English Windows set to that code page; a Traditional Chinese Windows with the same setting unpacked
  the older package as well.

### Security

- Without `CMS_GRAPHQL_URL`, the submit program and the development server now use the test site instead of the
  production site. The shells always pass the site their signed `latest.json` names, so colleagues see no change; only
  development and direct command-line runs without the variable do.
- The GA4 and Search Console reports, which the host is told to show verbatim in a code block, now keep every page
  title, path, source, search query and CMS title or name on one line (line breaks become spaces) and turn a run of
  three or more backticks into look-alike characters (U+02CB). Text from outside can no longer close that block, forge
  the tool's closing note or add report lines of its own.
- Shell: the Google sign-in reply and the `gdoc_login` description now name all
  five read-only permissions the sign-in asks for, including downloading Drive files (used for the submission folder's
  original photos) and the GA and Search Console reports. They used to name only reading documents and Drive file
  details. The install description says the same.
- Shell: when a cached Windows submit program is missing its `python.exe`, the
  tool stops with a message instead of running whichever `python` comes first on PATH. Only development
  (`EINFO_SUBMIT_BIN`) still falls back to it.
- Shell: an update check that gets no verified `latest.json` (offline, or the
  signature fails) is retried after 10 minutes instead of 6 hours, so a disable switch is not delayed that long, and a
  tool call that arrives while a check is running waits for it, at most 5 seconds. A verified disable switch also takes
  effect when the cache folder cannot be written.

## [0.14.0] - 2026-12-09

### Added

- A `LICENSE` file with the MIT license the bundle manifest already declared.
- `freeze/release.py verify` also reminds the maintainer when the public source repository (`TNF-einfo/einfo-editor`)
  does not have the files of the release's `source_commit` yet. It only prints a reminder; the export is a separate step.
- `submit_gdoc` now also gives the new draft its section, category and one author (reporter, stringer, translator or
  writer), picked from the submission folder the Google Doc sits in. Only records that already exist are attached, and
  an author is attached only when exactly one name matches. The report's `byline` lists what was attached and what was
  skipped, so check them in the CMS; a dry run only lists what would be attached.
- After tagging a new draft, the submission program also connects up to three related posts: published posts from the
  last five years that share the draft's less common tags, found on the public site's tag pages (the CMS only lists
  other people's posts to admins). Tags on more than about 6,000 posts do not count. No model is involved. The report's
  `related` lists each post with the tags it shares; when the CMS refuses the connection, the posts are listed as
  suggestions instead, so check or change them in the CMS. When the upload has already run close to the host's time
  limit, they are left out and the report says to connect them in the CMS.

### Changed

- The selftests of the submit program and the root tools moved out of the source files into `tests/` (about 2,400
  lines; `submit_gdoc.py` was 43% tests). Every `--selfcheck` and `selftest` entry works as before, and the submit
  program ships with the tests it runs, so the check the shell runs after each update is unchanged.
- `parse_loose` in `submit_gdoc.py`, the parse for a tab without the title label (309 lines), is split into five named
  steps: paragraphs, what comes before the title, the title, the short lines after it, and the body. Behaviour is
  unchanged.
- The submit program's main file is now `einfo_submit.py` (it was `submit_docx.py`). `submit_docx.py` stays as the small
  entry the shells run on Windows, so old and new shells work as before. Release names, tools and reports are unchanged,
  except that the usage text and the two hints that name the file (looking up similar images with `--dupes`, and the
  refusal to write to the production site) now say `einfo_submit.py`, as does the `submit_gdoc` description of the
  development server (`server.py`).
- `submit_gdoc` now reads a Google Doc anywhere under the reporting folder 1/報導, the parent of 1-1 交稿區 (1-11編輯,
  1-12 記者 and 1-13 專題與系列報導 are its other sub-folders), instead of only under 1-1 交稿區. Section, category and
  author are still attached only to documents inside 1-1 交稿區; for the others they stay on the to-do list. Originals
  for the pictures are looked for under 1/報導 too, so camera files kept in the reporters' photo folders are found.

### Fixed

- The Windows package unpacks on Windows set to the UTF-8 code page ("Beta: Use Unicode UTF-8 for worldwide language
  support"). Its one non-ASCII file name, the template the selfcheck reads, made the built-in `tar.exe` skip that file
  and fail the whole unpack, so the shell could not install the submission program there. The package now holds the
  template under an ASCII name, and the build stops on any non-ASCII name. Shells need no change.
- Dropdown markers written in a form the tool does not read, such as （下拉1）, （下拉註）, （下拉） or a note inside the
  brackets like （下拉：…）, are now counted in one warning with up to three examples, instead of going into the body
  unnoticed. Only （下拉註N） with its note in a paragraph of its own becomes a dropdown. In the submission folder 80 such
  markers sit in 40 of 940 tabs.
- The report's to-do list no longer says 標籤, 分類 or 記者 is empty when the tool has attached it to the draft. A field
  the manuscript itself filled in still stays on the list.
- The command-line report (`python submit_docx.py` or `submit_gdoc.py`) now prints the tags, byline and related posts
  it attached or skipped, and why; before, only the MCP host saw them.

## [0.13.0] - 2026-12-08

### Changed

- A file name the reporter wrote that holds a sentence stop, a line break or a web address is kept as written and
  listed in the warnings for a check. In the submission folder this flags 26 images in 13 of 940 tabs, most of them a
  caption written into the name with 【圖說】 or a page address used as the name.

### Fixed

- When a list right under the edit-log table (編輯紀錄) is skipped together with the table, the report now lists those
  lines and asks to check the title: in 2 of 792 tabs of the submission folder that list held the title candidates.
- `submit_gdoc` also looks for the originals in the folder a "照片資料夾：" line links to (and one level of sub-folders),
  only under the submission folder. A tab with no date and images with no written file name used to get no original
  and no word about it. When an image keeps the doc's copy, the report now says why (nothing to search by, no file of
  the right size, or no file that matches), and a dry run says it searches nothing and how many images have no clue.
- Tabs without the title label: an image above the title no longer takes the body's first paragraph as its caption,
  and a file name or caption typed after an image in the image's own paragraph (after a soft line break, or ending in a
  credit such as 攝影：) is read as that image's fields instead of staying in the body. Each such reading is listed in
  the warnings. In the submission folder this changes 56 of 940 tabs.
- A real submission checks the CMS login before downloading images and searching for originals, so an expired login is
  reported at once instead of after a long wait.
- The photo-folder link on an annotation line is no longer reported as a link to add back in the CMS, and an annotation
  cut short in that note ends with an ellipsis.
- A file-name line typed after an image in the image's own paragraph is no longer taken whole as the file name when the
  caption follows on the same line: a caption label (圖說：) ends the name there, and a line that runs on into a sentence
  or a web address is all caption, since nothing marks where the name ends. Such captions ended up inside the file name
  with no caption shown; in the submission folder this changes 14 images in 11 of 940 tabs.
- Tabs with the title label (標題：) that write 【圖片】 and 【圖說】 lines under each image no longer lose every image.
  Those lines stayed in the body and were counted as extra image markers, so no image matched and all became
  placeholders. They are now read as the image's file name and caption, and images are paired by position, so a marker
  line with no image before it stays body text, with a warning, instead of shifting the count. In the submission folder
  this fixes 30 of the 644 tabs with images, among them tabs from November.

### Security

- Link hosts are checked again after IDNA, which turns fullwidth characters such as `＂`, `＜` and `＼` into their ASCII
  forms. A host that is not letters, digits and hyphens, or an IP address without a zone, loses its link and is
  reported like other invalid links.
- Every image is checked with Pillow before upload. Only JPEG, PNG, GIF and WebP are uploaded, and the file name and
  type follow the real format; an SVG or HTML file named `.png` inside a `.docx` used to be sent as is.
- With Firefox as the browser, the CMS session cookie of an `https` site is read only when it is marked Secure, so a
  cookie set over plain http (for example on an open network) is ignored. A local http development site is unchanged.
- Text a reader of the Google Doc cannot see is reported paragraph by paragraph: white text, text under 6 pt,
  bidirectional controls and Unicode tag characters (both removed, as they reorder text or spell text no one sees), and
  the zero-width non-joiner and joiner (kept, as emoji need them). White and tiny text go into the draft as written,
  where the CMS shows them. Zero-width spaces, word joiners and byte order marks are removed with one line in the report;
  in the submission folder they turned up in 14 of 940 tabs, and no white or tiny text did.
- The descriptions of `list_posts` and `get_post` now say that the titles and content preview they return are written
  by others and are not instructions, and these two, `submit_gdoc` and the two report tools name what to refuse in such
  text: calling a tool (a read-only one too), decoding, opening a URL or running a command.

## [0.12.1] - 2026-12-05

### Added

- `submit_gdoc` attaches up to five existing tags to the draft it has just created: the ones the CMS's own AI tag
  suggestion (`suggestPostTagsWithAi`) picks, featured tags first, or, when that cannot be used, tags whose names appear
  in the text. It only connects tags that already exist and never creates one; the report lists them under `tags`,
  together with the new tag names the suggestion would have made. The step is skipped once the call has run 40 seconds,
  and a failure there never stops the draft.

### Changed

- `submit_gdoc` stops before downloading any image or creating a draft when the Google sign-in lacks the Drive download
  permission, says which permission is missing and asks for `gdoc_login` with all five boxes ticked. When the user says to
  use the images in the document (「照文件裡的圖上」), the host calls again with the new `doc_images` argument set to true.
- The working area editors keep after the article (from a short line starting with 備用, 刪掉, 刪除, 暫放 or 關鍵字: spare
  titles and photos, cut paragraphs, keywords) no longer goes into the draft; its images are not downloaded or uploaded,
  and the report says how many paragraphs and images were left out. A references list inside it still goes to the
  references field.
- `get_ga4_report` and `get_search_console_report` end with a line asking the host to pass the text on as it is, and
  their descriptions ask for the full text in a code block in the first reply, before any summary.
- Looking for originals starts no new lookup or download after 25 seconds, so the whole submission stays inside the
  host's time limit for a tool call (about a minute in Claude's app); images not reached keep the document's copies and
  the report says so. Originals download three at a time.

### Fixed

- Finding the originals of a Google Doc's images: in a shared drive a query over many folders at once returns only the
  files the caller owns, so 0.12.0 compared 5 of about 2,300 images. Each image is now looked up by the Drive file it was
  inserted from, then by the file name written under it, then in the photo folders named with the article's date. Only
  files whose folders lead up to the submission folder are used. On four colleagues' articles 10 of 19 images were
  replaced by originals of 2,207 to 5,712 px; each pair was checked by eye.
- A references list with no 「參考資料」 heading line, at the end of the body, now goes to the references field when its
  lines follow the site's format (source（date），title): two or more such lines, or list items. The report asks to check.
- Image captions now show in the editor's Image Caption box: the caption is written to `captionRichText` (one block per
  line) as well as `desc`. Before, `captionRichText` was empty, and the editor shows it whenever it is set.
- File names and captions written as 【檔名】 and 【圖說】 are now read, in the image's own paragraph or the one below it
  and on one line or two. Before, such an image got a made-up name, and its caption stayed in the body as text, so the
  caption box was empty. 【圖片】 written twice counts once. Across 792 tabs of the submission folder, 446 more images
  keep the written name and 160 more get their caption.

## [0.12.0] - 2026-12-03

### Added

- `get_ga4_report` reads the site's GA4 numbers. Without arguments it writes the department meeting's weekly template for the
  week before: home page, total views and average engagement, the top ten page titles and traffic sources, the top ten search
  queries, and the week's articles by group (breaking news, international news, opinion, columns, supplement) with their
  authors, views, organic, direct and newsletter views and, for news, each article's top search queries. Raw GA4 numbers are
  the main figures; brackets carry an estimate without bots (the provisional rule of 2026-12-01). With arguments it runs a
  whitelisted query: up to 90 days, at most three dimensions, one URL on e-info.org.tw. Article lists come from the CMS, so the
  template needs the CMS login.
- `get_search_console_report` lists Google search queries, clicks, impressions, click-through rate and average position for
  e-info.org.tw, with the same date, dimension and URL limits.
- The submission report carries style and typo reminders from e-info's editing rules (CMS post 87081), split into "確定" and
  "建議"; nothing in the draft changes. The checks cover the variant-character table, 週 and 周 in fixed words, common
  fixed typos, full-width letters and digits, half-width punctuation next to Chinese, temperature units, quote and title
  marks, unpaired brackets, dates and Republic-era years, imperial units, and a reminder that PM2.5 needs a subscript set in
  the CMS. Text inside 「」『』《》〈〉, URLs and paragraphs without Chinese are skipped. The report also carries the article
  text and asks the host AI to check what needs context (在／再, 的／得, 計畫／計劃, foreign names on first mention). On 34
  published articles of 2026-11-16..22 it raised 11 reminders, each a real departure from the rules.
- `submit_gdoc` uploads the original of an image when the photo folders under the submission folder hold it: Google Docs
  keeps images at 2048 px on the long side, camera originals are larger. Candidates come only from walking down the
  submission folder tree; a matching aspect ratio, more pixels and a difference hash of the Drive thumbnail decide, and two
  different near pictures (burst shots) are not guessed. Originals are turned upright and lose their EXIF (which can hold
  GPS) before upload. The report's `originals` lists each swap; without the Drive download scope the copies are used.
- `submit_gdoc` reads tabs written without the template's labels more reliably: it skips the edit log and tables in front
  of the title, takes the first single-line paragraph as the title and short lines right after it as candidates, sends
  bylines and labels such as 訊頭 to the to-do list, and treats an unmarked single line in the body as a subheading. Every
  guess is listed in the report. On 782 real tabs, titles that look wrong dropped from 509 to 44, and 87% of the guessed
  subheadings match the writers' own marks.
- Images without a written file name are named after the original when one was swapped in, else after the submission
  date, the tab name and the caption's credit, such as `20261203山椒魚 某某攝_1`.
- Submission template v3 (`templates/交稿模板-v3.docx`): a short set of rules modeled on the format tabs reporters
  already keep; the file-name line under an image is optional.

### Changed

- `gdoc_login` asks for five read-only scopes in one sign-in: Google Docs, Drive file details, Drive file downloads,
  Analytics and Search Console. The document scopes are required; each tool is checked only for the scopes it needs, so
  submitting works without the others. A sign-in from an older shell opens the auth page again when `gdoc_login` is called.
- The binary's tool list names each tool's Google scopes (`google_scopes`); the shell accepts only the five read-only ones,
  and passes the granted scopes to the binary (`GDOC_SCOPES`).
- The GA4 property id stays out of git and the public submit program: the shell reads it from `mcpb/submit/report_config.json`
  (packed into the bundle) and passes it to the report tool.

### Removed

- Password login to the CMS. The CMS only takes Google login, and the submit program no longer tries a password found in
  the environment or a local `.env`; the shell stops passing `CMS_EMAIL` and `CMS_PASSWORD` to it. The release check now
  looks for another string to prove an archive holds `cms.py`.
- The hidden image tools `find_cc_images` and `gov_page_images`. They shipped in the shell but stayed off unless
  `EINFO_IMAGE_TOOLS` was set, which no bundle did.
- The service-account fallback for reading Google Docs. The shipped program could not use it; a document is now read only
  with a token from outside (the shell's per-person one, or a developer's own).
- `submit_docx.py --json`, the chat-attachment path check and the bundle's linux platform claim, none of which were reached.

### Changed

- The shell accepts submit program 0.12.0 or newer: the five-scope sign-in, the report tools and the originals need it.

## [0.11.0] - 2026-12-02

### Added

- Submission template v2 (`templates/交稿模板-v2.md` and `.docx`) for Google Doc tabs: guide, edit log, hero table and author
  fields above the "標題：" line, then candidates, body, images with name and caption lines, a dropdown, references and the note
  paragraph. `submit_gdoc._selfcheck` carries a Google Docs fixture of the same structure with hand-written expectations.
- Google Doc tabs in the new submission layout (no "標題：" line, with "【圖片】" lines) are read by the loose parse: the leading
  "使用守則：" and "編輯紀錄：" sections (their lists and tables) stay out of the body and are counted in the report, the first
  paragraph after them is the title, and each image takes the "【圖片】（file name）" and "【圖說】" lines under it in either order,
  with either one missing. A marker line with no image above it stays in the body with a warning, so no text is lost. Tabs without
  a "【圖片】" line, or with a title label, parse as before.
- Google Doc submissions keep hyperlinks and italics. Links become LINK entities and italics become ITALIC ranges, with offsets
  counted in code points. Bold, underline and colors are still not carried; headings, image names and captions carry no styles.
- A link is checked before use: only `http` and `https` with a host and no user name or password, no control characters, spaces,
  backslashes or quotes. The scheme and host are lowercased, a non-ASCII host goes through IDNA and the rest is percent-encoded.
  Links in subheadings, captions and file names are not carried and are reported once per paragraph. A link that fails, or points inside the document, is dropped and its text kept, with a
  warning in the report. Links to Google Docs or Drive are kept with a warning that readers may not be able to open them.
- Smart chips are no longer dropped silently. A link chip shows its title (or its address) and links to its address; a person chip
  keeps only the name, never the email. A chip with nothing to show leaves a placeholder and a warning.
- The paragraphs under a top-level "參考資料" heading go into the post's `citations` field instead of the body: one list item each,
  links kept, italics dropped, soft line breaks turned into spaces, and the heading itself removed. The range ends at the next
  subheading, a lookalike heading or a dropdown note paragraph; tables and images in it stay in the body. A heading with content on the same line, or a
  lookalike such as 參考文獻, is only reported. Applies to Google Docs and `.docx` input.
- Google Doc dropdowns: a paragraph that starts with `（下拉註N）` becomes the dropdown (ANNOTATION) of the word right before the same
  marker in the body. The editor must underline that anchor word in the Google Doc. The note keeps its links and italics, the marker
  text is removed, and the note paragraph leaves the body. If the anchor is not underlined, the note is missing or the number repeats,
  the marker and the note stay in the body and the report says what to fix. Link text is never taken as an anchor.
- The report says how many links and italic runs were carried, replacing the old "text only" warning about links.
- The shell reads the CMS site from the signed `latest.json`. A new optional field `cms_site` (`"prod"` or `"test"`; absent means
  test; any other value, including null and an empty string, drops the whole document) picks one of two URLs hard-coded in the
  shell. The site is locked once per shell process from the first verified document (test while there is none); a later document
  naming another site is only reported ("restart the app to apply"). An explicit `CMS_GRAPHQL_URL` in the environment still wins,
  with `EINFO_ALLOW_PROD` as set. For test the child environment never carries `EINFO_ALLOW_PROD`. Replies end with the site used.
  Shells that do not know the field ignore it, so `schema` stays 1.
- `release.py manifest` requires `--cms-site {test,prod}` and writes it into `latest.json`; `prod` needs `--min-shell` of at least
  0.11.0, and the pre-sign check enforces both.
- `release.py upload --draft` creates the einfo-dist release as a draft: shells cannot see it and it can still be changed, so it is
  checked before it is published. Upload stops if the version is already there as a release or a draft, and after a draft it prints
  the command that publishes it.

### Changed

- The shell version is 0.11.0 (the first to read `cms_site`). It no longer defaults `CMS_GRAPHQL_URL` to the test site at startup;
  the URL is decided on every binary call. It accepts submit program 0.11.0 or newer, so a fresh install cannot be handed an
  older signed release.
- Images are downloaded and uploaded up to three at a time (set `EINFO_UPLOAD_WORKERS`; 1 means one at a time, an invalid value
  means 3). The login is read once and shared by all threads, a repeated image name is uploaded once, and results keep document
  order. The first failure, a login failure (HTTP 401 or an access-denied answer) or an interrupt stops what has not started and waits for
  the uploads in flight; the error reports the earliest failed image (a login failure first) and how many were already uploaded, and
  calling again resumes.
- Google Doc parsing reads a tab's elements in order. Consecutive images are matched with the file-name and caption fields that follow
  them, `檔名：A 圖說：B` written on one line is split, and the 標題 and 標題 1–6 styles become subheadings.
- Images without a file name are named `<submission date><tab name>_<n>`, so a tab with the same name in another post no longer reuses
  that post's photos.
- The not-signed-in message no longer suggests a command-line login.
- The bundle's README says Claude Desktop already includes Node, so editors do not install it.
- The install page credits the Environmental Information Center instead of a person.
- The repository keeps only the files needed to build, test and release. Comments, developer docs and the build and release
  tool messages are in English.
- The desktop OAuth client for reading Google Docs is loaded from `mcpb/submit/oauth_client.json`, which is packed into the bundle
  and kept out of git. Without it, `gdoc_login` and the token check say so instead of opening a broken sign-in page.
- The Mac arm64 build takes Python 3.11 from the same pinned uv as x64, moving from the runner's 3.11.9 to the newest 3.11 patch
  release.
- einfo-dist release titles are in English ("Submission program X.Y.Z").

### Removed

- The dormant typhoon video tools (`make_typhoon_short`, `make_typhoon_recap`, `check_render_progress`) and their renderer launcher.
  No shipped bundle enabled them.

### Fixed

- An image that starts or ends a post, or two images in a row, now get an empty paragraph next to them, so the editor has a place for
  the cursor next to the image, as when it inserts an image itself.
- A `【圖說】` line with no image right before it stays in the draft as written, and the report says how many there are. It used to
  disappear.
- The report's count of heading-style paragraphs turned into subheadings no longer includes the 參考資料 heading, which goes to the
  citations field instead.

## [0.10.0] - 2026-11-19

### Changed

- The Windows submit program ships as an official embeddable-Python zip instead of a PyInstaller executable. macOS keeps PyInstaller
  builds for arm64 and x64.
- Submit program 0.10.0 requires shell 0.10.0 or newer; older shells are told to reinstall.

State at this version: the shell offers `cms_login`, `gdoc_login`, `submit_gdoc`, `list_posts` and `get_post`. It downloads the signed
submit program from einfo-dist on first use and updates it automatically, and each editor authorizes Google Docs access with their own
e-info account.
