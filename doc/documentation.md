# Publish documentation

Run these commands from the directory containing `pyproject.toml`.
The Python package should be beside it and match the project name,
with hyphens replaced by underscores.

```sh
uv add --dev reccy
uv run reccy docs --build-only
```

Edit `doc/index.md` and link to your Markdown guides in `doc/`.
The API reference comes from your Python package. Run the local build
again to check links and pages. It prints the path to the generated index.

## Publish to GitHub Pages

Sign in with `gh auth login` and check that you can push to `origin`.
Commit your guides and any new `.gitignore` rule. Leave generated HTML
out of your source branch.

```sh
uv run reccy docs
```

The first publication enables Pages if needed. If Pages is already
configured, it must serve the root of `gh-pages`. Deployment can take a
few minutes.

Use `uv run reccy docs --force` to republish an unchanged commit.
