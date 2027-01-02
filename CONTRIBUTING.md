# Contributing

## Running the tests

The protocol package (`custom_components/bonaire_myclimate/myclimate`) and
the scripts need only Python 3.12 or newer, with nothing installed:

```
python -I -m unittest discover -s tests/protocol -t .
python -I -m unittest discover -s tests/scripts -t .
```

The Home Assistant layer is tested in CI with
`pytest-homeassistant`, or `pytest-homeassistant-custom-component` before Home
Assistant 2026.11 (see `requirements_test.txt` and
`.github/workflows/ci.yml`). CI also runs ruff, mypy, hassfest and the HACS
checks, and fails below 95% coverage on the newest Home Assistant.

The protocol package imports nothing from Home Assistant, and its CI job
installs nothing, so that stays true. See
[docs/architecture.md](docs/architecture.md).

## Compatibility markers

Every fallback for an older Home Assistant carries a comment where it lives
(code, tests, CI, tool settings):

```
# compat(YYYY.M): <what to delete>
```

`YYYY.M` is the release that made the fallback unnecessary. Once the minimum
in `hacs.json` reaches it, `tests/protocol/test_compat_markers.py` fails and
lists what to delete. The scanner is `tests/compat_markers.py`.

CI runs the Home Assistant tests on the minimum, where every fallback takes
its old path, and on the newest release the test plugin supports, where it
takes the new one. `tests/integration/test_compat.py` checks each detection
against the release that made it unnecessary.

## Minimum Home Assistant version

New Home Assistant features are used where they exist, with a fallback to
the old way where they do not. Raising the minimum is a maintainer's
decision, guided by:

- The share of opted-in installs (Home Assistant's analytics,
  analytics.home-assistant.io) on a release below the candidate minimum,
  counting all installs, also those already below the current minimum.
  Around 3% is the usual comfort level; it is a guide, not a rule. The
  candidate is a marker's release (every marker at or below it is retired)
  or the first release of a year.
- A Home Assistant change that cannot be detected while the integration
  runs, so there is no fallback to write.

The scheduled CI run reports the shares each week
(`script/analytics_report.py`): by marker release, by year and by version,
with what is under 3% flagged and the newest such candidate named. It only
reports: it never fails the run.

To raise it: change `hacs.json`, the README's requirements and the CI leg
of the minimum, then delete what the marker test lists.

## Cutting a release

1. Bump `version` in `custom_components/bonaire_myclimate/manifest.json`.
2. Make sure `hacs.json` holds the minimum Home Assistant version for it.
3. Merge to the default branch with CI green.
4. Create a GitHub release whose tag equals the manifest version, with no
   `v` prefix.
5. Write the release notes: what changed for users, and anything they must do.
