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

## Checks before a pull request

- `python -m pytest test -q` (stubbed Home Assistant) and, on `2.9.0`, `python -m pytest tests_ha -q -o asyncio_mode=auto` (real Home Assistant, Python 3.14, see `tests_ha/requirements.txt`).
- Translations: every new UI text goes into `strings.json` and `translations/en.json` (identical), plus `de.json` and `pl.json`; `test/test_translations.py` enforces this.
- The repository is public: no personal data (VINs, home addresses, home coordinates) in tests or fixtures.
