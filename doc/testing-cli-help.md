# Test command-line help

Install `reccy` and `pytest-regressions` as development dependencies.
Add this line to your top-level `conftest.py` once.

```python
pytest_plugins = ["reccy.pytest_plugin"]
```

Pass your CLI entry point and the subcommands you want to check.
This example tests reccy's own CLI.

```python
from reccy.cli import main
from reccy.pytest_plugin import CliHelp

def test_help(cli_help: CliHelp) -> None:
    cli_help("reccy", main, subcommands=["docs", "release"])
```

Omit `subcommands` for a single command. If your entry point requires
an argument list, import `sys` and pass `lambda: main(sys.argv[1:])`.

Run `uv run pytest -k test_help`. The first run fails and writes the
expected help text. Review it, rerun the test and commit the file.

For an intentional change, run `uv run pytest -k test_help --force-regen`.
Check the updated options and defaults, then rerun without the flag.
