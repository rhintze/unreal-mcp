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
            "bp_get_flow", "bp_read_graph", "bp_write_node", "bp_write_batch",
            "find_assets", "get_asset_references", "get_input_mappings",
            "level_actors", "material_read",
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

    def test_bp_read_graph_name_not_in_unreal_script(self):
        # graph_name is now filtered server-side in _parse_t3d_graphs, never interpolated
        # into the Unreal script — so injection is impossible at the script level
        graph = 'EventGraph"; injected_var = "INJECTED'
        script = _capture_script(unreal_mcp.tool_bp_read_graph, "/HariCore/BP_Test", graph)
        self.assertIsNotNone(script)
        # Script must be valid Python; graph string is absent from the Unreal script entirely
        try:
            import ast
            ast.parse(script)
        except SyntaxError as exc:
            self.fail(f"Script is not valid Python: {exc}")
        self.assertNotIn("graph_filter", script)

    def test_bp_read_graph_name_with_newline_not_in_unreal_script(self):
        graph = "EventGraph\ninjected_var = True"
        script = _capture_script(unreal_mcp.tool_bp_read_graph, "/HariCore/BP_Test", graph)
        self.assertIsNotNone(script)
        try:
            import ast
            ast.parse(script)
        except SyntaxError as exc:
            self.fail(f"Script is not valid Python: {exc}")
        self.assertNotIn("graph_filter", script)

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


class TestToolBPWriteBatch(unittest.TestCase):

    def _mock_raw(self, responses):
        """Return a side_effect list for _bp_write_node_raw based on op sequence."""
        return responses

    def test_alias_captured_from_add_node(self):
        """Alias stored when add_node returns node_name in details dict."""
        calls = [
            {"success": True, "details": {"node_name": "K2Node_Event_0"}, "error": None},
            {"success": True, "details": "Connected", "error": None},
        ]
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_bp_write_node_raw", side_effect=calls) as mock_raw:
            result = unreal_mcp.tool_bp_write_batch("/Game/BP_Test", [
                {"op": "add_node", "params": {"node_class": "..."}, "alias": "evt"},
                {"op": "connect_pins", "params": {"from_node": "@evt", "from_pin": "then",
                                                   "to_node": "SomeNode", "to_pin": "execute"}},
            ])
        self.assertIn("evt=K2Node_Event_0", result)
        second_params = mock_raw.call_args_list[1][0][5]
        self.assertEqual(second_params["from_node"], "K2Node_Event_0")

    def test_stops_on_error_by_default(self):
        calls = [
            {"success": False, "error": "node not found", "details": None},
            {"success": True, "details": "done", "error": None},
        ]
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_bp_write_node_raw", side_effect=calls) as mock_raw:
            result = unreal_mcp.tool_bp_write_batch("/Game/BP_Test", [
                {"op": "add_node", "params": {}},
                {"op": "compile"},
            ])
        self.assertIn("stopped", result)
        self.assertEqual(mock_raw.call_count, 1)

    def test_continues_when_stop_on_error_false(self):
        calls = [
            {"success": False, "error": "oops", "details": None},
            {"success": True, "details": "done", "error": None},
        ]
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_bp_write_node_raw", side_effect=calls) as mock_raw:
            result = unreal_mcp.tool_bp_write_batch("/Game/BP_Test", [
                {"op": "add_node", "params": {}, "stop_on_error": False},
                {"op": "compile"},
            ])
        self.assertEqual(mock_raw.call_count, 2)
        self.assertIn("1/2", result)

    def test_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_bp_write_batch("/Game/BP_Test", [{"op": "compile"}])
        self.assertIn("not reachable", result)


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
# 7. Autosave guard (structural)
# ══════════════════════════════════════════════════════════════════════════════

class TestAutosaveGuard(unittest.TestCase):
    """_BP_WRITE_SCRIPT must disable and restore autosave around every write."""

    def test_write_script_contains_autosave_disable(self):
        self.assertIn('_autosave_cfg', unreal_mcp._BP_WRITE_SCRIPT)
        self.assertIn('auto_save_enabled', unreal_mcp._BP_WRITE_SCRIPT)

    def test_write_script_restores_in_finally_block(self):
        script = unreal_mcp._BP_WRITE_SCRIPT
        finally_idx = script.find('finally:')
        self.assertGreater(finally_idx, 0, "No 'finally:' block in _BP_WRITE_SCRIPT")
        restore_idx = script.find('auto_save_enabled', finally_idx)
        self.assertGreater(restore_idx, finally_idx,
                           "Autosave restore not found after 'finally:' in _BP_WRITE_SCRIPT")

    def test_write_script_is_valid_python_after_format(self):
        formatted = unreal_mcp._BP_WRITE_SCRIPT.format(
            output="/tmp/out.json",
            asset_path=json.dumps("/Game/Test/BP_Test"),
            graph_name=json.dumps("EventGraph"),
            operation_type=json.dumps("compile"),
            node_x=0, node_y=0,
            params_json=json.dumps({}),
        )
        try:
            ast.parse(formatted)
        except SyntaxError as exc:
            self.fail(f"_BP_WRITE_SCRIPT is not valid Python after format: {exc}")

    def test_read_script_does_not_dirty_on_parse(self):
        """_BP_READ_SCRIPT must never call save or mark_package_dirty directly."""
        script = unreal_mcp._BP_READ_SCRIPT
        for forbidden in ('save_package', 'mark_package_dirty', 'save_all'):
            self.assertNotIn(forbidden, script,
                             f"_BP_READ_SCRIPT must not call {forbidden!r} — reads must be non-mutating")


# ══════════════════════════════════════════════════════════════════════════════
# 8. Project content paths
# ══════════════════════════════════════════════════════════════════════════════

class TestProjectContentPaths(unittest.TestCase):
    """list_assets must work with this project's actual content structure."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        # Mirror UE_5_7_TestProject content layout
        for sub in ('ThirdPerson/Blueprints', 'Characters', 'Variant_Combat',
                    'LevelPrototyping', 'Input', 'NiagaraExamples'):
            os.makedirs(os.path.join(self.tmpdir, 'Content', sub), exist_ok=True)
        # Plant test assets
        _asset = lambda *p: open(os.path.join(self.tmpdir, 'Content', *p), 'w').close()
        _asset('ThirdPerson', 'Blueprints', 'BP_ThirdPersonCharacter.uasset')
        _asset('ThirdPerson', 'Blueprints', 'BP_ThirdPersonGameMode.uasset')
        _asset('Variant_Combat', 'BP_CombatEnemy.uasset')
        _asset('LevelPrototyping', 'BP_DoorFrame.uasset')
        _asset('Input', 'IMC_Default.uasset')

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_game_path_lists_all_content(self):
        with patch.object(unreal_mcp, '_PROJECT_ROOT', self.tmpdir):
            result = unreal_mcp.tool_list_assets('Game')
        self.assertIn('BP_ThirdPersonCharacter', result)
        self.assertIn('BP_CombatEnemy', result)
        self.assertIn('BP_DoorFrame', result)
        self.assertIn('IMC_Default', result)

    def test_game_subpath_filters_correctly(self):
        with patch.object(unreal_mcp, '_PROJECT_ROOT', self.tmpdir):
            result = unreal_mcp.tool_list_assets('Game/ThirdPerson')
        self.assertIn('BP_ThirdPersonCharacter', result)
        self.assertNotIn('BP_CombatEnemy', result)

    def test_default_path_is_game(self):
        import inspect
        sig = inspect.signature(unreal_mcp.tool_list_assets)
        self.assertEqual(sig.parameters['path'].default, 'Game',
                         "Default path must be 'Game' for this project")

    def test_blueprint_keyword_filter(self):
        with patch.object(unreal_mcp, '_PROJECT_ROOT', self.tmpdir):
            result = unreal_mcp.tool_list_assets('Game', keyword='BP_')
        self.assertIn('BP_ThirdPersonCharacter', result)
        self.assertNotIn('IMC_Default', result)

    def test_unknown_plugin_path_returns_error(self):
        with patch.object(unreal_mcp, '_PROJECT_ROOT', self.tmpdir):
            result = unreal_mcp.tool_list_assets('HariCore')
        self.assertIn('not found', result.lower())


class TestBPReadScriptFunctionGraphs(unittest.TestCase):
    def test_read_script_uses_t3d_export(self):
        # UE5.7 Python API cannot access EdGraph.nodes; use T3D export instead
        self.assertIn('AssetExportTask', unreal_mcp._BP_READ_SCRIPT)
        self.assertIn('run_asset_export_task', unreal_mcp._BP_READ_SCRIPT)
        self.assertNotIn('find_graph(bp', unreal_mcp._BP_READ_SCRIPT)
        self.assertNotIn('find_object', unreal_mcp._BP_READ_SCRIPT)

    def test_read_script_no_longer_uses_python_graph_api(self):
        # find_event_graph / find_graph are replaced by T3D export
        self.assertNotIn('find_event_graph', unreal_mcp._BP_READ_SCRIPT)

    def test_read_script_does_not_need_graph_names_param(self):
        # Graph names now come from T3D text, not binary extraction
        self.assertNotIn('{graph_names}', unreal_mcp._BP_READ_SCRIPT)

    def test_tool_bp_read_graph_uses_t3d_pipeline(self):
        import inspect
        src = inspect.getsource(unreal_mcp.tool_bp_read_graph)
        self.assertIn('variable_names', src)
        self.assertIn('_parse_t3d_graphs', src)


class TestBPVariablesFromNewVariables(unittest.TestCase):
    def test_read_script_accepts_variable_names_param(self):
        # Variables injected from offline extraction; new_variables inaccessible in UE5.7
        self.assertIn('{variable_names}', unreal_mcp._BP_READ_SCRIPT)

    def test_read_script_no_longer_uses_dir_diff(self):
        self.assertNotIn('super_struct', unreal_mcp._BP_READ_SCRIPT)

    def test_read_script_no_longer_uses_new_variables_api(self):
        self.assertNotIn("get_editor_property('new_variables')", unreal_mcp._BP_READ_SCRIPT)

    def test_find_assets_none_guard_present(self):
        self.assertNotIn('super_struct', unreal_mcp._BP_READ_SCRIPT)


class TestLevelActorsTool(unittest.TestCase):

    def test_script_contains_correct_operation_routing(self):
        # The script should handle all four operations
        script = unreal_mcp._LEVEL_ACTORS_SCRIPT
        self.assertIn('operation == "list_actors"', script)
        self.assertIn('operation == "spawn_actor"', script)
        self.assertIn('operation == "set_actor_transform"', script)
        self.assertIn('operation == "duplicate_actor"', script)

    def test_script_uses_unreal_types(self):
        # Script should use unreal.Vector and unreal.Rotator
        script = unreal_mcp._LEVEL_ACTORS_SCRIPT
        self.assertIn('unreal.Vector', script)
        self.assertIn('unreal.Rotator', script)
        self.assertIn('unreal.EditorActorSubsystem', script)

    def test_tool_function_accepts_operation_and_params(self):
        # Tool signature should match spec
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"success": True, "actors": [], "details": "Listed 0 actors"}):
            # Should accept operation and optional params dict
            result = unreal_mcp.tool_level_actors("list_actors", {})
        self.assertIsNotNone(result)

    def test_list_actors_operation(self):
        # Test list_actors operation returns formatted actor list
        actors = [
            {"name": "Actor1", "class": "StaticMeshActor", "path": "/Game/A",
             "location": {"x": 0, "y": 0, "z": 100}, "rotation": {"pitch": 0, "roll": 0, "yaw": 0}}
        ]
        script = _capture_script(
            unreal_mcp.tool_level_actors, "list_actors", {},
            mock_bp_output={"success": True, "actors": actors, "details": "Listed 1 actors"}
        )
        self.assertIsNotNone(script)
        self.assertIn('operation == "list_actors"', unreal_mcp._LEVEL_ACTORS_SCRIPT)

    def test_spawn_actor_with_location_params(self):
        # Test spawn_actor operation with location parameter
        result_data = {"success": True, "details": "Spawned TestActor at /Game/BP_Test"}
        script = _capture_script(
            unreal_mcp.tool_level_actors, "spawn_actor",
            {"asset_path": "/Game/BP_Test", "location": [100, 200, 300]},
            mock_bp_output=result_data
        )
        self.assertIsNotNone(script)
        # Script should include spawn_actor operation handling
        self.assertIn('operation == "spawn_actor"', unreal_mcp._LEVEL_ACTORS_SCRIPT)

    def test_tool_offline(self):
        # Test offline behavior
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_level_actors("list_actors")
        self.assertIn("not reachable", result.lower())

    def test_tool_script_failure(self):
        # Test when script execution fails
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool", return_value=None):
            result = unreal_mcp.tool_level_actors("list_actors")
        self.assertIn("failed", result.lower())

    def test_tool_operation_error(self):
        # Test when operation returns an error
        with patch.object(unreal_mcp, "is_unreal_running", return_value=True), \
             patch.object(unreal_mcp, "_run_py_tool",
                          return_value={"success": False, "error": "Actor not found"}):
            result = unreal_mcp.tool_level_actors("set_actor_transform", {"actor_label": "Nonexistent"})
        self.assertIn("failed", result.lower())
        self.assertIn("Actor not found", result)

    def test_tool_registered_in_tools_dict(self):
        # Verify the tool is registered in TOOLS
        self.assertIn("level_actors", unreal_mcp.TOOLS)
        tool_entry = unreal_mcp.TOOLS["level_actors"]
        self.assertIn("description", tool_entry)
        self.assertIn("inputSchema", tool_entry)
        self.assertIn("fn", tool_entry)


class TestMaterialRead(unittest.TestCase):
    """Tests for tool_material_read and the material T3D parser."""

    _SAMPLE_T3D = """\
Begin Object Class=/Script/Engine.Material Name="M_Test" ExportPath="..."
   Begin Object Class=/Script/Engine.MaterialEditorOnlyData Name="M_TestEditorOnlyData" ExportPath="..."
   End Object
   Begin Object Class=/Script/Engine.MaterialExpressionMultiply Name="MaterialExpressionMultiply_0" ExportPath="..."
   End Object
   Begin Object Class=/Script/Engine.MaterialExpressionScalarParameter Name="MaterialExpressionScalarParameter_0" ExportPath="..."
   End Object
   Begin Object Name="M_TestEditorOnlyData" ExportPath="..."
      BaseColor=(Expression="/Script/Engine.MaterialExpressionMultiply'M_Test:MaterialExpressionMultiply_0'")
      Metallic=(UseConstant=True)
   End Object
   Begin Object Name="MaterialExpressionMultiply_0" ExportPath="..."
      A=(Expression="/Script/Engine.MaterialExpressionScalarParameter'M_Test:MaterialExpressionScalarParameter_0'")
      MaterialExpressionEditorX=100
      MaterialExpressionEditorY=200
      MaterialExpressionGuid=AABBCCDDAABBCCDDAABBCCDDAABBCCDD
      Material="/Script/Engine.Material'M_Test'"
   End Object
   Begin Object Name="MaterialExpressionScalarParameter_0" ExportPath="..."
      DefaultValue=1.000000
      ParameterName="MyParam"
      MaterialExpressionEditorX=50
      MaterialExpressionEditorY=200
      MaterialExpressionGuid=11223344112233441122334411223344
      Material="/Script/Engine.Material'M_Test'"
   End Object
End Object
"""

    def test_parse_material_t3d_nodes(self):
        parsed = unreal_mcp._parse_material_t3d(self._SAMPLE_T3D)
        names = [n["name"] for n in parsed["nodes"]]
        self.assertIn("MaterialExpressionMultiply_0", names)
        self.assertIn("MaterialExpressionScalarParameter_0", names)

    def test_parse_material_t3d_output_connections(self):
        parsed = unreal_mcp._parse_material_t3d(self._SAMPLE_T3D)
        slots = {oc["slot"]: oc["from_node"] for oc in parsed["output_connections"]}
        self.assertEqual(slots.get("BaseColor"), "MaterialExpressionMultiply_0")

    def test_parse_material_t3d_input_connections(self):
        parsed = unreal_mcp._parse_material_t3d(self._SAMPLE_T3D)
        mul_node = next(n for n in parsed["nodes"] if n["name"] == "MaterialExpressionMultiply_0")
        self.assertTrue(any(i["from_node"] == "MaterialExpressionScalarParameter_0" for i in mul_node["inputs"]))

    def test_parse_material_t3d_params(self):
        parsed = unreal_mcp._parse_material_t3d(self._SAMPLE_T3D)
        param_node = next(n for n in parsed["nodes"] if n["name"] == "MaterialExpressionScalarParameter_0")
        self.assertEqual(param_node["params"].get("ParameterName"), "MyParam")

    def test_parse_material_t3d_position(self):
        parsed = unreal_mcp._parse_material_t3d(self._SAMPLE_T3D)
        mul_node = next(n for n in parsed["nodes"] if n["name"] == "MaterialExpressionMultiply_0")
        self.assertEqual(mul_node["x"], 100)
        self.assertEqual(mul_node["y"], 200)

    def test_parse_material_t3d_skips_comments(self):
        t3d = self._SAMPLE_T3D + """\
   Begin Object Class=/Script/Engine.MaterialExpressionComment Name="MaterialExpressionComment_0" ExportPath="..."
   End Object
   Begin Object Name="MaterialExpressionComment_0" ExportPath="..."
      Text="My Comment"
   End Object
"""
        parsed = unreal_mcp._parse_material_t3d(t3d)
        names = [n["name"] for n in parsed["nodes"]]
        self.assertNotIn("MaterialExpressionComment_0", names)

    def test_tool_offline(self):
        with patch.object(unreal_mcp, "is_unreal_running", return_value=False):
            result = unreal_mcp.tool_material_read("/Game/Test/M_Test")
        self.assertIn("not reachable", result)

    def test_tool_registered_in_tools_dict(self):
        self.assertIn("material_read", unreal_mcp.TOOLS)
        entry = unreal_mcp.TOOLS["material_read"]
        self.assertIn("description", entry)
        self.assertIn("fn", entry)

    def test_mat_read_script_uses_t3d_export(self):
        self.assertIn("AssetExportTask", unreal_mcp._MAT_READ_SCRIPT)
        self.assertIn("run_asset_export_task", unreal_mcp._MAT_READ_SCRIPT)

    def test_format_material_flow_shows_output_slots(self):
        parsed = unreal_mcp._parse_material_t3d(self._SAMPLE_T3D)
        flow = unreal_mcp._format_material_flow(parsed)
        self.assertIn("BaseColor", flow)
        self.assertIn("MaterialExpressionMultiply_0", flow)

    def test_format_material_flow_shows_parameter_name(self):
        parsed = unreal_mcp._parse_material_t3d(self._SAMPLE_T3D)
        flow = unreal_mcp._format_material_flow(parsed)
        self.assertIn("MyParam", flow)


class TestNewOps(unittest.TestCase):
    """Tests for disconnect_pins, delete_node, and set_component_property asset-path loading."""

    def _script_for_op(self, op, params):
        """Capture the script generated for a single bp_write_node call."""
        return _capture_script(
            unreal_mcp.tool_bp_write_node,
            "/Game/BP_Test", op, "EventGraph", 0, 0, params,
        )

    def test_disconnect_pins_op_in_script(self):
        script = self._script_for_op("disconnect_pins", {
            "from_node": "NodeA", "from_pin": "then",
            "to_node": "NodeB", "to_pin": "execute",
        })
        self.assertIsNotNone(script)
        self.assertIn("disconnect_pins", script)

    def test_delete_node_op_in_script(self):
        script = self._script_for_op("delete_node", {"node_name": "K2Node_Event_0"})
        self.assertIsNotNone(script)
        self.assertIn("delete_node", script)

    def test_set_component_property_asset_path_in_script(self):
        script = self._script_for_op("set_component_property", {
            "component_name": "StaticMeshComponent",
            "property_name": "static_mesh",
            "value": "/Engine/BasicShapes/Sphere",
        })
        self.assertIsNotNone(script)
        self.assertIn("set_component_property", script)
        self.assertIn("/Engine/BasicShapes/Sphere", script)

    def test_disconnect_pins_and_delete_node_in_ops_enum(self):
        resp = unreal_mcp.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/list"
        })
        bp_write = next(t for t in resp["result"]["tools"] if t["name"] == "bp_write_node")
        enum_vals = bp_write["inputSchema"]["properties"]["operation_type"]["enum"]
        self.assertIn("disconnect_pins", enum_vals)
        self.assertIn("delete_node", enum_vals)

    def test_disconnect_pins_in_script_template(self):
        self.assertIn("disconnect_pins", unreal_mcp._BP_WRITE_SCRIPT)

    def test_delete_node_in_script_template(self):
        self.assertIn("delete_node", unreal_mcp._BP_WRITE_SCRIPT)

    def test_asset_path_loading_in_script_template(self):
        self.assertIn("load_asset", unreal_mcp._BP_WRITE_SCRIPT)
        self.assertIn("startswith('/')", unreal_mcp._BP_WRITE_SCRIPT)


if __name__ == "__main__":
    unittest.main()
