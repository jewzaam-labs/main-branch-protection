import shutil
import subprocess
from unittest.mock import patch

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "real_tool: runs a real, read-only tool")


@pytest.fixture(autouse=True)
def _block_subprocess(request):
    """No real commands in tests: an unpatched `gh` call has admin rights."""
    if request.node.get_closest_marker("real_tool"):
        yield
        return

    def _blocked(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args", "?")
        raise RuntimeError(f"subprocess blocked by conftest: {cmd!r}. Mock it.")

    with (
        patch.object(subprocess, "run", side_effect=_blocked),
        patch.object(subprocess, "Popen", side_effect=_blocked),
        patch.object(subprocess, "call", side_effect=_blocked),
        patch.object(subprocess, "check_call", side_effect=_blocked),
        patch.object(subprocess, "check_output", side_effect=_blocked),
    ):
        yield


@pytest.fixture
def require_gh():
    """Skip locally without gh; fail in CI (MAIN_BRANCH_PROTECTION_REQUIRE_TOOLS=1)."""
    import os

    if shutil.which("gh") is None:
        msg = "gh CLI not installed"
        if os.environ.get("MAIN_BRANCH_PROTECTION_REQUIRE_TOOLS") == "1":
            pytest.fail(msg)
        pytest.skip(msg)
