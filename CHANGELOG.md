# Changelog

All notable changes to DevKubbe are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).
The section of a version becomes its GitHub Release notes (`scripts/release_manifest.py`).

## [Unreleased]

### Added
- Terminal: sessions also work when the core runs on Linux or macOS (tested on Linux only). There is no desktop package for
  them yet.

### Changed
- Terminal: when DevKubbe quits, all sessions end at the same time instead of one after another.

## [0.9.10] - 2026-12-26

### Changed
- Interface: flat colors instead of color gradients in the menu, top bar, panels, cards, dialogs, progress bars and flow
  charts. The soft light spots in the background and the moving shine on cards are gone. Layout and colors stay the same.
- README: new screenshots with the flat colors.

### Fixed
- Inbox: a short outage while a site is being deployed no longer sends a notification. A connection that keeps failing for
  30 minutes does, and it is repeated once a day until it works again.

## [0.9.9] - 2026-12-26

### Changed
- Apps: one card per app. Android and iOS status, rating, downloads, reviews, the 30-day chart and the last sync are on the
  same card; each store row opens its own page. Sorting cards by downloads uses the total of both stores.
- Apps: the cards come first; the downloads table and the download trend are below them.

## [0.9.8] - 2026-12-25

### Added
- Try DevKubbe without any site of your own: `scripts/demo_data.py` fills an empty folder with invented sites. The README
  now shows screenshots made from it.
- The server command line speaks English and Turkish (`PCC_LANG`).
- Docker: `PCC_ALLOWED_HOSTS`, `PCC_WEB_DIR`, `PCC_EGRESS_ALLOW`, `PCC_SECRET_KEY_FILE` and `PCC_UPDATES_DIR` can be set in the
  environment of the shipped compose file.
- Apps: a "Downloads per app" table with Android and iOS side by side and the total of both stores. The Android and iOS
  entries of one app share a row (same store ID, or a matching name in the same project); an entry without a clear match
  keeps its own row and says so.

### Changed
- English interface: rule names, recommendations, finding messages, health texts and country names are now translated.
- All visits to your sites (crawler, home page and SSL checks, images, security check, AI crawler check, verification) share
  one limit per server: at most 2 requests at a time and at least 1 second between them.
- The AI crawler check says in its User-Agent that DevKubbe is simulating the crawler.
- Calendar items that work in web panels start only when "Experimental features" is on.
- A fresh install no longer shows a health warning for things nobody has set up yet.
- Apps: every download number says which store it comes from. Cards carry an Android or iOS band, the summary lists
  Android, iOS and both together, and the two stores have clearly different colors everywhere, including the charts.
- Apps: the weekly number shows how many days were measured ("2 in 3 days") while a store report is late.
- Apps: in the default order and by name, the Android and iOS cards of one app are next to each other. The search finds
  store names such as "ios" or "Google Play".

### Fixed
- Restoring a backup from the English interface: the confirmation word "RESTORE" was rejected.
- Two processes starting on an empty data folder at the same moment could break the first start.
- Blog center: the post list no longer runs out of the window to the right.
- After importing a transfer package the server now says that every password has to be reset.

### Security
- Dependencies with known vulnerabilities updated (Vite, React Router, zip, cookie and development tools).
- Claude sessions: more ways of writing `git` commands are blocked.
- Releases: the installer is built without access to the signing key; the key is used only in a separate signing step.

## [0.9.7] - 2026-12-24

### Added
- Apps: total downloads on the cards, in the list and on the app page, with the first measured day. The first sync reads
  the history the stores still provide (App Store: about one year; Google Play: every month in the report bucket).
- Apps: a "Needs attention" list (rejected versions, policy issues, crash and ANR rates above Google's limit, low
  ratings without a reply, sync errors), each linking to the matching tab.
- Apps: download trend of all apps per store (30, 90 or 365 days), recent status changes and recent reviews.
- Apps: a 30-day download line and the change against the previous week on every card, the store version and its update
  date, active devices on the Android app page, and sorting by the last 7 days.

### Changed
- Apps: sorting by downloads uses the total; the last 7 days are shown below it.
- Contributing: a ready-made prompt for AI assistants, steps for Linux and macOS, and a separate data folder for
  development.
- A fresh clone builds in development mode without the packaged core.

## [0.9.6] - 2026-12-24

### Added
- First run: a welcome step asks what you will use DevKubbe for and tidies the menu accordingly; the home page shows
  "Your first steps" and the menu shows an entry while the setup is unfinished.
- Setup with an AI assistant (administrators only): chat with an assistant installed on your computer, or copy the
  prompt into any assistant and paste the plan back. Nothing is added until you review the plan and confirm it.
- Pages whose requirements are missing show an introduction with the next step, and open by themselves once the
  requirement is met.
- "What is this page for?" help on every page title, with explanations of the terms used there.
- Settings › Menu layout: hide and reorder pages; "All pages" always lists everything.
- Projects can be added with only a site address; a folder is no longer required.

### Changed
- Values that were never measured are shown as "not measured yet" instead of 0.
- A connection that was never set up is no longer counted as a connection problem.

## [0.9.0] - 2026-12-14

First public open-source release under the MIT License.

### Added
- English user interface next to Turkish; the language follows the system and can be changed in Settings and in the
  welcome dialog.
- Backend messages are translated for English clients (`Accept-Language`); AI assistants answer in the chosen
  language.
- Installation profiles (`profile.yaml`) for installation-specific defaults; example profiles in `profiles/`.
- `docker-compose.quickstart.yml`: one-command server with an automatically generated server key.
- Releases on GitHub with signed in-app updates (`latest.json`); server images on GHCR.
- Experimental-features switch: Chrome-driven Search Console / Play Console automation is off by default.
- First-use notice for Terminals.
- Database baseline (`baseline.sql`) replacing migrations 0001–0064 for new installs.

### Changed
- The clone folder for AI work moved under the data folder; dates and times use the configured/system time zone.
- Documentation rewritten in English (`docs/`); a Turkish README is kept.

### Security
- Secret scanning (gitleaks) and Dependabot in CI.
