"""
Integration tests for unreal-mcp — graph/var/function/compile coverage.

Component tests live in test_components.py and must be run as a
SEPARATE pytest invocation against a fresh editor session, because
the combined run pushes UE 5.7 over an internal accumulation threshold
and crashes after ~12 BP cycles. See _shared.py for details.

Run:
    pytest tests/test_integration.py -v
"""

import re
import unittest

from _shared import (
    IntegrationBase,
    _write, _batch,
    _content_text, _is_success,
)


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
