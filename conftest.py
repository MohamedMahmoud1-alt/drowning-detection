"""Make both test suites collectable without PYTHONPATH.

``integrations/n8n/tests`` is a package whose modules import their shared
helper as a top-level module: ``from support import SECRET``. That works under
``python -m unittest discover -s integrations/n8n/tests``, because discovery
puts the start directory on ``sys.path``. It does not work under pytest, which
derives the import base from the nearest directory without an ``__init__.py``
-- that is ``integrations/n8n`` -- so ``support`` is never on the path and
collection stops with ``ModuleNotFoundError: No module named 'support'``.

Putting the directory on the path here is enough for both runners, and lets
the test modules keep importing ``support`` the way they already do. The
``tests/`` suite needs nothing from this file; each of its modules puts
``src/`` on the path itself.
"""
import sys
from pathlib import Path

_N8N_TESTS = Path(__file__).resolve().parent / "integrations" / "n8n" / "tests"

if str(_N8N_TESTS) not in sys.path:
    sys.path.insert(0, str(_N8N_TESTS))
