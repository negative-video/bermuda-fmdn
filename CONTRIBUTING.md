# Contributing

Bug reports and pull requests are welcome at
[negative-video/bermuda-fmdn](https://github.com/negative-video/bermuda-fmdn). Please do not report problems
with this fork to the upstream projects.

## Reporting a bug

A useful report says what you expected, what happened instead, and how to make it happen again. Attach:

- the integration's **Download diagnostics** file (Settings → Devices & services → Bermuda → three-dot menu);
- the output of the `bermuda.dump_devices` action with `redact: true`, if the problem is about one device.

Both are redacted, but read them before posting.

## Setting up

You need Python 3.14 and [uv](https://docs.astral.sh/uv/) (or plain `pip`).

```bash
uv venv .venv
uv pip install --python .venv/bin/python -r requirements_test.txt
```

On macOS also install `dbus-fast` into the virtual environment; Home Assistant's Bluetooth test fixtures need it.

[ARCHITECTURE.md](ARCHITECTURE.md) explains how the modules fit together.

## Checks

Run these before opening a pull request. CI runs the same ones.

```bash
scripts/lint    # ruff, formatting, JSON and YAML checks, bandit, codespell (through pre-commit)
scripts/test    # the test suite; coverage must stay at or above 95%
```

- Branch from `fmdn-learning`, the default branch.
- New behaviour needs a test. The maths modules (`position.py`, `map_layout.py`, `room_filter.py` and friends)
  have no Home Assistant imports so they can be tested on their own; keep them that way.
- Every string a user sees belongs in `strings.json` and `translations/en.json`, which must stay identical.
- Write comments and user-facing text in plain language.

## Releasing

1. Set the new version in `custom_components/bermuda/manifest.json`.
2. Add a `## [X.Y.Z]` section to [CHANGELOG.md](CHANGELOG.md).
3. Commit, push, then run `scripts/release X.Y.Z`. It checks both of the above, tags `vX.Y.Z` and pushes the tag;
   the Release workflow builds the zip and publishes the GitHub release with that changelog section as its notes.

## Licence

By contributing you agree that your contribution is licensed under the project's [MIT License](LICENSE).
