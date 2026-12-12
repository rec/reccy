# Release a version

Start on a clean `main` branch with permission to push and create GitHub
releases. For a new project, [publish the docs](documentation.md) and
commit any setup files first.

```sh
uv run reccy release
```

This publishes documentation, runs project checks, bumps the patch
version and creates a GitHub release. Use `minor` or `major` for a larger
version change. A documentation failure stops the release before the bump.

## Include PyPI

Configure your PyPI credentials for `uv publish` first. For example, to
publish a minor release to both GitHub and PyPI, run this single command.

```sh
uv run reccy release minor --publish
```

If GitHub succeeds but PyPI fails, check which files reached PyPI.
Build from the exact release tag into a fresh directory and use
`uv publish` with only the missing files. Running `reccy release` again
would bump the version a second time.
