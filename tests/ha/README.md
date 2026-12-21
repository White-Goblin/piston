# Tests against a real Home Assistant

The stdlib suite in `tests/` runs everything with stubs in place of Home Assistant, which is fast and has no dependencies
but cannot prove Home Assistant-specific code (config flows, entity registration, availability, the Store, repair issues).
This folder runs the integration inside a real Home Assistant using
[pytest-homeassistant-custom-component](https://github.com/MatthewFlamm/pytest-homeassistant-custom-component).

It is a development tool only: the plugin and the normal test run need none of it, and
`python3 -m unittest discover -s tests -t .` does not touch this folder.

```
uv venv .venv-ha --python 3.14
uv pip install --python .venv-ha/bin/python -r tests/ha/requirements.txt
# hold the versions Home Assistant pins (pip and uv ignore its package_constraints.txt otherwise)
uv pip install --python .venv-ha/bin/python -r tests/ha/requirements.txt \
  -c "$(.venv-ha/bin/python -c 'import pathlib, homeassistant; print(pathlib.Path(homeassistant.__file__).parent / "package_constraints.txt")')"
.venv-ha/bin/python -m pytest tests/ha -q
# with coverage of the integration (configuration in tests/ha/.coveragerc):
.venv-ha/bin/python -m pytest tests/ha -q --cov --cov-config=tests/ha/.coveragerc
```

CI runs this suite as the `ha-tests` job of `.github/workflows/tests.yml` (Python 3.14 and a coverage floor of 95 percent that
protects the quality scale `test-coverage` rule), twice: `pinned` uses the requirements here (the release the integration was
verified against), and `latest` installs the newest test plugin fresh on every run, with the Home Assistant release that plugin pins.
The plugin can lag behind Home Assistant releases, so `latest` is not always the newest Home Assistant: the job then raises a "Not the
newest Home Assistant" warning, and the newest release has to be checked by hand. The `latest`
run also happens weekly on a schedule; it is allowed to fail (`continue-on-error`) because its job is to warn that an upgrade needs
work, not to block a merge. Both runs then reinstall under the release's own `package_constraints.txt`, so a library such as habluetooth cannot drift to a version that Home Assistant release never ran. The steps live in `.github/actions/ha-tests`, which the release workflow reuses: a release is
published only when both the `pinned` and the `latest` run pass, with no `continue-on-error`. When you change the pinned Home Assistant release in
`requirements.txt`, change the Python version in that job in the same commit.

## What the coverage number covers

`.coveragerc` measures the `custom_components/piston` package and leaves out `proto/`, which is a verbatim copy of
`piston_device/proto` (kept identical by `scripts/sync_proto.py` and a test); much of it only runs on the device. Counting the copy as
well still gives 95%. `test_client_protocol.py` runs the client's own unit tests (they use no Home Assistant classes) under this
suite so the pairing, authentication and reconnect paths that need a misbehaving or absent device are included; without them the
configured number is 97%.

`requirements.txt` pins the release that matches the Home Assistant version the integration was verified against
(2026.10.0, the minimum hacs.json declares). The device is played by the real `piston_device` protocol server on the loopback interface, so the tests
exercise the real protocol end to end.

The fixtures also fail a test that leaves a timer or task running after the entry is unloaded, which is how
`config-entry-unloading` (quality scale, Silver) is checked.
