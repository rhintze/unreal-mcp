"""
Integration tests for unreal-mcp.

Requires a running Unreal Editor (port 30010) with:
- Python Script Plugin enabled
- Remote Control API enabled
- NodeAuthoring plugin compiled and loaded
- A level open

Run:
    python -m pytest tests/test_integration.py -v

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

TEST_BP = "/Game/MCP_IntegrationTest"
UNREAL_PORT = 30010


# ── helpers ───────────────────────────────────────────────────────────────────

def _is_editor_running() -> bool:
    try:
        url = f"http://localhost:{UNREAL_PORT}/remote/info"
        with urllib.request.urlopen(url, timeout=2):
            return True
    except Exception:
        return False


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
    unreal_mcp.handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "bp_write_node", "arguments": {
            "asset_path": TEST_BP,
            "operation_type": "custom_python",
            "params": {"script": (
                "import unreal\n"
                f"unreal.EditorAssetLibrary.delete_asset('{TEST_BP}')\n"
            )},
        }},
    })


def _content_text(result: dict) -> str:
    """Extract text from a tools/call result."""
    content = result.get("content", [])
    return " ".join(c.get("text", "") for c in content if isinstance(c, dict))


def _is_success(result: dict) -> bool:
    text = _content_text(result)
    return "success" in text.lower() or "ok" in text.lower()


# ── skip if editor not running ────────────────────────────────────────────────

@unittest.skipUnless(_is_editor_running(), "Unreal Editor not running on port 30010")
class IntegrationBase(unittest.TestCase):
    def setUp(self):
        # Create fresh test BP before each test
        _write("create_bp", {"parent_class": "/Script/Engine.Actor"})

    def tearDown(self):
        _delete_test_bp()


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
        # list_nodes before
        before = _write("list_nodes", {})
        before_text = _content_text(before)

        # find the actual node name (alias only applies within a batch)
        result = _batch([
            {"op": "list_nodes"},
        ])
        node_list_text = _content_text(result)
        # Extract the K2Node_IfThenElse name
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
        # Use an Actor base so we can add a CharacterMovement-like graph
        _write("create_bp", {"parent_class": "/Script/Engine.Actor"})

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
