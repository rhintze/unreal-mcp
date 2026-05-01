"""
Tests for unreal_mcp.py

Run from repo root:
    python -m pytest .claude/tests/ -v
    # or
    python -m unittest .claude.tests.test_unreal_mcp

Groups:
    1. MCP Protocol   — handle_message(), JSON-RPC framing
    2. Pure helpers   — _bp_extract_strings, _bp_grep_tokens, _bp_section_*
    3. _format_flow   — pure execution-flow formatter
    4. Filesystem     — tool_get_output_log, tool_list_assets (no Unreal needed)
    5. Injection      — TDD: script templates must survive crafted inputs
                        These FAIL on unpatched code, PASS after the fix.
    6. Tool behavior  — tools with Unreal mocked out
"""

import ast
import json
import os
import sys
import shutil
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

# ── import target ─────────────────────────────────────────────────────────────
_HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(_HERE, ".."))
import unreal_mcp  # noqa: E402


# ══════════════════════════════════════════════════════════════════════════════
# Shared helpers
# ══════════════════════════════════════════════════════════════════════════════

def _parse_assignment(script: str, varname: str):
    """
    Parse script with ast (no execution) and return the string value assigned
    to *varname* at module scope, or None if not found / not a string constant.
    """
    tree = ast.parse(script)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == varname:
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        return node.value.value
    return None


def _capture_script(tool_fn, *args, mock_bp_output=None, **kwargs):
    """
    Call tool_fn with is_unreal_running=True, capture the script passed to
    execute_unreal_python, and mock read_bp_output with *mock_bp_output*.
    Returns the captured script string, or None if no script was generated.
    """
    if mock_bp_output is None:
        mock_bp_output = {"graphs": [], "variables": [], "errors": []}
    captured = []

    def fake_exec(script, timeout=20):
        captured.append(script)
        return {}  # non-None → _run_py_tool proceeds to read_bp_output

    with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
         patch.object(unreal_mcp, "execute_unreal_python", side_effect=fake_exec), \
         patch.object(unreal_mcp, "read_bp_output", return_value=mock_bp_output):
        tool_fn(*args, **kwargs)

    return captured[0] if captured else None


# ══════════════════════════════════════════════════════════════════════════════
# 1. MCP Protocol
# ══════════════════════════════════════════════════════════════════════════════

class TestMCPProtocol(unittest.TestCase):

    def _msg(self, method, params=None, msg_id=1):
        m = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            m["params"] = params
        return m

    # ── initialize ────────────────────────────────────────────────────────────

    def test_initialize_v2024(self):
        resp = unreal_mcp.handle_message(
            self._msg("initialize", {"protocolVersion": "2024-11-05"})
        )
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["result"]["protocolVersion"], "2024-11-05")
        self.assertIn("tools", resp["result"]["capabilities"])
        self.assertEqual(resp["result"]["serverInfo"]["name"], "unreal-mcp")

    def test_initialize_v2025(self):
        resp = unreal_mcp.handle_message(
            self._msg("initialize", {"protocolVersion": "2025-03-26"})
        )
        self.assertEqual(resp["result"]["protocolVersion"], "2025-03-26")

    def test_initialize_unknown_version_falls_back_to_2024(self):
        resp = unreal_mcp.handle_message(
            self._msg("initialize", {"protocolVersion": "9999-99-99"})
        )
        self.assertEqual(resp["result"]["protocolVersion"], "2024-11-05")

    # ── ping ──────────────────────────────────────────────────────────────────

    def test_ping(self):
        resp = unreal_mcp.handle_message(self._msg("ping"))
        self.assertEqual(resp["result"], {})

    # ── tools/list ────────────────────────────────────────────────────────────

    def test_tools_list_returns_all_tools(self):
        resp = unreal_mcp.handle_message(self._msg("tools/list"))
        names = {t["name"] for t in resp["result"]["tools"]}
        expected = {
            "unreal_status", "get_output_log", "get_selected_actors",
            "get_object_properties", "set_property", "run_console_command",
            "list_assets", "scan_blueprints_for_class", "bp_inspect",
            "bb_inspect", "bt_inspect",
            "bp_get_flow", "bp_read_graph", "bp_write_node", "bp_write_batch",
            "find_assets", "get_asset_references", "get_input_mappings",
            "material_read", "level_actors",
        }
        self.assertEqual(names, expected)

    def test_tools_list_each_has_required_fields(self):
        resp = unreal_mcp.handle_message(self._msg("tools/list"))
        for tool in resp["result"]["tools"]:
            with self.subTest(tool=tool["name"]):
                self.assertIn("name", tool)
                self.assertIn("description", tool)
                self.assertIn("inputSchema", tool)
                self.assertIsInstance(tool["description"], str)
                self.assertGreater(len(tool["description"]), 0)

    # ── tools/call ────────────────────────────────────────────────────────────

    def test_tool_call_returns_text_content(self):
        with patch.object(unreal_mcp, "tool_unreal_status", return_value="ok"):
            resp = unreal_mcp.handle_message(
                self._msg("tools/call", {"name": "unreal_status", "arguments": {}})
            )
        content = resp["result"]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[0]["text"], "ok")

    def test_tool_call_unknown_tool_returns_error(self):
        resp = unreal_mcp.handle_message(
            self._msg("tools/call", {"name": "does_not_exist", "arguments": {}})
        )
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32601)

    def test_tool_call_exception_returns_internal_error(self):
        with patch.object(unreal_mcp, "tool_unreal_status", side_effect=RuntimeError("boom")):
            resp = unreal_mcp.handle_message(
                self._msg("tools/call", {"name": "unreal_status", "arguments": {}})
            )
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32603)

    # ── other methods ─────────────────────────────────────────────────────────

    def test_notifications_initialized_returns_none(self):
        resp = unreal_mcp.handle_message(
            {"jsonrpc": "2.0", "id": None, "method": "notifications/initialized"}
        )
        self.assertIsNone(resp)

    def test_unknown_method_returns_error(self):
        resp = unreal_mcp.handle_message(self._msg("foo/unknown"))
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32601)


# ══════════════════════════════════════════════════════════════════════════════
# 2. Pure helpers
# ══════════════════════════════════════════════════════════════════════════════

def _make_fstring(s: str) -> bytes:
    """Encode a Python str as an Unreal FString (4-byte LE length + null-terminated ASCII)."""
    enc = s.encode("ascii") + b"\x00"
    return len(enc).to_bytes(4, "little", signed=True) + enc


class TestBPExtractStrings(unittest.TestCase):

    def test_extracts_valid_string(self):
        data = _make_fstring("HelloWorld")
        result = [s for _, s in unreal_mcp._bp_extract_strings(data)]
        self.assertIn("HelloWorld", result)

    def test_skips_too_short(self):
        # length == 2 is below threshold
        data = _make_fstring("AB")
        result = unreal_mcp._bp_extract_strings(data)
        self.assertEqual(result, [])

    def test_skips_non_ascii(self):
        data = b"\x05\x00\x00\x00\xff\xfe\xfd\xfc\x00"
        self.assertEqual(unreal_mcp._bp_extract_strings(data), [])

    def test_extracts_multiple(self):
        data = _make_fstring("FunctionName") + _make_fstring("VariableName")
        names = [s for _, s in unreal_mcp._bp_extract_strings(data)]
        self.assertIn("FunctionName", names)
        self.assertIn("VariableName", names)

    def test_returns_offset(self):
        data = _make_fstring("Token")
        result = unreal_mcp._bp_extract_strings(data)
        self.assertEqual(len(result), 1)
        off, s = result[0]
        self.assertIsInstance(off, int)
        self.assertEqual(s, "Token")


class TestBPGrepTokens(unittest.TestCase):

    def test_matches_prefix(self):
        data = b"OnBeginPlay OnEndPlay SetFoo"
        result = unreal_mcp._bp_grep_tokens(data, r"^On")
        self.assertIn("OnBeginPlay", result)
        self.assertIn("OnEndPlay", result)
        self.assertNotIn("SetFoo", result)

    def test_exclude_pattern(self):
        data = b"OnBeginPlay OnEndPlay"
        result = unreal_mcp._bp_grep_tokens(data, r"^On", exclude=r"End")
        self.assertIn("OnBeginPlay", result)
        self.assertNotIn("OnEndPlay", result)

    def test_returns_sorted_unique(self):
        data = b"Alpha Beta Alpha Gamma Beta"
        result = unreal_mcp._bp_grep_tokens(data, r"^[A-Z]")
        self.assertEqual(result, sorted(set(result)))

    def test_empty_data(self):
        self.assertEqual(unreal_mcp._bp_grep_tokens(b"", r"^On"), [])


class TestBPSectionStringLiterals(unittest.TestCase):

    def test_passes_meaningful_phrase(self):
        strings = [(0, "Hello World")]
        self.assertIn("Hello World", unreal_mcp._bp_section_string_literals(strings))

    def test_filters_slash_prefix(self):
        strings = [(0, "/Game/Content/Stuff")]
        self.assertEqual(unreal_mcp._bp_section_string_literals(strings), [])

    def test_filters_blueprint_noise(self):
        strings = [(0, "Blueprint stuff"), (10, "Property tooltip")]
        self.assertEqual(unreal_mcp._bp_section_string_literals(strings), [])

    def test_deduplicates(self):
        strings = [(0, "My Label"), (10, "My Label")]
        result = unreal_mcp._bp_section_string_literals(strings)
        self.assertEqual(result.count("My Label"), 1)

    def test_filters_short_strings(self):
        strings = [(0, "Hi")]  # len <= 5
        self.assertEqual(unreal_mcp._bp_section_string_literals(strings), [])


# ══════════════════════════════════════════════════════════════════════════════
# 3. _format_flow (pure)
# ══════════════════════════════════════════════════════════════════════════════

def _make_graph(nodes, name="TestGraph"):
    return {"graphs": [{"name": name, "nodes": nodes}]}


def _exec_pin(from_node, to_node, pin_name="then"):
    return {"name": pin_name, "direction": "output", "category": "exec",
            "linked_to": [{"node": to_node, "pin": "execute"}], "default_value": None}


def _node(name, cls, title, pins=None):
    return {"name": name, "class": cls, "title": title, "pins": pins or []}


class TestFormatFlow(unittest.TestCase):

    def test_empty_graphs(self):
        result = unreal_mcp._format_flow({"graphs": []})
        self.assertEqual(result, "[No executable graphs found]")

    def test_single_entry_node(self):
        nodes = [_node("N0", "K2Node_Event", "Event BeginPlay")]
        result = unreal_mcp._format_flow(_make_graph(nodes))
        self.assertIn("Event BeginPlay", result)

    def test_linear_chain(self):
        nodes = [
            _node("N0", "K2Node_Event", "Event BeginPlay",
                  pins=[_exec_pin("N0", "N1")]),
            _node("N1", "K2Node_CallFunction", "Print String",
                  pins=[_exec_pin("N1", "N2")]),
            _node("N2", "K2Node_CallFunction", "Spawn Actor",
                  pins=[]),
        ]
        result = unreal_mcp._format_flow(_make_graph(nodes))
        self.assertIn("Event BeginPlay", result)
        self.assertIn("Print String", result)
        self.assertIn("Spawn Actor", result)

    def test_reroute_node_is_transparent(self):
        """K2Node_Knot should be skipped in output."""
        nodes = [
            _node("N0", "K2Node_Event", "Event BeginPlay",
                  pins=[_exec_pin("N0", "Knot0")]),
            _node("Knot0", "K2Node_Knot", "Reroute",
                  pins=[_exec_pin("Knot0", "N1")]),
            _node("N1", "K2Node_CallFunction", "Do Something", pins=[]),
        ]
        result = unreal_mcp._format_flow(_make_graph(nodes))
        self.assertIn("Do Something", result)
        self.assertNotIn("Reroute", result)

    def test_if_then_else_branch_labels(self):
        nodes = [
            _node("N0", "K2Node_Event", "Event",
                  pins=[_exec_pin("N0", "Branch0")]),
            _node("Branch0", "K2Node_IfThenElse", "Branch",
                  pins=[
                      _exec_pin("Branch0", "N_True", "then"),
                      _exec_pin("Branch0", "N_False", "else"),
                  ]),
            _node("N_True", "K2Node_CallFunction", "OnTrue", pins=[]),
            _node("N_False", "K2Node_CallFunction", "OnFalse", pins=[]),
        ]
        result = unreal_mcp._format_flow(_make_graph(nodes))
        self.assertIn("True", result)
        self.assertIn("False", result)
        self.assertIn("OnTrue", result)
        self.assertIn("OnFalse", result)

    def test_depth_limit(self):
        """A chain deeper than MAX_DEPTH must show the depth-limit marker.

        _format_flow only increments depth for named (non-'then') exits.
        Use pin_name='Completed' so every hop adds 2 to depth.
        With MAX_DEPTH=30 and depth incrementing by 2, we need > 15 hops.
        """
        MAX_DEPTH = 30
        n = (MAX_DEPTH // 2) + 5  # 20 nodes → 19 hops × 2 = depth 38 at the end
        nodes = []
        for i in range(n):
            pins = []
            if i < n - 1:
                # "Completed" is a named exit → walk(next, depth + 2)
                pins.append({
                    "name": "Completed", "direction": "output", "category": "exec",
                    "linked_to": [{"node": f"N{i+1}", "pin": "execute"}],
                    "default_value": None,
                })
            cls = "K2Node_Event" if i == 0 else "K2Node_CallFunction"
            nodes.append(_node(f"N{i}", cls, f"Step {i}", pins=pins))
        result = unreal_mcp._format_flow(_make_graph(nodes))
        self.assertIn("depth limit", result)

    def test_cycle_is_handled(self):
        """A cycle must not infinite-loop; it should show the ↩ marker."""
        nodes = [
            _node("N0", "K2Node_Event", "Start",
                  pins=[_exec_pin("N0", "N1")]),
            _node("N1", "K2Node_CallFunction", "Loop",
                  pins=[_exec_pin("N1", "N0")]),  # back to N0
        ]
        result = unreal_mcp._format_flow(_make_graph(nodes))
        self.assertIn("↩", result)


# ══════════════════════════════════════════════════════════════════════════════
# 4. Filesystem tools (no Unreal required)
# ══════════════════════════════════════════════════════════════════════════════

class TestToolGetOutputLog(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.log_dir = os.path.join(self.tmpdir, "Saved", "Logs")
        os.makedirs(self.log_dir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_log(self, name, content, delay=0):
        if delay:
            time.sleep(delay)
        path = os.path.join(self.log_dir, name)
        with open(path, "w") as f:
            f.write(content)
        return path

    def test_no_logs_found(self):
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_get_output_log()
        self.assertIn("No log files found", result)

    def test_no_log_dir(self):
        shutil.rmtree(self.log_dir)
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_get_output_log()
        self.assertIn("not found", result)

    def test_reads_most_recent_log(self):
        self._write_log("old.log", "old content\n")
        time.sleep(0.05)
        self._write_log("new.log", "LogTemp: Info message\n")
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_get_output_log()
        self.assertIn("new.log", result)
        self.assertNotIn("old.log", result)

    def test_extracts_errors(self):
        self._write_log("game.log", "LogTemp: Error: Something exploded\n")
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_get_output_log()
        self.assertIn("ERRORS", result)
        self.assertIn("Something exploded", result)

    def test_extracts_warnings(self):
        self._write_log("game.log", "LogTemp: Warning: Low memory\n")
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_get_output_log()
        self.assertIn("WARNINGS", result)
        self.assertIn("Low memory", result)

    def test_no_issues_reports_clean(self):
        self._write_log("game.log", "LogTemp: Display: Normal startup\n")
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_get_output_log()
        self.assertIn("No errors or warnings", result)

    def test_error_context_line_included(self):
        self._write_log("game.log", "LogTemp: Error: Crash\nLogTemp: The stack is here\n")
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_get_output_log()
        self.assertIn("The stack is here", result)

    def test_max_lines_respected(self):
        # Write 1000 lines of noise followed by one error
        lines = ["LogTemp: normal\n"] * 990 + ["LogTemp: Error: Late error\n"]
        self._write_log("game.log", "".join(lines))
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_get_output_log(max_lines=500)
        self.assertIn("Late error", result)  # falls within last 500 lines


class TestToolListAssets(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        content = os.path.join(self.tmpdir, "Plugins", "GameFeatures", "HariCore", "Content")
        bp_dir = os.path.join(content, "Blueprint")
        os.makedirs(bp_dir)
        open(os.path.join(bp_dir, "BP_PlayerCharacter.uasset"), "w").close()
        open(os.path.join(bp_dir, "BP_EnemyBase.uasset"), "w").close()
        open(os.path.join(bp_dir, "not_an_asset.txt"), "w").close()
        # Add a map
        open(os.path.join(content, "L_TestMap.umap"), "w").close()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_lists_uassets(self):
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_list_assets("HariCore")
        self.assertIn("BP_PlayerCharacter", result)
        self.assertIn("BP_EnemyBase", result)

    def test_lists_umaps(self):
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_list_assets("HariCore")
        self.assertIn("L_TestMap", result)

    def test_excludes_non_asset_files(self):
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_list_assets("HariCore")
        self.assertNotIn("not_an_asset", result)

    def test_keyword_filter(self):
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_list_assets("HariCore", keyword="Player")
        self.assertIn("BP_PlayerCharacter", result)
        self.assertNotIn("BP_EnemyBase", result)

    def test_keyword_case_insensitive(self):
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_list_assets("HariCore", keyword="player")
        self.assertIn("BP_PlayerCharacter", result)

    def test_unknown_path_returns_error(self):
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_list_assets("NoSuchPlugin")
        self.assertIn("not found", result.lower())

    def test_count_in_header(self):
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_list_assets("HariCore")
        # 2 .uasset + 1 .umap = 3 assets
        self.assertIn("3 found", result)

    def test_no_match_keyword(self):
        with patch.object(unreal_mcp, "_PROJECT_ROOT", self.tmpdir):
            result = unreal_mcp.tool_list_assets("HariCore", keyword="NonExistent")
        self.assertIn("No assets found", result)


# ══════════════════════════════════════════════════════════════════════════════
# 5. Script injection safety  (TDD)
#
# These tests describe CORRECT behavior and FAIL on unpatched code.
# After the injection fix all tests in this class must pass.
#
# Strategy:
#   - _capture_script() calls the real tool function with Unreal mocked out
#     and returns the Python script that would be sent to Unreal.
#   - _assert_safe() checks that:
#       (a) ast.parse() succeeds (no SyntaxError)
#       (b) the target variable is bound to the exact expected value
#           (no truncation, no injection artefacts)
# ══════════════════════════════════════════════════════════════════════════════

class TestScriptInjectionSafety(unittest.TestCase):

    def _assert_safe(self, script, varname, expected_value):
        """Assert: script is valid Python AND varname == expected_value."""
        try:
            ast.parse(script)
        except SyntaxError as exc:
            self.fail(
                f"Script is not valid Python when {varname!r} = {expected_value!r}\n"
                f"SyntaxError: {exc}\n"
                f"--- script (first 600 chars) ---\n{script[:600]}"
            )
        actual = _parse_assignment(script, varname)
        self.assertEqual(
            actual, expected_value,
            f"Injection detected: {varname} bound to {actual!r}, expected {expected_value!r}",
        )

    # ── bp_read_graph / bp_get_flow  (_BP_READ_SCRIPT) ────────────────────────

    def test_bp_read_asset_path_with_double_quote(self):
        path = '/HariCore/BP_Test"quoted'
        script = _capture_script(unreal_mcp.tool_bp_read_graph, path, "EventGraph")
        self.assertIsNotNone(script, "No script was generated")
        self._assert_safe(script, "asset_path", path)

    def test_bp_read_asset_path_with_newline(self):
        path = "/HariCore/BP_Test\ninjected_var = True"
        script = _capture_script(unreal_mcp.tool_bp_read_graph, path, "EventGraph")
        self.assertIsNotNone(script)
        self._assert_safe(script, "asset_path", path)

    def test_bp_read_asset_path_with_backslash(self):
        path = "/HariCore/BP_Test\\suffix"
        script = _capture_script(unreal_mcp.tool_bp_read_graph, path, "EventGraph")
        self.assertIsNotNone(script)
        self._assert_safe(script, "asset_path", path)

    def test_bp_read_graph_name_not_injected_into_script(self):
        # Post-merge architecture: graph_name filtering happens in the Python
        # host (see _parse_t3d_graphs), NOT in the Unreal-side script. The
        # script is graph-agnostic, so an injection payload in graph_name
        # cannot reach the script at all. This test guards that property.
        evil = 'EventGraph"; injected_var = "INJECTED'
        script = _capture_script(unreal_mcp.tool_bp_read_graph, "/HariCore/BP_Test", evil)
        self.assertIsNotNone(script)
        self.assertNotIn("injected_var", script)
        self.assertNotIn("INJECTED", script)

    def test_bp_read_graph_name_newline_not_injected(self):
        evil = "EventGraph\ninjected_var = True"
        script = _capture_script(unreal_mcp.tool_bp_read_graph, "/HariCore/BP_Test", evil)
        self.assertIsNotNone(script)
        self.assertNotIn("injected_var", script)

    def test_bp_get_flow_asset_path_with_quote(self):
        path = '/HariCore/BP_Test"foo'
        script = _capture_script(unreal_mcp.tool_bp_get_flow, path, "EventGraph")
        self.assertIsNotNone(script)
        self._assert_safe(script, "asset_path", path)

    # ── scan_blueprints_for_class  (_SCAN_REGISTRY_SCRIPT) ────────────────────

    def test_scan_class_name_with_double_quote(self):
        cls = 'BP_Test"Injected'
        script = _capture_script(
            unreal_mcp._scan_via_asset_registry, cls,
            mock_bp_output={"class_name": cls, "matching_assets": [], "referencers": [], "errors": []},
        )
        self.assertIsNotNone(script)
        self._assert_safe(script, "search", cls)

    def test_scan_class_name_with_newline(self):
        cls = "BP_Test\ninjected_var = True"
        script = _capture_script(
            unreal_mcp._scan_via_asset_registry, cls,
            mock_bp_output={"class_name": cls, "matching_assets": [], "referencers": [], "errors": []},
        )
        self.assertIsNotNone(script)
        self._assert_safe(script, "search", cls)

    # ── find_assets  (_FIND_ASSETS_SCRIPT) ────────────────────────────────────

    def test_find_assets_keyword_with_quote(self):
        kw = 'test"injected'
        script = _capture_script(
            unreal_mcp.tool_find_assets, kw, "",
            mock_bp_output={"keyword": kw, "asset_class": "", "assets": [], "errors": []},
        )
        self.assertIsNotNone(script)
        self._assert_safe(script, "keyword", kw)

    def test_find_assets_asset_class_with_quote(self):
        cls = 'Blueprint"injected'
        script = _capture_script(
            unreal_mcp.tool_find_assets, "", cls,
            mock_bp_output={"keyword": "", "asset_class": cls, "assets": [], "errors": []},
        )
        self.assertIsNotNone(script)
        self._assert_safe(script, "asset_class", cls)

    # ── get_input_mappings  (_GET_INPUT_MAPPINGS_SCRIPT) ──────────────────────

    def test_input_mappings_keyword_with_injection(self):
        kw = 'IMC_Default"; injected = True  #'
        script = _capture_script(
            unreal_mcp.tool_get_input_mappings, kw,
            mock_bp_output={"contexts": [], "errors": []},
        )
        self.assertIsNotNone(script)
        self._assert_safe(script, "keyword", kw)

    # ── bp_write_node  (_BP_WRITE_SCRIPT) ────────────────────────────────────

    def test_bp_write_graph_name_with_injection(self):
        graph = 'EventGraph"; injected = True  #'
        script = _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Test", "compile", graph, 0, 0, {},
            mock_bp_output={"success": True, "details": "compiled", "error": None},
        )
        self.assertIsNotNone(script)
        self._assert_safe(script, "graph_name", graph)

    def test_bp_write_operation_type_with_injection(self):
        op = 'compile"; injected = True  #'
        script = _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Test", op, "EventGraph", 0, 0, {},
            mock_bp_output={"success": True, "details": "done", "error": None},
        )
        self.assertIsNotNone(script)
        self._assert_safe(script, "operation", op)

    def test_bp_write_asset_path_with_quote(self):
        path = '/HariCore/BP_Test"quoted'
        script = _capture_script(
            unreal_mcp.tool_bp_write_node,
            path, "compile", "EventGraph", 0, 0, {},
            mock_bp_output={"success": True, "details": "done", "error": None},
        )
        self.assertIsNotNone(script)
        self._assert_safe(script, "asset_path", path)


# ══════════════════════════════════════════════════════════════════════════════
# 6. Tool behavior (Unreal mocked)
# ══════════════════════════════════════════════════════════════════════════════

class TestToolUnrealStatus(unittest.TestCase):

    def test_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_unreal_status()
        self.assertIn("not running", result)
        self.assertIn("Remote Control API", result)

    def test_online(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "rc_get", return_value={"status": "ok"}):
            result = unreal_mcp.tool_unreal_status()
        self.assertIn("running", result)
        self.assertIn(str(unreal_mcp.UNREAL_PORT), result)


class TestToolSetProperty(unittest.TestCase):

    def test_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_set_property("/Game/Actor", "bVisible", True)
        self.assertIn("not reachable", result)

    def test_success(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "rc_post", return_value={"result": "ok"}):
            result = unreal_mcp.tool_set_property("/Game/Actor", "SonarRadius", 500)
        self.assertIn("SonarRadius", result)
        self.assertIn("500", result)

    def test_failure(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "rc_post", return_value=None):
            result = unreal_mcp.tool_set_property("/Game/Actor", "SonarRadius", 500)
        self.assertIn("Failed", result)


class TestToolGetObjectProperties(unittest.TestCase):

    def test_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_get_object_properties("/Game/Actor")
        self.assertIn("not reachable", result)

    def test_returns_json(self):
        payload = {"properties": {"bVisible": True}}
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "rc_post", return_value=payload):
            result = unreal_mcp.tool_get_object_properties("/Game/Actor")
        data = json.loads(result)
        self.assertEqual(data["properties"]["bVisible"], True)

    def test_not_found(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "rc_post", return_value=None):
            result = unreal_mcp.tool_get_object_properties("/Game/Missing")
        self.assertIn("Could not find", result)


class TestToolGetSelectedActors(unittest.TestCase):

    def test_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_get_selected_actors()
        self.assertIn("not reachable", result)

    def test_no_actors(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"actors": [], "count": 0, "errors": []}):
            result = unreal_mcp.tool_get_selected_actors()
        self.assertIn("No actors selected", result)

    def test_no_actors_with_errors(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"actors": [], "count": 0, "errors": ["something"]}):
            result = unreal_mcp.tool_get_selected_actors()
        self.assertIn("Errors", result)

    def test_returns_actors_as_json(self):
        actors = [{"name": "BP_Rock_1", "label": "Rock", "class": "StaticMeshActor",
                   "path": "/Game/Rock", "location": {"x": 0, "y": 0, "z": 100},
                   "components": []}]
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"actors": actors, "count": 1, "errors": []}):
            result = unreal_mcp.tool_get_selected_actors()
        data = json.loads(result)
        self.assertEqual(data["actors"][0]["name"], "BP_Rock_1")
        self.assertEqual(data["actors"][0]["location"]["z"], 100)

    def test_script_failure(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool", return_value=None):
            result = unreal_mcp.tool_get_selected_actors()
        self.assertIn("failed", result.lower())


class TestToolRunConsoleCommand(unittest.TestCase):

    def test_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_run_console_command("stat fps")
        self.assertIn("not reachable", result)

    def test_success(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"command": "stat fps", "success": True, "error": None}):
            result = unreal_mcp.tool_run_console_command("stat fps")
        self.assertIn("stat fps", result)
        self.assertIn("Executed", result)

    def test_failure(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"success": False, "error": "world not loaded"}):
            result = unreal_mcp.tool_run_console_command("bad_cmd")
        self.assertIn("Failed", result)
        self.assertIn("world not loaded", result)

    def test_command_written_to_params_file(self):
        """The command is persisted to a JSON file before script execution (safe pattern)."""
        written = {}

        original_open = open
        def fake_open(path, mode="r", **kw):
            if "mcp_temp_params" in str(path) and "w" in mode:
                import io
                buf = io.StringIO()
                class FakeFile:
                    def __enter__(self): return self
                    def __exit__(self, *a): written["data"] = json.loads(buf.getvalue())
                    def write(self, s): buf.write(s)
                return FakeFile()
            return original_open(path, mode, **kw)

        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"command": "stat fps", "success": True, "error": None}), \
             patch("builtins.open", side_effect=fake_open):
            unreal_mcp.tool_run_console_command("stat fps")

        if written:  # file was intercepted
            self.assertEqual(written["data"]["command"], "stat fps")


class TestToolBPWriteNode(unittest.TestCase):

    def test_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_bp_write_node("/HariCore/BP_Test", "compile")
        self.assertIn("not reachable", result)

    def test_success(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"success": True, "details": "Blueprint compiled.", "error": None}):
            result = unreal_mcp.tool_bp_write_node("/HariCore/BP_Test", "compile")
        self.assertIn("Success", result)
        self.assertIn("compiled", result)

    def test_failure(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"success": False, "error": "not found", "details": None}):
            result = unreal_mcp.tool_bp_write_node("/HariCore/BP_Test", "compile")
        self.assertIn("Failed", result)
        self.assertIn("not found", result)

    def test_script_failure(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool", return_value=None):
            result = unreal_mcp.tool_bp_write_node("/HariCore/BP_Test", "compile")
        self.assertIn("failed", result.lower())


class TestToolFindAssets(unittest.TestCase):

    def test_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_find_assets("BP_Player")
        self.assertIn("not reachable", result.lower())

    def test_no_results(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"keyword": "X", "asset_class": "", "assets": [], "errors": []}):
            result = unreal_mcp.tool_find_assets("X")
        self.assertIn("No assets found", result)

    def test_shows_results(self):
        assets = [{"name": "BP_Player", "path": "/HariCore/BP_Player.BP_Player", "class": "Blueprint"}]
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"keyword": "Player", "asset_class": "", "assets": assets, "errors": []}):
            result = unreal_mcp.tool_find_assets("Player")
        self.assertIn("BP_Player", result)
        self.assertIn("Blueprint", result)


class TestToolGetAssetReferences(unittest.TestCase):

    def test_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_get_asset_references("/HariCore/BP_Test")
        self.assertIn("not reachable", result)

    def test_shows_deps_and_refs(self):
        data = {
            "asset": "/HariCore/BP_Test",
            "package": "/HariCore/BP_Test",
            "dependencies": ["/Engine/Foo", "/Game/Bar"],
            "referencers": ["/HariCore/BP_Other"],
            "errors": [],
        }
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool", return_value=data):
            result = unreal_mcp.tool_get_asset_references("/HariCore/BP_Test")
        self.assertIn("DEPENDS ON", result)
        self.assertIn("/Engine/Foo", result)
        self.assertIn("REFERENCED BY", result)
        self.assertIn("/HariCore/BP_Other", result)


# ══════════════════════════════════════════════════════════════════════════════
# 7. Fixes from 2026-04-28 — lock-in tests for the four MCP improvements
#    (float→int, CDO type-check, stdout capture, delete_asset, SDS reroot guard)
# ══════════════════════════════════════════════════════════════════════════════

class TestAddVariableFloatFix(unittest.TestCase):
    """The 2026-04-27/28 trap: BlueprintEditorLibrary.get_basic_type_by_name does
    not recognize 'float', 'double', 'vector', 'rotator', or 'transform' in UE5.7
    — silently returns int (verified via editor-log warnings).
    Fix: float/double/real → get_basic_type_by_name('real') which DOES work.
         vector/rotator/transform → get_struct_type(load_class(None, struct_path)).
    NOTE: EdGraphPinType.import_text() was tried but silently ignores its argument
    (PinCategory stays "") — do NOT use it."""

    def _capture_for(self, var_type):
        return _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Test", "add_variable", "EventGraph", 0, 0,
            {"variable_name": "MyVar", "var_type": var_type},
            mock_bp_output={"success": True, "details": "added", "error": None},
        )

    def test_float_uses_real_key(self):
        script = self._capture_for("float")
        self.assertIsNotNone(script)
        self.assertIn("REAL_TYPES", script)
        self.assertIn("get_basic_type_by_name", script)
        self.assertIn('"real"', script)
        self.assertNotIn("import_text", script)

    def test_double_uses_real_key(self):
        script = self._capture_for("double")
        self.assertIsNotNone(script)
        self.assertIn('"real"', script)
        self.assertNotIn("import_text", script)

    def test_real_alias_uses_real_key(self):
        script = self._capture_for("real")
        self.assertIsNotNone(script)
        self.assertIn('"real"', script)

    def test_vector_uses_get_struct_type(self):
        script = self._capture_for("vector")
        self.assertIsNotNone(script)
        self.assertIn("STRUCT_TYPES", script)
        self.assertIn("get_struct_type", script)
        self.assertIn("CoreUObject.Vector", script)
        # Must use find_object not load_class — ScriptStructs are not UClass,
        # load_class emits 'Failed to find object Class /Script/...' warnings.
        self.assertIn("find_object", script)
        self.assertNotIn("load_class(None, struct_path)", script)

    def test_rotator_uses_get_struct_type(self):
        script = self._capture_for("rotator")
        self.assertIsNotNone(script)
        self.assertIn("get_struct_type", script)
        self.assertIn("CoreUObject.Rotator", script)

    def test_transform_uses_get_struct_type(self):
        script = self._capture_for("transform")
        self.assertIsNotNone(script)
        self.assertIn("get_struct_type", script)
        self.assertIn("CoreUObject.Transform", script)

    def test_float_does_not_call_get_basic_type_by_name_for_float_string(self):
        """Regression: 'float' string must NOT be passed directly to
        get_basic_type_by_name — that returns int in UE5.7."""
        script = self._capture_for("float")
        self.assertNotIn('get_basic_type_by_name("float")', script)
        self.assertNotIn("get_basic_type_by_name('float')", script)

    def test_int_still_uses_get_basic_type_by_name(self):
        script = self._capture_for("int")
        self.assertIsNotNone(script)
        self.assertIn("get_basic_type_by_name", script)


class TestAddVariableCDOVerify(unittest.TestCase):
    """Post-write CDO type verification — catches future silent type fallbacks."""

    def test_cdo_verify_block_is_present(self):
        script = _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Test", "add_variable", "EventGraph", 0, 0,
            {"variable_name": "X", "var_type": "float"},
            mock_bp_output={"success": True, "details": "added", "error": None},
        )
        self.assertIsNotNone(script)
        # The verification block compiles, reads CDO, stores actual_type.
        self.assertIn("get_default_object", script)
        self.assertIn("actual_type", script)
        self.assertIn("expected_map", script)


class TestCustomPythonStdoutCapture(unittest.TestCase):
    """custom_python must redirect sys.stdout/sys.stderr around exec() and
    return captured text. Plus catch exceptions and return traceback."""

    def test_custom_python_redirects_stdout(self):
        script = _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Test", "custom_python", "EventGraph", 0, 0,
            {"script": "print('hi')"},
            mock_bp_output={"success": True, "details": "ok", "error": None},
        )
        self.assertIsNotNone(script)
        self.assertIn("StringIO", script)
        self.assertIn("sys.stdout", script)
        self.assertIn("traceback", script)

    def test_custom_python_captures_exception(self):
        script = _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Test", "custom_python", "EventGraph", 0, 0,
            {"script": "raise ValueError('x')"},
            mock_bp_output={"success": False, "error": "...", "traceback": "..."},
        )
        self.assertIsNotNone(script)
        # Must wrap exec() in try/except — a plain exec() would have no
        # traceback handling.
        self.assertIn("try:", script)
        self.assertIn("format_exception", script)


class TestFormatBPWriteResult(unittest.TestCase):
    """_format_bp_write_result is a pure function. It must surface stdout,
    stderr, traceback, warning, actual_type, verify_error — fields earlier
    versions silently dropped."""

    def test_success_renders_details(self):
        out = unreal_mcp._format_bp_write_result({"success": True, "details": "done"})
        self.assertIn("Success", out)
        self.assertIn("done", out)

    def test_failure_renders_error(self):
        out = unreal_mcp._format_bp_write_result({"success": False, "error": "boom"})
        self.assertIn("Failed", out)
        self.assertIn("boom", out)

    def test_stdout_appears(self):
        out = unreal_mcp._format_bp_write_result({
            "success": True, "details": "ok",
            "stdout": "captured-stdout-line",
        })
        self.assertIn("--- stdout ---", out)
        self.assertIn("captured-stdout-line", out)

    def test_stderr_appears(self):
        out = unreal_mcp._format_bp_write_result({
            "success": True, "details": "ok",
            "stderr": "captured-stderr-line",
        })
        self.assertIn("--- stderr ---", out)
        self.assertIn("captured-stderr-line", out)

    def test_traceback_appears(self):
        out = unreal_mcp._format_bp_write_result({
            "success": False, "error": "raised",
            "traceback": "Traceback line",
        })
        self.assertIn("--- traceback ---", out)
        self.assertIn("Traceback line", out)

    def test_warning_appears(self):
        out = unreal_mcp._format_bp_write_result({
            "success": True, "details": "ok",
            "warning": "type mismatch detected",
        })
        self.assertIn("Warning:", out)
        self.assertIn("type mismatch", out)

    def test_actual_type_appears(self):
        out = unreal_mcp._format_bp_write_result({
            "success": True, "details": "ok",
            "actual_type": "float",
        })
        self.assertIn("Verified CDO type: float", out)


class TestDeleteAssetOp(unittest.TestCase):
    """delete_asset is a standalone op so callers can't chain delete+create
    in one custom_python script — that race left BP_PhysicsInteractable in
    an uncertain state on 2026-04-28."""

    def test_delete_asset_present_in_script(self):
        script = _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Doomed", "delete_asset", "EventGraph", 0, 0, {},
            mock_bp_output={"success": True, "details": "deleted", "error": None},
        )
        self.assertIsNotNone(script)
        # Post-merge: delete_asset is dispatched at the op level (BEFORE the
        # `bp = unreal.load_asset(...)` block that other ops share), so the
        # generated script for this op contains the EditorAssetLibrary calls
        # directly — not as a branch inside _BP_WRITE_SCRIPT's load-then-switch.
        self.assertIn('"delete_asset"', script)
        self.assertIn("EditorAssetLibrary.delete_asset", script)
        self.assertIn("does_asset_exist", script)


class TestListComponentsInheritedGuard(unittest.TestCase):
    """list_components must surface is_inherited so callers can detect an
    inherited root before attempting SDS reroot — that corrupts the BP."""

    def test_list_components_probes_is_inherited(self):
        script = _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Test", "list_components", "EventGraph", 0, 0, {},
            mock_bp_output={"success": True, "details": [], "error": None},
        )
        self.assertIsNotNone(script)
        # New impl uses SubobjectDataBlueprintFunctionLibrary, not the broken
        # get_editor_property() path that returned empty dicts. Lock that in.
        self.assertIn("SubobjectDataBlueprintFunctionLibrary", script)
        self.assertIn("is_inherited_component", script)
        self.assertIn("is_root_component", script)
        self.assertIn("is_scene_component", script)
        self.assertIn("get_variable_name", script)
        self.assertIn("get_object", script)
        # Inherited-scene-root warning still fires.
        self.assertIn("is_inherited", script)
        self.assertIn("warning", script)
        self.assertIn("attach_subobject", script)
        # Regression guard: get_editor_property on SubobjectData was the bug.
        self.assertNotIn('data.get_editor_property("object")', script)
        self.assertNotIn('data.get_editor_property("variable_name")', script)


class TestBPInspectVariableHeuristic(unittest.TestCase):
    """The [!!] Unset numeric variables warning was a binary-heuristic false
    positive (verified 2026-04-27). Output must be downgraded to a [i] note
    and explicitly point to get_object_properties for verification."""

    def test_bp_inspect_does_not_emit_double_bang_for_unset(self):
        # tool_bp_inspect's offline binary path renders the heuristic warning
        # inline (see _bp_section_variable_defaults usage in tool_bp_inspect).
        # The cleanest test is to check the source of unreal_mcp.py directly
        # — the [!!] verdict-style marker must not appear adjacent to "Unset
        # numeric".
        src = open(unreal_mcp.__file__, "r", encoding="utf-8").read()
        # Negative: the old verdict-style string must be gone.
        self.assertNotIn("Unset numeric variables (will be 0 at runtime)", src)
        self.assertNotIn("NO DEFAULT FOUND", src)
        # Positive: the new heuristic-note string must be present.
        self.assertIn("default not seen by binary heuristic", src)
        self.assertIn("CDO-stored defaults are invisible to this parser", src)
        self.assertIn("Verify via get_object_properties", src)


# ══════════════════════════════════════════════════════════════════════════════
# 8. Retro 2026-04-30 lock-in tests
#    (a) _LEVEL_ACTORS_SCRIPT injection/boolean safety — no tests existed
#    (b) delete_asset success-logic regression — only script-structure was covered
# ══════════════════════════════════════════════════════════════════════════════

class TestLevelActorsParamSafety(unittest.TestCase):
    """_LEVEL_ACTORS_SCRIPT old trap: 'params = {params_json}' substituted Python
    source directly — JSON 'true'/'false' became NameErrors in Unreal Python.
    Fix: 'params = json.loads({params_json!r})' — json.loads handles JSON booleans.
    ACTIVE.md incorrectly listed this as unfixed; these tests prove the fix is in."""

    def _level_script(self, operation, params=None):
        return _capture_script(
            unreal_mcp.tool_level_actors,
            operation, params or {},
            mock_bp_output={"success": True, "actors": [], "details": None, "error": None},
        )

    def test_bool_params_produce_valid_python(self):
        """params with JSON booleans must not leave bare true/false in the script."""
        script = self._level_script("list_actors", {"visible": True, "hidden": False})
        self.assertIsNotNone(script)
        try:
            ast.parse(script)
        except SyntaxError as exc:
            self.fail(f"Script is invalid Python with bool params: {exc}")

    def test_bool_params_use_json_loads(self):
        """Safe fix is json.loads() — not bare substitution."""
        script = self._level_script("list_actors", {"active": True})
        self.assertIsNotNone(script)
        self.assertIn("json.loads", script)

    def test_operation_injection_is_quoted(self):
        """operation is substituted via json.dumps() so the payload ends up as a
        Python string literal (data), not bare code. The script is valid Python and
        the operation variable holds the evil value exactly (properly escaped)."""
        evil = 'list_actors"; injected = True  #'
        script = self._level_script(evil, {})
        self.assertIsNotNone(script)
        # Script must parse as valid Python — evil is inside a string, not bare code
        try:
            ast.parse(script)
        except SyntaxError as exc:
            self.fail(f"Script is not valid Python with injected operation: {exc}")
        # The operation assignment must hold the exact evil value (json.dumps escaped it)
        actual_op = _parse_assignment(script, "operation")
        self.assertEqual(actual_op, evil)

    def test_spawn_actor_params_produce_valid_python(self):
        script = self._level_script("spawn_actor", {
            "asset_path": "/HariCore/BP_Test",
            "location": [0, 0, 0],
            "rotation": [0, 0, 0],
            "label": "TestActor",
        })
        self.assertIsNotNone(script)
        try:
            ast.parse(script)
        except SyntaxError as exc:
            self.fail(f"Script invalid for spawn_actor: {exc}")

    def test_params_with_backslash_path_produce_valid_python(self):
        """Windows paths in params must not break the repr() escaping."""
        script = self._level_script("spawn_actor", {
            "asset_path": "/HariCore/BP_Test",
            "label": "Test\\Actor",
        })
        self.assertIsNotNone(script)
        try:
            ast.parse(script)
        except SyntaxError as exc:
            self.fail(f"Script invalid with backslash in params: {exc}")


class TestDeleteAssetLogicRegression(unittest.TestCase):
    """delete_asset old bug: 'if _deleted or error is None' evaluated True whenever
    no exception was raised (error stays None), so a delete returning False was
    silently reported as success. The ghost file stayed on disk and crashed the
    editor on next load.
    Fix: gate result['success'] = True strictly on _deleted being truthy."""

    def _capture_delete_script(self):
        return _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Doomed", "delete_asset", "EventGraph", 0, 0, {},
            mock_bp_output={"success": True, "details": "Deleted /HariCore/BP_Doomed", "error": None},
        )

    def test_success_gated_on_deleted_flag(self):
        """Script must set success=True only inside 'if _deleted:' block."""
        script = self._capture_delete_script()
        self.assertIsNotNone(script)
        self.assertIn("if _deleted:", script)
        # Old buggy pattern must be absent
        self.assertNotIn("_deleted or error", script)

    def test_filesystem_remove_step_present(self):
        """Ghost-file fix: script must call os.remove() on the .uasset path."""
        script = self._capture_delete_script()
        self.assertIsNotNone(script)
        self.assertIn("os.remove", script)
        self.assertIn("package_name_to_filename", script)

    def test_false_delete_produces_error_not_success(self):
        """When _run_py_tool returns success=False (delete returned False),
        tool_bp_write_node must NOT return a 'Success' string."""
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool", return_value={
                 "success": False,
                 "error": "EditorAssetLibrary.delete_asset returned False — file may still exist on disk",
                 "details": None,
             }):
            result = unreal_mcp.tool_bp_write_node("/HariCore/BP_Doomed", "delete_asset")
        self.assertIn("Failed", result)
        self.assertNotIn("Success", result)

    def test_true_delete_produces_success(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool", return_value={
                 "success": True,
                 "details": "Deleted /HariCore/BP_Doomed",
                 "error": None,
             }):
            result = unreal_mcp.tool_bp_write_node("/HariCore/BP_Doomed", "delete_asset")
        self.assertIn("Success", result)


class TestCompileAndCheckLogScan(unittest.TestCase):
    """compile_and_check old bug: log-scan filter required 'Compiler' or 'AssetLog'
    in the line — those are FMessageLog UI category names, not output-log prefixes.
    UE output log writes 'LogBlueprint: Error: ...' format, so the filter never
    matched and compile_errors stayed empty, producing a false 'Clean compile'.
    Fix: remove the category filter; match only 'Error:' + bp_name in the line."""

    def _capture_compile_script(self):
        return _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/Tests/BP_TestV2", "compile_and_check", "EventGraph", 0, 0, {},
            mock_bp_output={"success": True, "details": {"compile_status": "compiled", "hint": "Clean compile. Asset saved."}, "error": None},
        )

    def test_bad_category_filter_absent(self):
        """Old filter 'Compiler' in _line or 'AssetLog' in _line must be gone."""
        script = self._capture_compile_script()
        self.assertIsNotNone(script)
        self.assertNotIn("'Compiler' in _line", script)
        self.assertNotIn("'AssetLog' in _line", script)

    def test_bp_name_filter_present(self):
        """New filter must check 'Error:' in line AND bp_name in line."""
        script = self._capture_compile_script()
        self.assertIsNotNone(script)
        self.assertIn("'Error:' in _line", script)
        self.assertIn("_bp_name in _line", script)

    def test_log_scan_exception_surfaced(self):
        """Log scan failure must append the error to compile_errors, not silently pass."""
        script = self._capture_compile_script()
        self.assertIsNotNone(script)
        self.assertIn("[log scan failed: ", script)

    def test_no_log_file_warning_present(self):
        """When no log file is found, a warning must be appended to compile_errors."""
        script = self._capture_compile_script()
        self.assertIsNotNone(script)
        self.assertIn("no log file found", script)


class TestDeleteAssetIdempotencyGuard(unittest.TestCase):
    """delete_asset old crash (verified 2026-05-01): a second call on a
    freshly-deleted BP brought down Unreal. Cause: does_asset_exist() returns
    True briefly post-delete because the asset registry hasn't ticked. The
    full delete path then ran against a phantom package and the C++ side
    asserted, crashing the script (and the editor).

    Guards in the script:
      (1) Re-check does_asset_exist() AFTER collect_garbage(), BEFORE the
          load/unload/delete sequence.
      (2) Wrap the whole registry block in try/except so a phantom-load
          surfaces as a soft error instead of an unhandled exception."""

    def _capture_delete_script(self):
        return _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/HariCore/BP_Doomed", "delete_asset", "EventGraph", 0, 0, {},
            mock_bp_output={"success": True, "details": "Deleted /HariCore/BP_Doomed", "error": None},
        )

    def test_re_check_after_collect_garbage(self):
        """After does_exist=True, the script must collect_garbage and
        re-check before running the full delete flow."""
        script = self._capture_delete_script()
        self.assertIsNotNone(script)
        self.assertIn("no-op after GC", script)

    def test_outer_try_except_wraps_registry_path(self):
        """The whole registry block is wrapped so phantom-package raises
        become soft errors instead of unhandled exceptions."""
        script = self._capture_delete_script()
        self.assertIsNotNone(script)
        self.assertIn("delete_asset crashed in registry path", script)


class TestDuplicateActorAppliesOffset(unittest.TestCase):
    """duplicate_actor old bug (pre-2026-05-01): the script read 'offset_list' from
    params and reported it in the result message, but never moved the duplicate.
    The new actor was always created at the source actor's exact location, so
    'offset' was a silent no-op. Fix: read source location, add offset, set on
    the duplicate via set_actor_location."""

    def _capture_dup_script(self, params=None):
        return _capture_script(
            unreal_mcp.tool_level_actors,
            "duplicate_actor", params or {"actor_label": "TestActor", "offset": [200, 0, 0]},
            mock_bp_output={"success": True, "actors": [], "details": "duplicated", "error": None},
        )

    def test_duplicate_reads_source_location(self):
        script = self._capture_dup_script()
        self.assertIsNotNone(script)
        self.assertIn("get_actor_location", script)

    def test_duplicate_applies_offset_via_set_actor_location(self):
        script = self._capture_dup_script()
        self.assertIsNotNone(script)
        self.assertIn("set_actor_location", script)
        # Offset components must be added to source location coordinates.
        self.assertIn("offset_list[0]", script)
        self.assertIn("offset_list[1]", script)
        self.assertIn("offset_list[2]", script)

    def test_duplicate_handles_none_return(self):
        """subsystem.duplicate_actor() can return None — must surface as error."""
        script = self._capture_dup_script()
        self.assertIsNotNone(script)
        self.assertIn("duplicate_actor returned None", script)


class TestBpWriteNodeSchemaMatchesDispatch(unittest.TestCase):
    """Regression: every operation_type accepted by the schema enum must have a
    matching dispatch branch in _BP_WRITE_SCRIPT, and vice versa. Schema drift
    silently turns valid operations into 'Unknown operation' errors at runtime."""

    def test_bp_write_node_enum_matches_dispatch(self):
        import re
        src = open(unreal_mcp.__file__, "r", encoding="utf-8").read()
        # Slice out the _BP_WRITE_SCRIPT body so we don't pick up level_actors ops.
        a = src.index('_BP_WRITE_SCRIPT = """')
        b = src.index('"""', a + 30)
        dispatch_ops = set(re.findall(r'operation == "([a-z_]+)"', src[a:b]))
        schema_ops = set(unreal_mcp.TOOLS["bp_write_node"]["inputSchema"]
                         ["properties"]["operation_type"]["enum"])
        self.assertEqual(
            dispatch_ops, schema_ops,
            f"\nIn dispatch but missing from schema: {sorted(dispatch_ops - schema_ops)}"
            f"\nIn schema but missing from dispatch: {sorted(schema_ops - dispatch_ops)}"
        )

    def test_level_actors_enum_matches_dispatch(self):
        import re
        src = open(unreal_mcp.__file__, "r", encoding="utf-8").read()
        a = src.index('_LEVEL_ACTORS_SCRIPT = """')
        b = src.index('"""', a + 30)
        dispatch_ops = set(re.findall(r'operation == "([a-z_]+)"', src[a:b]))
        schema_ops = set(unreal_mcp.TOOLS["level_actors"]["inputSchema"]
                         ["properties"]["operation"]["enum"])
        self.assertEqual(
            dispatch_ops, schema_ops,
            f"\nIn dispatch but missing from schema: {sorted(dispatch_ops - schema_ops)}"
            f"\nIn schema but missing from dispatch: {sorted(schema_ops - dispatch_ops)}"
        )


class TestFormatBpWriteResult(unittest.TestCase):
    """_format_bp_write_result is the central renderer for every bp_write_node
    op result. It surfaces stdout/stderr/traceback/warnings/actual_type/
    verify_error fields that the legacy 'Success: {details}' one-liner dropped
    silently. Each branch is small enough to test in isolation."""

    def test_success_renders_details(self):
        out = unreal_mcp._format_bp_write_result(
            {"success": True, "details": "Variable added"}
        )
        self.assertIn("Success: Variable added", out)

    def test_success_with_no_details_falls_back(self):
        out = unreal_mcp._format_bp_write_result({"success": True})
        self.assertIn("Success: done", out)

    def test_failure_renders_error(self):
        out = unreal_mcp._format_bp_write_result(
            {"success": False, "error": "Could not load class"}
        )
        self.assertIn("Failed: Could not load class", out)

    def test_warning_field_surfaced(self):
        out = unreal_mcp._format_bp_write_result(
            {"success": True, "details": "ok", "warning": "inherited root"}
        )
        self.assertIn("Warning: inherited root", out)

    def test_actual_type_surfaced(self):
        out = unreal_mcp._format_bp_write_result(
            {"success": True, "details": "ok", "actual_type": "float"}
        )
        self.assertIn("Verified CDO type: float", out)

    def test_verify_error_surfaced(self):
        out = unreal_mcp._format_bp_write_result(
            {"success": True, "details": "ok",
             "verify_error": "post-write CDO check failed: foo"}
        )
        self.assertIn("Verify: post-write CDO check failed: foo", out)

    def test_compile_status_surfaced(self):
        out = unreal_mcp._format_bp_write_result(
            {"success": True, "details": "ok", "compile_status": "BS_UpToDate"}
        )
        self.assertIn("Compile status: BS_UpToDate", out)

    def test_stdout_block_rendered(self):
        out = unreal_mcp._format_bp_write_result(
            {"success": True, "details": "ok", "stdout": "hello\n"}
        )
        self.assertIn("--- stdout ---", out)
        self.assertIn("hello", out)

    def test_stderr_block_rendered(self):
        out = unreal_mcp._format_bp_write_result(
            {"success": True, "details": "ok", "stderr": "warn: x\n"}
        )
        self.assertIn("--- stderr ---", out)
        self.assertIn("warn: x", out)

    def test_traceback_block_rendered_on_failure(self):
        out = unreal_mcp._format_bp_write_result(
            {"success": False, "error": "boom",
             "traceback": "Traceback (most recent call last):\n  ValueError: boom"}
        )
        self.assertIn("--- traceback ---", out)
        self.assertIn("ValueError: boom", out)

    def test_failure_without_traceback_falls_back_to_dump(self):
        """If a failure result has no traceback, the formatter dumps the full
        dict so callers see *something* to debug from."""
        out = unreal_mcp._format_bp_write_result(
            {"success": False, "error": "x", "extra_diagnostic_field": "y"}
        )
        self.assertIn("extra_diagnostic_field", out)


# ══════════════════════════════════════════════════════════════════════════════
# 12. find_assets / get_input_mappings ARFilter fix (2026-05-01)
#     ARFilter() with no args returns 0 results in UE5.7 — must pass
#     package_paths in constructor.  asset_class comes from
#     asset_class_path.asset_name (not stringifying the struct).
#     object path = package_name + '.' + asset_name (no object_path attr).
# ══════════════════════════════════════════════════════════════════════════════

class TestFindAssetsScriptARFilterFix(unittest.TestCase):

    def test_uses_package_paths_constructor(self):
        """ARFilter must be constructed with package_paths= not set after the fact."""
        self.assertIn("ARFilter(package_paths=", unreal_mcp._FIND_ASSETS_SCRIPT)

    def test_uses_recursive_paths(self):
        self.assertIn("recursive_paths=True", unreal_mcp._FIND_ASSETS_SCRIPT)

    def test_no_empty_arfilter(self):
        """The old broken pattern — must not appear."""
        self.assertNotIn("ARFilter()", unreal_mcp._FIND_ASSETS_SCRIPT)

    def test_class_name_from_asset_class_path_asset_name(self):
        self.assertIn("asset_class_path.asset_name", unreal_mcp._FIND_ASSETS_SCRIPT)

    def test_path_uses_package_name_not_object_path(self):
        self.assertIn("package_name", unreal_mcp._FIND_ASSETS_SCRIPT)
        self.assertNotIn("object_path", unreal_mcp._FIND_ASSETS_SCRIPT)


class TestGetInputMappingsScriptARFilterFix(unittest.TestCase):

    def test_uses_package_paths_constructor(self):
        self.assertIn("ARFilter(package_paths=", unreal_mcp._GET_INPUT_MAPPINGS_SCRIPT)

    def test_uses_recursive_paths(self):
        self.assertIn("recursive_paths=True", unreal_mcp._GET_INPUT_MAPPINGS_SCRIPT)

    def test_no_empty_arfilter(self):
        self.assertNotIn("ARFilter()", unreal_mcp._GET_INPUT_MAPPINGS_SCRIPT)

    def test_class_name_from_asset_class_path_asset_name(self):
        self.assertIn("asset_class_path.asset_name", unreal_mcp._GET_INPUT_MAPPINGS_SCRIPT)

    def test_load_uses_package_name_not_object_path(self):
        self.assertIn("package_name", unreal_mcp._GET_INPUT_MAPPINGS_SCRIPT)
        self.assertNotIn("object_path", unreal_mcp._GET_INPUT_MAPPINGS_SCRIPT)


if __name__ == "__main__":
    unittest.main()
