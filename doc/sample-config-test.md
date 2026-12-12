# Test a sample configuration

Use this test to keep a published TOML example in sync with your settings
and their field comments.

```sh
uv add --dev reccy pytest-regressions
```

Enable the fixtures in your top-level `conftest.py`.

```python
pytest_plugins = ["reccy.pytest_plugin"]
```

For example, save the [settings model](settings.md) in `weather/settings.py`
and import it in your test file.

```python
from reccy.pytest_plugin import SampleConfigRegression
from weather.settings import Settings

def test_sample(sample_config_regression: SampleConfigRegression) -> None:
    sample_config_regression(Settings)
```

Run `uv run pytest -k test_sample`. The first run fails and writes
`doc/sample-config.toml` under the nearest parent containing `.git/` or
`doc/`. Review the example, rerun the test and commit the TOML file.

For another model, use a separate test and pass a distinct path such as
`path=Path("doc/station.toml")` from `pathlib`.

After an intentional change, run `uv run pytest -k test_sample --force-regen`.
Review the diff and rerun without the flag.
