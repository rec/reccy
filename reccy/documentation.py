"""Consistent Markdown guides and Python API references for sibling projects."""

import json
import re
import subprocess
import tomllib
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel

from .documentation_pages import check_pages
from .errors import ReccyError
from .runtime.claims import ResourceClaim

SITE_DIRECTORY = '.cache/reccy-docs/site'


class Documentation(BaseModel, frozen=True):
    """Build documentation for a project with a same-named package and doc/."""

    root: Path = Path('.')
    """Project directory containing pyproject.toml and doc/index.md."""

    def configuration(self) -> dict[str, object]:
        """Return shared Zensical settings derived from project metadata.

        Python modules are parsed without importing them. Public members without
        docstrings are included so the reference also exposes undocumented APIs.
        """
        root = self.root.resolve()
        with (root / 'pyproject.toml').open('rb') as file:
            metadata = tomllib.load(file)
        project = metadata['project']
        documentation = (
            metadata.get('tool', {}).get('reccy', {}).get('documentation', {})
        )
        package = project['name'].replace('-', '_')
        return {
            'site_name': project['name'],
            'site_description': project.get('description', ''),
            'docs_dir': 'doc',
            'site_dir': SITE_DIRECTORY,
            'use_directory_urls': documentation.get('use_directory_urls', True),
            'theme': {
                'name': 'material',
                'features': ['navigation.indexes', 'content.code.copy'],
            },
            'plugins': {
                'search': {},
                'mkdocs-autoapi': {
                    'autoapi_dir': package,
                    'autoapi_root': 'reference',
                    'autoapi_ignore': [
                        '**/.*',
                        '**/.*/**',
                        '**/build/**',
                        '**/test/**',
                        '**/tests/**',
                    ],
                },
                'mkdocstrings': {
                    'handlers': {
                        'python': {
                            'paths': [str(root)],
                            'options': {
                                'extensions': documentation.get('extensions', []),
                                'allow_inspection': False,
                                'show_if_no_docstring': True,
                                'show_signature_annotations': True,
                                'members_order': 'source',
                                'filters': ['!^_'],
                            },
                        },
                    },
                },
            },
        }

    def build(self, site_url: str = '') -> Path:
        """Build and check a static site, returning its index path.

        uv installs and caches the documentation tools in an isolated environment.
        The generated site is written to .cache/reccy-docs/site/.
        Warnings, broken page links, and empty pages fail the build.
        Missing landing pages and the generated-site ignore rule are initialized.
        """
        with ResourceClaim((self.root / SITE_DIRECTORY).parent / 'build.lock'):
            self._initialize()
            return self._build(site_url)

    def _build(self, site_url: str) -> Path:
        root = self.root.resolve()
        with NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            prefix='reccy-docs-',
            suffix='.yml',
            dir=root,
            delete_on_close=False,
        ) as config:
            settings = self.configuration()
            settings['site_url'] = site_url
            json.dump(settings, config, ensure_ascii=False)
            config.close()
            subprocess.run(
                [
                    'uv',
                    'tool',
                    'run',
                    '--with',
                    'mkdocstrings-python>=2.0.9',
                    'zensical>=0.0.70,<0.1',
                    'build',
                    '--strict',
                    '--config-file',
                    config.name,
                ],
                cwd=root,
                check=True,
            )
        index = root / SITE_DIRECTORY / 'index.html'
        try:
            check_pages(
                index, site_url, use_directory_urls=bool(settings['use_directory_urls'])
            )
        except ValueError as error:
            raise ReccyError(str(error)) from error
        return index

    def publish(self, force: bool = False, *, require_clean: bool = False) -> str:
        """Build and push to origin's gh-pages branch, then return the site URL.

        A missing Pages site is configured after the first successful push.
        Other publishing configurations are left untouched and cause an error.
        A clean source commit already published is skipped unless force=True.
        """
        root = self.root.resolve()
        with ResourceClaim((root / SITE_DIRECTORY).parent / 'build.lock'):
            return self._publish(root, force, require_clean)

    def _publish(self, root: Path, force: bool, require_clean: bool) -> str:
        origin = subprocess.check_output(
            ['git', 'remote', 'get-url', '--push', 'origin'],
            cwd=root,
            text=True,
        ).strip()
        match = re.fullmatch(
            r'(?:git@github\.com:|(?:ssh://git@|https://)github\.com/)'
            r'([\w.-]+/[\w.-]+?)(?:\.git)?/?',
            origin,
        )
        if not match:
            raise ReccyError('Documentation requires a GitHub origin')
        repository = match[1]
        endpoint = f'repos/{repository}/pages'
        result = subprocess.run(
            ['gh', 'api', endpoint], cwd=root, capture_output=True, text=True
        )
        missing = result.returncode != 0 and '(HTTP 404)' in result.stderr
        if missing:
            owner, name = repository.split('/')
            path = '' if name.lower() == f'{owner.lower()}.github.io' else f'{name}/'
            url = f'https://{owner}.github.io/{path}'
        else:
            url = _pages_url(result)

        self._initialize()

        branch = subprocess.check_output(
            ['git', 'ls-remote', '--heads', origin, 'refs/heads/gh-pages'],
            cwd=root,
            text=True,
        )
        if branch:
            subprocess.run(
                [
                    'git',
                    'fetch',
                    origin,
                    'refs/heads/gh-pages:refs/remotes/origin/gh-pages',
                ],
                cwd=root,
                check=True,
            )
        source = self._clean_source()
        if require_clean and not source:
            raise ReccyError('Commit documentation setup changes before releasing')
        if branch and source and not missing and not force:
            published = subprocess.check_output(
                [
                    'git',
                    'log',
                    '-1',
                    '--format=%(trailers:key=Source-Commit,valueonly)',
                    'refs/remotes/origin/gh-pages',
                ],
                cwd=root,
                text=True,
            ).strip()
            if published == source:
                print(f'Documentation already published: {url}')
                return url

        index = self._build(site_url=url)
        if source and source != self._clean_source():
            raise ReccyError('Source changed during documentation build')
        message = 'Publish documentation'
        if source:
            message += f'\n\nSource-Commit: {source}'
        else:
            message += ' (uncommitted changes)'
        subprocess.run(
            [
                'uv',
                'tool',
                'run',
                'ghp-import',
                '--no-jekyll',
                '--push',
                '--message',
                message,
                str(index.parent),
            ],
            cwd=root,
            check=True,
        )
        if missing:
            result = subprocess.run(
                [
                    'gh',
                    'api',
                    '--method',
                    'POST',
                    endpoint,
                    '-f',
                    'build_type=legacy',
                    '-f',
                    'source[branch]=gh-pages',
                    '-f',
                    'source[path]=/',
                ],
                cwd=root,
                text=True,
                capture_output=True,
            )
            if result.returncode and not any(
                e in result.stderr
                for e in ('(HTTP 409)', 'unexpected end of JSON input')
            ):
                raise ReccyError(result.stderr.strip())
            result = subprocess.run(
                ['gh', 'api', endpoint], cwd=root, text=True, capture_output=True
            )
            url = _pages_url(result)
        print(f'Documentation pushed: {url}')
        return url

    def _clean_source(self) -> str | None:
        if subprocess.check_output(
            ['git', 'status', '--porcelain'], cwd=self.root, text=True
        ).strip():
            return None
        return subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], cwd=self.root, text=True
        ).strip()

    def _initialize(self) -> None:
        root = self.root.resolve()
        landing = root / 'doc' / 'index.md'
        if not landing.exists():
            settings = self.configuration()
            landing.parent.mkdir(parents=True, exist_ok=True)
            landing.write_text(
                f'# {settings["site_name"]}\n\n'
                f'{settings["site_description"]}\n\n'
                'The API Reference is generated from the Python source code.\n',
                encoding='utf-8',
            )
        ignore = root / '.gitignore'
        if (root / '.git').exists():
            check = subprocess.run(
                [
                    'git',
                    'check-ignore',
                    '--quiet',
                    '--no-index',
                    SITE_DIRECTORY + '/index.html',
                ],
                cwd=root,
            )
            if check.returncode == 0:
                return
            if check.returncode != 1:
                check.check_returncode()
        text = ignore.read_text(encoding='utf-8') if ignore.exists() else ''
        if '/.cache/reccy-docs/' not in text.splitlines():
            separator = '\n' if text and not text.endswith('\n') else ''
            ignore.write_text(
                f'{text}{separator}/.cache/reccy-docs/\n', encoding='utf-8'
            )


def _pages_url(result: subprocess.CompletedProcess[str]) -> str:
    if result.returncode:
        raise ReccyError(result.stderr.strip())
    site = json.loads(result.stdout)
    if site.get('build_type') != 'legacy' or site.get('source') != {
        'branch': 'gh-pages',
        'path': '/',
    }:
        raise ReccyError('GitHub Pages must publish from gh-pages at /')
    return site['html_url']
