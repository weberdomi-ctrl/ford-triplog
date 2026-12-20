# Ford Triplog repository instructions

## Branches

- `main` holds the stable releases only. Never develop on it or branch new work from it.
- `2.9.0` is the development branch for the 2.9 series. Start every 2.9 feature or fix branch from the current `2.9.0` and open the pull request against `2.9.0`.
- `2.8.0` is the maintenance branch for the 2.8 series (2.8.x fixes only). Do not build 2.9 features on it or on `main`: `2.9.0` contains changes they lack (coordinator split into `coordinator_*.py` modules, charge fixes, charge log, test harness).
- `test/2.9.0-live` is the maintainer's live test branch: `2.9.0` plus open pull requests. It is not a base for new work.
- Before starting, check which branch is current and fetch it. When in doubt, ask instead of guessing a base.

## Release workflow

- Keep `2.8.0` as the development branch for the 2.8.0 series.
- Create a dedicated branch for each release in a series, starting from the relevant commit on that series' development branch: `2.8.0` for 2.8.x, `2.9.0` for 2.9.x. Never create a 2.9 release branch from `main` or `2.8.0`. Follow the established 2.7.0 release workflow and naming conventions.
- Make the release-specific version and build updates on the dedicated release branch only, not on feature branches. Keep the version in `custom_components/ford_triplog/manifest.json` aligned with `VERSION` in `custom_components/ford_triplog/const.py`, and set `BUILD` there for the release. Build numbers start with the version digits (2.9.0 → `290NN`).
- Write GitHub entries in English. Replies to issues opened in German may be in German. Release notes and push and merge messages are always in English.

## Versioning from 2027.1.0

- The 2.9 series is released as stable **2027.1.0** (planned January 2027). From then on, versions follow calendar versioning like Home Assistant: `YYYY.M.N` (`2027.1.0`, hotfixes `2027.1.1`), pre-releases `YYYY.M.NbN` and `YYYY.M.NrcN` (`2027.1.0b1`, `2027.1.0rc1`). No leading zero in the month.
- `BUILD` is year, two-digit month and a running number: `2027.1.0b1` → `20270101`, the next build in that month `20270102`. `test/release_version.py` enforces both schemes.
- Until then, the 2.9 betas keep `2.9.0-beta.N` / `290NN`, and the 2.8 maintenance line keeps `2.8.N` / `28NNN`.
- Breaking changes are no longer visible in the version number: list them in a "Breaking changes" section of the release notes.
- Branches from 2027.1.0 on: development happens on `dev` (created from `2.9.0` together with the first 2027.1.0 pre-release); feature and fix branches start from `dev` and pull requests target `dev`. The live test branch becomes `test/dev-live`. Release branches are `release/YYYY.M.N`. `2.9.0` is then no longer used for new work.
- GitHub tags and releases use the plain version (`2027.1.0`, `2027.1.0b1`); pre-releases are marked as pre-release on GitHub.

## Checks before a pull request

- `python -m pytest test -q` (stubbed Home Assistant) and, on `2.9.0`, `python -m pytest tests_ha -q -o asyncio_mode=auto` (real Home Assistant, Python 3.14, see `tests_ha/requirements.txt`).
- Translations: every new UI text goes into `strings.json` and `translations/en.json` (identical), plus `de.json` and `pl.json`; `test/test_translations.py` enforces this.
- The repository is public: no personal data (VINs, home addresses, home coordinates) in tests or fixtures.
