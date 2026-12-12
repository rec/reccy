# Publishing documentation

Run from the project root:

```sh
uv run reccy docs
```

This builds the site at `.cache/reccy-docs/site/index.html` and pushes it to the repository's
`gh-pages` branch. GitHub Pages then deploys that branch. The command requires
`uv`, `git`, and an authenticated `gh`, with permission to push to `origin`.
Builds fail on warnings, broken internal page links, or pages without article
content or links to child documentation. Failed builds are not pushed. Successful completion
confirms the push was accepted; GitHub's deployment happens afterward.

When the working tree is clean and the current commit has already been published,
the command skips generation and publication. The source commit is recorded in
the `gh-pages` commit message. Publications with uncommitted changes do not record
a source commit, so they cannot cause a later clean checkout to be skipped.

To rebuild regardless, including after documentation-tool updates, run:

```sh
uv run reccy docs --force
```

`-f` is the short form of `--force`.

Setup is automatic. A missing `doc/index.md` is created from the project metadata,
and `/.cache/reccy-docs/` is added to `.gitignore` if needed. Existing
landing pages are preserved. If GitHub Pages is missing, publication configures it
to serve the root of `gh-pages` after the first successful documentation push.
Existing Pages settings that use a different branch, directory, or workflow cause
an error and are left untouched. Commit new landing page or ignore-file changes
before releasing. Pages uses the push URL of `origin` even if gh has a
different default repository. Only one build or publication can run per
checkout. If a clean source tree changes during generation, rerun the build.

Generated HTML is committed only on `gh-pages`, keeping it out of source commits.
Publishing never switches the current branch and does not force-push.
No documentation builds are added to routine CI. `reccy release` publishes docs
before continuing with a release and stops if documentation publication fails.

To build and check locally without publishing, run:

```sh
uv run reccy docs --build-only
```

This always rebuilds and prints the generated index path. In a checkout it
uses local `git check-ignore` to respect existing ignore rules. It never calls
`gh`. It creates missing local documentation files without requiring a remote or
a configured GitHub Pages site. `--force` has no effect with `--build-only`.

Zensical renders the Markdown guides in `doc/`. mkdocstrings generates an API
reference and navigation from the package's Python source files. Public classes,
functions and fields appear with their signatures and type hints, even when they
have no docstrings. Private names are excluded. Source analysis does not import
application modules, so it does not require their runtime or hardware setup.
Docstrings supply the explanations; generation does not infer behavior.

## Shared project layout

The shared API is `reccy.documentation.Documentation`. Projects use this layout:

```text
pyproject.toml
README.md
package_name/
doc/
    index.md
    other-guides.md
```

The package directory is the `[project].name` from `pyproject.toml`, with hyphens
replaced by underscores. `doc/index.md` is the site's Markdown landing page.
`README.md` remains the repository introduction.

Installing reccy, directly or as another project's dependency, installs the
`reccy` executable in that Python environment. Existing consumers must update
their reccy installation to receive the entry point. For a project already
tracking reccy's Git `main` branch, refresh its locked revision with:

```sh
uv sync --upgrade-package reccy
```

`uv add --dev reccy` can reuse an older revision already in `uv.lock`, including
one installed transitively. A `main` source declaration does not automatically
advance that locked revision. If `uv run reccy` reports that the executable does
not exist, refresh the dependency before retrying.

The same commands then work
from each project's root using `uv run reccy`, or just `reccy` with its environment
activated. No documentation extra is needed: `uv` fetches and caches the tools in
isolated environments only when documentation is built or published.

Project-specific guides stay in `doc/`; the shared API supplies the theme, search,
API navigation and rendering settings. No per-project Zensical configuration is
required. Builds supply the landing page when starting from scratch.

Python callers can build locally without publishing:

```python
from pathlib import Path

from reccy.documentation import Documentation

index = Documentation(root=Path('/path/to/project')).build()
```

Every build checks the generated HTML before returning, including builds made
through `publish()`. Links are resolved as hosted URLs using the site's URL prefix;
directory links are accepted only with `use_directory_urls = true`. With that
setting off, root-relative page links are also rejected because they resolve from
the filesystem root under `file://`; use relative links to explicit HTML files.
Heading-only indexes can link to child pages without needing an artificial description.
Script and style text do not count as article content. The checker follows pages
reachable from the landing page, without fetching external URLs or checking assets,
fragment targets, or CSS/JavaScript visibility. It does not replace browser review.

`configuration()` returns the Zensical configuration as a dictionary.
`publish(force=False)` publishes documentation as needed, returning
the Pages URL. Documentation tools are not installed into normal consumer environments.

## Language scope

This API generates Python references. Markdown guides can describe Rust or C++,
but this setup does not extract their APIs. Rust API references still need
rustdoc; C++ API references need a suitable extractor such as Doxygen.

## Project-specific API extensions

Projects can enable Griffe extensions in `pyproject.toml`:

```toml
[tool.reccy.documentation]
extensions = ["scripts/griffe_example.py"]
```

Paths are relative to the project root during a build. The extension runs inside
uv's isolated documentation environment, where Griffe is already available.
Keep project-specific extension code in version control. It can describe generated
APIs without importing application modules or adding documentation dependencies
to the runtime package.

For a site that can be opened directly from disk, add
`use_directory_urls = false` to that same table. Generated navigation then links
to explicit HTML files. The default remains directory-style URLs for web hosting.
