"""Shared infrastructure for integration test files.

Both `test_integration.py` and `test_components.py` import from here:
- the editor connection / marker guard
- TEST_BP path
- _mcp / _write / _batch / _delete_test_bp helpers
- IntegrationBase setUp/tearDown

These tests must run in a DEDICATED test Unreal Editor (port 30011 by default,
override with UNREAL_TEST_PORT) with Content/.mcp_test_ok present and the
NodeAuthoring plugin compiled.

Tests are split across two files because the full combined run pushes UE 5.7
over an internal accumulation threshold and crashes after ~12 BP cycles. Run
each file as a separate pytest invocation so each starts against a fresh-ish
editor session:

    pytest tests/test_integration.py -v       # 14 graph/var/function tests
    pytest tests/test_components.py -v        # 5 SCS-component tests
"""

import json
import os
import sys
import time
import unittest
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import unreal_mcp

# ── port: default 30011 so tests never accidentally hit the main project on 30010
_TEST_PORT = int(os.environ.get("UNREAL_TEST_PORT", "30011"))
unreal_mcp.UNREAL_PORT = _TEST_PORT
unreal_mcp.BASE_URL = f"http://localhost:{_TEST_PORT}/remote"

# Use a PID-based asset name so each pytest run gets a fresh path.
TEST_BP = f"/Game/MCP_IntTest_{os.getpid()}"


def _is_editor_running() -> bool:
    try:
        url = f"http://localhost:{_TEST_PORT}/remote/info"
        with urllib.request.urlopen(url, timeout=2):
            return True
    except Exception:
        return False


def _has_test_marker() -> bool:
    """True only when the editor on _TEST_PORT has Content/.mcp_test_ok present.

    Prevents tests from accidentally running against the main project.
    """
    try:
        script = (
            "import unreal, json, os\n"
            "_out = r'" + unreal_mcp.BP_TEMP_OUTPUT_FWD + "'\n"
            "_cd = unreal.SystemLibrary.get_project_content_directory()\n"
            "_ok = os.path.isfile(os.path.join(_cd, '.mcp_test_ok'))\n"
            "open(_out, 'w').write(json.dumps({'content_dir': _cd, 'marker_ok': _ok}))\n"
        )
        unreal_mcp.execute_unreal_python(script)
        data = unreal_mcp.read_bp_output()
        if data and data.get("marker_ok"):
            return True
        if data:
            print(
                f"\n[test guard] .mcp_test_ok not found in: {data.get('content_dir', '?')}\n"
                "  Create it to allow tests on this project:\n"
                f"    touch \"{data.get('content_dir', '<ContentDir>')}/.mcp_test_ok\""
            )
    except Exception as e:
        print(f"\n[test guard] marker check failed: {e}")
    return False


_EDITOR_OK = _is_editor_running()
_MARKER_OK = _EDITOR_OK and _has_test_marker()


def _cleanup_old_test_bps():
    """Delete any MCP_IntTest_* assets left over from previous runs."""
    if not _MARKER_OK:
        return
    try:
        script = (
            "import unreal, json, re\n"
            "_out = r'" + unreal_mcp.BP_TEMP_OUTPUT_FWD + "'\n"
            "_ar = unreal.AssetRegistryHelpers.get_asset_registry()\n"
            "_all = _ar.get_assets(unreal.ARFilter()) or []\n"
            "_deleted = []\n"
            "for _a in _all:\n"
            "    _n = str(_a.asset_name)\n"
            "    if re.match(r'MCP_IntTest_', _n):\n"
            "        unreal.EditorAssetLibrary.delete_asset(str(_a.object_path).split('.')[0])\n"
            "        _deleted.append(_n)\n"
            "open(_out, 'w').write(json.dumps({'deleted': _deleted}))\n"
        )
        unreal_mcp.execute_unreal_python(script)
    except Exception:
        pass


if _MARKER_OK:
    _cleanup_old_test_bps()
_SKIP_REASON = (
    f"Unreal test project not reachable on port {_TEST_PORT}"
    if not _EDITOR_OK
    else f"Content/.mcp_test_ok missing — open a test project on port {_TEST_PORT}"
)


def _mcp(method: str, params: dict) -> dict:
    """Send a JSON-RPC message to the MCP server and return the result."""
    resp = unreal_mcp.handle_message({
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": params,
    })
    return resp.get("result", resp)


def _write(op: str, params: dict = None, graph: str = "EventGraph", x: int = 0, y: int = 0) -> dict:
    return _mcp("tools/call", {
        "name": "bp_write_node",
        "arguments": {
            "asset_path": TEST_BP,
            "operation_type": op,
            "graph_name": graph,
            "node_x": x,
            "node_y": y,
            "params": params or {},
        },
    })


def _batch(ops: list) -> dict:
    return _mcp("tools/call", {
        "name": "bp_write_batch",
        "arguments": {
            "asset_path": TEST_BP,
            "ops": ops,
        },
    })


def _inspect() -> dict:
    return _mcp("tools/call", {
        "name": "bp_inspect",
        "arguments": {"asset_path": TEST_BP},
    })


def _delete_test_bp():
    """Delete the test BP without requiring it to be loadable first."""
    unreal_mcp.handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "bp_write_node", "arguments": {
            "asset_path": TEST_BP,
            "operation_type": "delete_asset",
            "params": {},
        }},
    })


def _content_text(result: dict) -> str:
    """Extract text from a tools/call result."""
    content = result.get("content", [])
    return " ".join(c.get("text", "") for c in content if isinstance(c, dict))


def _is_success(result: dict) -> bool:
    text = _content_text(result)
    t = text.lower()
    if t.startswith("failed") or t.startswith("script failed") or t.startswith("unreal editor not"):
        return False
    return t.startswith("success") or (t.startswith("batch") and "fail" not in t)


def _wait_for_editor(timeout_s: int = 15) -> bool:
    """Poll until the editor is responsive or timeout expires."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if _is_editor_running():
            return True
        time.sleep(2)
    return False


@unittest.skipUnless(_MARKER_OK, _SKIP_REASON)
class IntegrationBase(unittest.TestCase):
    def setUp(self):
        if not _wait_for_editor():
            self.skipTest(f"Unreal Editor not reachable on port {_TEST_PORT}")
        r1 = _write("create_bp", {"parent_class": "/Script/Engine.Actor"})
        if not _is_success(r1):
            self.fail(f"setUp create_bp failed: {_content_text(r1)}")
        r2 = _write("compile_and_check")
        if not _is_success(r2):
            self.fail(f"setUp compile_and_check failed: {_content_text(r2)}")

    def tearDown(self):
        _delete_test_bp()
        time.sleep(3)
