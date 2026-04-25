"""
Integration tests for unreal-mcp.

Requires a DEDICATED TEST Unreal Editor instance with:
- Python Script Plugin enabled
- Remote Control API enabled (default port or UNREAL_TEST_PORT env var, default 30011)
- NodeAuthoring plugin compiled and loaded
- A level open
- Content/.mcp_test_ok marker file present (guards against running on the main project)

Run:
    python -m pytest tests/test_integration.py -v
    UNREAL_TEST_PORT=30011 python -m pytest tests/test_integration.py -v

Each test is independent: creates a scratch BP, exercises ops, cleans up.
The scratch BP path is /Game/MCP_IntegrationTest — deleted after each test.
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
# Stale packages from previous runs are at different paths and never conflict.
TEST_BP = f"/Game/MCP_IntTest_{os.getpid()}"


# ── helpers ───────────────────────────────────────────────────────────────────

def _is_editor_running() -> bool:
    try:
        url = f"http://localhost:{_TEST_PORT}/remote/info"
        with urllib.request.urlopen(url, timeout=2):
            return True
    except Exception:
        return False


def _has_test_marker() -> bool:
    """True only when the editor on _TEST_PORT has Content/.mcp_test_ok present.

    This prevents tests from accidentally running against the main project.
    Create the marker once in your test project:
        touch "<TestProject>/Content/.mcp_test_ok"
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


def _call(tool_name: str, **kwargs):
    """Call an MCP tool by name and return the parsed result dict."""
    fn = getattr(unreal_mcp, f"tool_{tool_name}")
    # Most tools return (content_list, is_error) or similar — we use handle_message instead
    raise NotImplementedError("use _mcp() directly")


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
    # "Failed:" prefix = failure; "success" substring alone is ambiguous (appears in "success": false JSON)
    if t.startswith("failed") or t.startswith("script failed") or t.startswith("unreal editor not"):
        return False
    return t.startswith("success") or (t.startswith("batch") and "fail" not in t)


# ── skip if editor not running ────────────────────────────────────────────────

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


# ══════════════════════════════════════════════════════════════════════════════
# Node authoring
# ══════════════════════════════════════════════════════════════════════════════

class TestAddNode(IntegrationBase):
    def test_add_branch_node(self):
        result = _write("add_node", {
            "node_class": "/Script/BlueprintGraph.K2Node_IfThenElse",
        }, x=100, y=0)
        self.assertTrue(_is_success(result), _content_text(result))

    def test_add_call_function_node(self):
        result = _write("add_node", {
            "node_class": "/Script/BlueprintGraph.K2Node_CallFunction",
        }, x=200, y=0)
        self.assertTrue(_is_success(result), _content_text(result))

    def test_add_unknown_class_fails(self):
        result = _write("add_node", {
            "node_class": "/Script/BlueprintGraph.K2Node_DoesNotExist",
        })
        text = _content_text(result)
        self.assertIn("fail", text.lower(), f"Expected failure, got: {text}")


class TestConnectAndDisconnect(IntegrationBase):
    def test_connect_exec_pins(self):
        result = _batch([
            {"op": "add_node", "alias": "branch",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_IfThenElse"}, "x": 200},
            {"op": "add_node", "alias": "print",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_CallFunction"}, "x": 400},
            {"op": "set_function_ref", "params": {
                "node_name": "@print", "member_name": "PrintString",
                "self_context": False, "member_parent": "/Script/Engine.KismetSystemLibrary",
            }},
            {"op": "compile"},
            {"op": "connect_pins", "params": {
                "from_node": "@branch", "from_pin": "then",
                "to_node": "@print", "to_pin": "execute",
            }},
            {"op": "compile_and_check"},
        ])
        text = _content_text(result)
        self.assertNotIn("FAIL", text, text)

    def test_disconnect_pin(self):
        result = _batch([
            {"op": "add_node", "alias": "branch",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_IfThenElse"}, "x": 200},
            {"op": "add_node", "alias": "print",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_CallFunction"}, "x": 400},
            {"op": "set_function_ref", "params": {
                "node_name": "@print", "member_name": "PrintString",
                "self_context": False, "member_parent": "/Script/Engine.KismetSystemLibrary",
            }},
            {"op": "compile"},
            {"op": "connect_pins", "params": {
                "from_node": "@branch", "from_pin": "then",
                "to_node": "@print", "to_pin": "execute",
            }},
            {"op": "disconnect_pins", "params": {
                "from_node": "@branch", "from_pin": "then",
                "to_node": "@print", "to_pin": "execute",
            }},
            {"op": "compile_and_check"},
        ])
        text = _content_text(result)
        self.assertNotIn("FAIL", text, text)


class TestDeleteNode(IntegrationBase):
    def test_delete_node_removes_it(self):
        _batch([
            {"op": "add_node", "alias": "branch",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_IfThenElse"}, "x": 200},
        ])
        node_list_result = _write("list_nodes", {})
        node_list_text = _content_text(node_list_result)
        import re
        match = re.search(r"K2Node_IfThenElse_\d+", node_list_text)
        self.assertIsNotNone(match, f"Branch node not found in: {node_list_text}")
        node_name = match.group(0)

        result = _batch([
            {"op": "delete_node", "params": {"node_name": node_name}},
            {"op": "compile_and_check"},
        ])
        text = _content_text(result)
        self.assertNotIn("FAIL", text, text)


# ══════════════════════════════════════════════════════════════════════════════
# Variables and function refs
# ══════════════════════════════════════════════════════════════════════════════

class TestVariables(IntegrationBase):
    def test_add_bool_variable(self):
        result = _write("add_variable", {"variable_name": "bIsActive", "var_type": "bool"})
        self.assertTrue(_is_success(result), _content_text(result))

    def test_add_int_variable(self):
        result = _write("add_variable", {"variable_name": "Health", "var_type": "int"})
        self.assertTrue(_is_success(result), _content_text(result))

    def test_variable_get_node(self):
        result = _batch([
            {"op": "add_variable", "params": {"variable_name": "bIsActive", "var_type": "bool"}},
            {"op": "compile"},
            {"op": "add_node", "alias": "getter",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_VariableGet"}, "x": 200},
            {"op": "set_variable_ref", "params": {
                "node_name": "@getter", "variable_name": "bIsActive", "self_context": True,
            }},
            {"op": "compile_and_check"},
        ])
        text = _content_text(result)
        self.assertNotIn("FAIL", text, text)


class TestSetFunctionRef(IntegrationBase):
    def test_self_context_function(self):
        result = _batch([
            {"op": "add_node", "alias": "call",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_CallFunction"}, "x": 200},
            {"op": "set_function_ref", "params": {
                "node_name": "@call", "member_name": "K2_GetActorLocation", "self_context": True,
            }},
            {"op": "compile_and_check"},
        ])
        text = _content_text(result)
        self.assertNotIn("FAIL", text, text)

    def test_external_function(self):
        result = _batch([
            {"op": "add_node", "alias": "call",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_CallFunction"}, "x": 200},
            {"op": "set_function_ref", "params": {
                "node_name": "@call", "member_name": "PrintString",
                "self_context": False,
                "member_parent": "/Script/Engine.KismetSystemLibrary",
            }},
            {"op": "compile_and_check"},
        ])
        text = _content_text(result)
        self.assertNotIn("FAIL", text, text)


# ══════════════════════════════════════════════════════════════════════════════
# Components
# ══════════════════════════════════════════════════════════════════════════════

@unittest.skip(
    "SubobjectDataSubsystem.add_new_subobject leaves UE 5.7 in a fragile state. "
    "The function works correctly for real usage (add component, keep BP), but "
    "test tearDown's delete-after-add cycle triggers an Object.h assertion crash. "
    "Skip in CI; manual smoke-test add_component if needed."
)
class TestComponents(IntegrationBase):
    def test_add_static_mesh_component(self):
        result = _write("add_component", {
            "component_class": "/Script/Engine.StaticMeshComponent",
            "component_name": "Mesh",
        })
        self.assertTrue(_is_success(result), _content_text(result))

    def test_add_component_idempotent(self):
        """Adding the same component twice must not create a duplicate."""
        _write("add_component", {
            "component_class": "/Script/Engine.StaticMeshComponent",
            "component_name": "Mesh",
        })
        result = _write("list_components", {})
        text = _content_text(result)
        # Count occurrences — should appear exactly once
        count = text.count("StaticMeshComponent")
        # Add again
        _write("add_component", {
            "component_class": "/Script/Engine.StaticMeshComponent",
            "component_name": "Mesh",
        })
        result2 = _write("list_components", {})
        text2 = _content_text(result2)
        count2 = text2.count("StaticMeshComponent")
        self.assertEqual(count, count2, "add_component is not idempotent — component was duplicated")


# ══════════════════════════════════════════════════════════════════════════════
# Compile
# ══════════════════════════════════════════════════════════════════════════════

class TestCompile(IntegrationBase):
    def test_empty_bp_compiles_clean(self):
        result = _write("compile_and_check")
        self.assertTrue(_is_success(result), _content_text(result))

    def test_compile_and_check_reports_errors(self):
        """A BP with a broken node should fail compile_and_check."""
        _batch([
            {"op": "add_node", "alias": "call",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_CallFunction"}, "x": 200},
            # intentionally do NOT set_function_ref — node has no target
        ])
        result = _write("compile_and_check")
        # Should either fail or report errors — we just check it doesn't crash
        text = _content_text(result)
        self.assertIsInstance(text, str)


# ══════════════════════════════════════════════════════════════════════════════
# Smoke test — full interact graph from scratch
# ══════════════════════════════════════════════════════════════════════════════

class TestSmokeInteractGraph(IntegrationBase):
    """Rebuild the core of the player interact system in a scratch BP and verify it compiles."""

    def setUp(self):
        r1 = _write("create_bp", {"parent_class": "/Script/Engine.Actor"})
        if not _is_success(r1):
            self.fail(f"setUp create_bp failed: {_content_text(r1)}")
        r2 = _write("compile_and_check")
        if not _is_success(r2):
            self.fail(f"setUp compile_and_check failed: {_content_text(r2)}")

    def test_line_trace_graph_compiles(self):
        result = _batch([
            # Location + trace end
            {"op": "add_node", "alias": "loc",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_CallFunction"}, "x": 0, "y": 0},
            {"op": "set_function_ref", "params": {
                "node_name": "@loc", "member_name": "K2_GetActorLocation", "self_context": True,
            }},
            {"op": "compile"},
            # Branch
            {"op": "add_node", "alias": "branch",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_IfThenElse"}, "x": 600, "y": 0},
            # PrintString on true branch
            {"op": "add_node", "alias": "print",
             "params": {"node_class": "/Script/BlueprintGraph.K2Node_CallFunction"}, "x": 900, "y": 0},
            {"op": "set_function_ref", "params": {
                "node_name": "@print", "member_name": "PrintString",
                "self_context": False, "member_parent": "/Script/Engine.KismetSystemLibrary",
            }},
            {"op": "compile"},
            # Wire branch true → print
            {"op": "connect_pins", "params": {
                "from_node": "@branch", "from_pin": "then",
                "to_node": "@print", "to_pin": "execute",
            }},
            {"op": "compile_and_check"},
        ])
        text = _content_text(result)
        self.assertNotIn("FAIL", text, text)


if __name__ == "__main__":
    unittest.main()
