# Releasing a project

From a clean checkout on `main`, run:

```sh
uv run reccy release patch
```

The version part can be `patch`, `minor`, or `major`; omitting it selects `patch`.
The release proceeds in this order.

1. Require a clean working tree on `main`.
2. Build and push documentation using the same operation as `reccy docs`.
3. Preview the new version and reject existing local or remote tags.
4. Run pytest, Ruff, ty, pyupgrade, and the whitespace check. Stop if verification
   changes tracked or untracked source files.
5. Build the application with PyInstaller when its installation entry point
   exists, including the existing platform-specific packaging and signing steps.
6. Bump the version, commit it, push it, create and push its `v` tag, and create
   a GitHub release with generated notes.

For ordinary Python packages, versioning uses `uv version`, `pyproject.toml`, and
`uv.lock`. Projects with a dynamic version must use maturin; their Cargo version
and workspace lock are updated instead.

To publish to PyPI in the same release, configure registry credentials first.

```sh
uv run reccy release minor --publish
```

After creating the GitHub release, this builds into a temporary directory
and publishes only the new distributions. Existing `dist/` files are untouched.
If publication fails, check the GitHub tag and PyPI for partial uploads.
Rebuild from the exact tag in a fresh output directory and use `uv publish`
with the missing filenames. Running `reccy release` again bumps the version.

Documentation publication is required and initializes missing Pages settings
automatically. For a new project, run `reccy docs` and commit any new landing page
or ignore-file changes before releasing. Any documentation build, push, or Pages-setup
error stops the command before version changes, release commits, tags, or GitHub releases. GitHub's Pages
deployment runs asynchronously after the documentation push.
