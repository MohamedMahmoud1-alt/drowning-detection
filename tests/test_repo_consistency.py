"""Tests that the repository stays internally consistent.

None of these touch the pipeline: they check the things a reader would notice but a
unit test never would. Every one of them has already been wrong once in this
repository's history (an orphan figure, a figure copied by hand into the deployed
site, a README tree that described a repository that no longer existed, environment
variables that were read but documented nowhere), which is why they are tests and
not a checklist.
"""

from __future__ import annotations

import importlib.util
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCS = REPO_ROOT / "docs"
INTERNAL = DOCS / "internal"
SITE = REPO_ROOT / "site"

_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_ENV_RE = re.compile(r'(?:os\.environ(?:\.get)?\(\s*|_env_(?:str|float|int)\(\s*env,\s*)"([A-Z][A-Z0-9_]+)"')


def _load_sync_script():
    path = REPO_ROOT / "scripts" / "sync_site_assets.py"
    spec = importlib.util.spec_from_file_location("sync_site_assets", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _markdown_files():
    return (
        [REPO_ROOT / "README.md", REPO_ROOT / "CONTRIBUTING.md"]
        + sorted(DOCS.glob("*.md"))
        + sorted(INTERNAL.glob("*.md"))
    )


def _documented_env_vars():
    documented = set()
    for name in (".env.example", "integrations/n8n/env.example"):
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        documented.update(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, flags=re.MULTILINE))
        documented.update(re.findall(r"\b([A-Z][A-Z0-9_]{3,})\b", text))
    return documented


class TestFigures(unittest.TestCase):
    def test_the_deployed_site_shows_the_same_figures_as_results(self):
        """site/assets is a copy of results/figures; a hand-copied figure goes stale."""
        sync = _load_sync_script()
        problems = sync.out_of_date()
        self.assertEqual(
            [],
            [(str(t.relative_to(REPO_ROOT)), reason) for _s, t, reason in problems],
            "site/assets is out of date; run python scripts/sync_site_assets.py --write",
        )

    def test_every_figure_is_referenced_somewhere(self):
        """An unreferenced PNG is an artifact nobody can find; each one is linked or removed."""
        text = "\n".join(p.read_text(encoding="utf-8") for p in _markdown_files())
        text += (SITE / "index.html").read_text(encoding="utf-8")
        orphans = [
            figure.name
            for figure in sorted((REPO_ROOT / "results" / "figures").iterdir())
            if figure.suffix.lower() in {".png", ".jpg", ".jpeg"} and figure.name not in text
        ]
        self.assertEqual([], orphans, "these figures are referenced by no document or page")


class TestDocuments(unittest.TestCase):
    def test_every_document_is_linked_from_the_readme(self):
        """The README is the front door: a document it does not mention is a document nobody reads.

        Project documentation in ``docs/`` is linked from the README itself. The working
        notes in ``docs/internal/`` are linked from the README as a directory and indexed
        by their own README, because they are the record of the work rather than an
        introduction to it.
        """
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        unlinked = [doc.name for doc in sorted(DOCS.glob("*.md")) if doc.name not in readme]
        self.assertEqual([], unlinked, "these documents are not listed in README.md")

        self.assertIn("docs/internal/", readme, "the working notes are not reachable from README.md")
        index = (INTERNAL / "README.md").read_text(encoding="utf-8")
        unindexed = [
            doc.name
            for doc in sorted(INTERNAL.glob("*.md"))
            if doc.name != "README.md" and doc.name not in index
        ]
        self.assertEqual([], unindexed, "these working notes are not indexed by docs/internal/README.md")

    def test_relative_links_point_at_real_files(self):
        """A link to a file that was moved or removed is the commonest documentation rot."""
        broken = []
        for doc in _markdown_files():
            if not doc.exists():
                continue
            for target in _LINK_RE.findall(doc.read_text(encoding="utf-8")):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                path = target.split("#", 1)[0]
                if not path:
                    continue
                resolved = (doc.parent / path).resolve()
                if not resolved.exists():
                    broken.append(f"{doc.relative_to(REPO_ROOT)} -> {target}")
        self.assertEqual([], broken, "these relative links do not resolve")

    def test_every_environment_variable_read_by_the_code_is_documented(self):
        """A variable the code reads but no example file lists is a setting nobody can find."""
        documented = _documented_env_vars()
        used = set()
        for source in sorted((REPO_ROOT / "src").glob("*.py")):
            used.update(_ENV_RE.findall(source.read_text(encoding="utf-8")))
        # PATH and friends are the process environment, not this project's settings.
        used -= {"PATH", "HOME", "PYTHONPATH"}
        self.assertEqual(sorted(used - documented), [], "these variables are undocumented")


if __name__ == "__main__":
    unittest.main()
