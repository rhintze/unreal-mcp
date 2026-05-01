#!/usr/bin/env python3
"""
El Nucleo — Unreal MCP Server  v2.0
Bridges Claude Code and Unreal Editor via the Remote Control API + Unreal Python.

Run: python .claude/unreal_mcp.py
Unreal must be open with a level loaded and Python Script Plugin enabled.
"""

import json
import sys
import urllib.request
import urllib.error
import os
import re
import glob
import datetime

UNREAL_PORT = int(os.environ.get("UNREAL_PORT", "30010"))
BASE_URL = f"http://localhost:{UNREAL_PORT}/remote"

_PROJECT_ROOT = os.environ.get("UNREAL_PROJECT_ROOT") or os.path.join(os.path.expanduser("~"), ".unreal-mcp", "tmp")
_FALLBACK_ROOT = os.path.join(os.path.expanduser("~"), ".unreal-mcp", "tmp")
if _PROJECT_ROOT == _FALLBACK_ROOT:
    sys.stderr.write(
        "WARNING: UNREAL_PROJECT_ROOT not set — bp_inspect, list_assets, get_output_log "
        "will look in ~/.unreal-mcp/tmp/ instead of the project. "
        "Add UNREAL_PROJECT_ROOT to .mcp.json env block.\n"
    )
BP_TEMP_SCRIPT = os.path.join(_PROJECT_ROOT, "Saved", "mcp_temp_script.py")
BP_TEMP_OUTPUT = os.path.join(_PROJECT_ROOT, "Saved", "mcp_bp_output.json")
BP_TEMP_OUTPUT_FWD = BP_TEMP_OUTPUT.replace("\\", "/")


# ── Remote Control helpers ──────────────────────────────────────────────────

def rc_get(endpoint: str) -> dict | None:
    try:
        url = f"{BASE_URL}/{endpoint}"
        req = urllib.request.Request(url, method="GET")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read())
    except Exception:
        return None


def rc_post(endpoint: str, body: dict, timeout: int = 3) -> dict | None:
    try:
        url = f"{BASE_URL}/{endpoint}"
        data = json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method="PUT")
        req.add_header("Content-Type", "application/json")
        req.add_header("Content-Length", str(len(data)))  # required by Unreal RC API
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def execute_unreal_python(script: str, timeout: int = 20) -> dict | None:
    """Write script to disk and execute it inside Unreal's Python interpreter."""
    os.makedirs(os.path.dirname(BP_TEMP_SCRIPT), exist_ok=True)
    with open(BP_TEMP_SCRIPT, "w", encoding="utf-8") as f:
        f.write(script)
    script_fwd = BP_TEMP_SCRIPT.replace("\\", "/")
    inline = f"exec(compile(open(r'{script_fwd}').read(), r'{script_fwd}', 'exec'))"
    return rc_post("object/call", {
        "objectPath": "/Script/PythonScriptPlugin.Default__PythonScriptLibrary",
        "functionName": "ExecutePythonCommand",
        "parameters": {"PythonCommand": inline}
    }, timeout=timeout)


def read_bp_output() -> dict | None:
    try:
        with open(BP_TEMP_OUTPUT, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def is_unreal_running() -> bool:
    return rc_get("info") is not None


def _run_py_tool(script: str, timeout: int = 20) -> dict | None:
    """Execute a Unreal Python script and return the JSON output file contents."""
    if os.path.exists(BP_TEMP_OUTPUT):
        try:
            os.remove(BP_TEMP_OUTPUT)
        except Exception:
            pass
    rc_result = execute_unreal_python(script, timeout=timeout)
    if rc_result is None:
        return None
    output = read_bp_output()
    if output is None:
        return {
            "success": False,
            "error": "Script did not produce output — likely crashed before json.dump. Check get_output_log for traceback.",
            "details": None
        }
    return output


# ── Simple tools ────────────────────────────────────────────────────────────

def tool_unreal_status() -> str:
    if not is_unreal_running():
        return (
            "Unreal Editor is not running or Remote Control API is not enabled.\n"
            "Check: Edit → Plugins → Remote Control API → enable → restart editor."
        )
    info = rc_get("info")
    return f"Unreal Editor is running.\nRemote Control API: active on port {UNREAL_PORT}\n{json.dumps(info, indent=2)}"


def tool_get_output_log(max_lines: int = 500) -> str:
    log_dir = os.path.join(_PROJECT_ROOT, "Saved", "Logs")
    if not os.path.exists(log_dir):
        return "Log directory not found."
    log_files = sorted(
        [f for f in os.listdir(log_dir) if f.endswith(".log")],
        key=lambda f: os.path.getmtime(os.path.join(log_dir, f)),
        reverse=True
    )
    if not log_files:
        return "No log files found."
    log_path = os.path.join(log_dir, log_files[0])
    errors, warnings = [], []
    with open(log_path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    recent = lines[-max_lines:]
    for i, line in enumerate(recent):
        stripped = line.strip()
        if "Error:" in line or "error:" in line.lower():
            # Include one line of context after each error
            ctx = [stripped]
            if i + 1 < len(recent):
                ctx.append("  " + recent[i + 1].strip())
            errors.append("\n".join(ctx))
        elif "Warning:" in line or "warning:" in line.lower():
            warnings.append(stripped)
    result = f"Log: {log_files[0]}\n\n"
    if errors:
        result += f"ERRORS ({len(errors)}):\n" + "\n\n".join(errors[-max_lines:]) + "\n\n"
    if warnings:
        result += f"WARNINGS ({len(warnings)}):\n" + "\n".join(warnings[-max_lines:]) + "\n\n"
    if not errors and not warnings:
        result += "No errors or warnings in recent log."
    return result


# ── Remote-Control-based tools ──────────────────────────────────────────────

def tool_get_object_properties(object_path: str) -> str:
    if not is_unreal_running():
        return "Unreal Editor not reachable."
    result = rc_post("object/describe", {"objectPath": object_path})
    if not result:
        return f"Could not find object: {object_path}"
    return json.dumps(result, indent=2)


def tool_set_property(object_path: str, property_name: str, value) -> str:
    if not is_unreal_running():
        return "Unreal Editor not reachable."
    result = rc_post("object/property", {
        "objectPath": object_path,
        "propertyName": property_name,
        "propertyValue": {property_name: value}
    })
    if not result:
        return f"Failed to set {property_name} on {object_path}"
    return f"Set {property_name} = {value} on {object_path}"


# ── Unreal-Python-based tools ────────────────────────────────────────────────

_GET_SELECTED_SCRIPT = """\
import unreal, json

OUTPUT = r"{output}"
result = {{"actors": [], "count": 0, "errors": []}}

try:
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    selected = subsystem.get_selected_level_actors()
    for actor in selected:
        try:
            loc = actor.get_actor_location()
            info = {{
                "name": actor.get_name(),
                "label": actor.get_actor_label(),
                "class": actor.get_class().get_name(),
                "path": actor.get_path_name(),
                "location": {{"x": round(loc.x, 1), "y": round(loc.y, 1), "z": round(loc.z, 1)}},
                "components": []
            }}
            for comp in actor.get_components_by_class(unreal.ActorComponent):
                info["components"].append({{"name": comp.get_name(), "class": comp.get_class().get_name()}})
            info["components"] = info["components"][:15]
            result["actors"].append(info)
        except Exception as ae:
            result["errors"].append("actor: " + str(ae))
    result["count"] = len(result["actors"])
except Exception as e:
    result["errors"].append(str(e))

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2, default=str)
unreal.log("MCP_SELECTED: done")
"""


def tool_get_selected_actors() -> str:
    if not is_unreal_running():
        return "Unreal Editor not reachable."

    data = _run_py_tool(_GET_SELECTED_SCRIPT.format(output=BP_TEMP_OUTPUT_FWD))
    if data is None:
        return "Script failed — is Python Script Plugin enabled?"
    if not data.get("actors"):
        errs = data.get("errors", [])
        msg = "No actors selected." if not errs else "No actors selected. Errors: " + "; ".join(errs)
        return msg
    return json.dumps(data, indent=2)


BP_TEMP_PARAMS = os.path.join(_PROJECT_ROOT, "Saved", "mcp_temp_params.json")
BP_TEMP_PARAMS_FWD = BP_TEMP_PARAMS.replace("\\", "/")

_RUN_CONSOLE_SCRIPT = """\
import unreal, json

OUTPUT = r"{output}"
PARAMS = r"{params}"

with open(PARAMS, "r", encoding="utf-8") as _f:
    cmd = json.load(_f)["command"]

result = {{"command": cmd, "success": False, "error": None}}

try:
    subsystem = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    world = subsystem.get_editor_world()
    unreal.SystemLibrary.execute_console_command(world, cmd)
    result["success"] = True
    unreal.log("MCP_CONSOLE: " + cmd)
except Exception as e:
    result["error"] = str(e)
    unreal.log_error("MCP_CONSOLE error: " + str(e))

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2)
"""


def tool_run_console_command(command: str) -> str:
    if not is_unreal_running():
        return "Unreal Editor not reachable."

    os.makedirs(os.path.dirname(BP_TEMP_PARAMS), exist_ok=True)
    with open(BP_TEMP_PARAMS, "w", encoding="utf-8") as f:
        json.dump({"command": command}, f)
    data = _run_py_tool(_RUN_CONSOLE_SCRIPT.format(output=BP_TEMP_OUTPUT_FWD, params=BP_TEMP_PARAMS_FWD))
    if data is None:
        return f"Script failed — is Python Script Plugin enabled? Command was: {command}"
    if data.get("success"):
        return f"Executed: {command}"
    return f"Failed: {data.get('error', 'unknown')}\nCommand: {command}"


# ── Asset listing ────────────────────────────────────────────────────────────

# Maps content-browser path prefixes to disk paths relative to project root
_CONTENT_PATH_MAP = {
    "Game": "Content",
    "HariCore": "Plugins/GameFeatures/HariCore/Content",
    "ShooterCore": "Plugins/GameFeatures/ShooterCore/Content",
    "LyraExampleContent": "Plugins/GameFeatures/LyraExampleContent/Content",
    "ShooterMaps": "Plugins/GameFeatures/ShooterMaps/Content",
    "TopDownArena": "Plugins/GameFeatures/TopDownArena/Content",
}


def tool_list_assets(path: str = "Game", keyword: str = "") -> str:
    """List assets under a content path. path can be 'HariCore', 'Game', 'ShooterCore', etc.
    Optionally filter by keyword substring."""
    parts = path.lstrip("/").split("/", 1)
    prefix = parts[0]
    subfolder = parts[1] if len(parts) > 1 else ""

    if prefix in _CONTENT_PATH_MAP:
        base = os.path.join(_PROJECT_ROOT, _CONTENT_PATH_MAP[prefix])
    else:
        # Try as a GameFeature plugin name
        base = os.path.join(_PROJECT_ROOT, "Plugins", "GameFeatures", prefix, "Content")

    target = os.path.join(base, subfolder.replace("/", os.sep)) if subfolder else base

    if not os.path.exists(target):
        known = ", ".join(_CONTENT_PATH_MAP.keys())
        return f"Directory not found: {target}\nKnown prefixes: {known}"

    results = []
    for root, dirs, files in os.walk(target):
        rel_root = os.path.relpath(root, base)
        for fname in sorted(files):
            if not (fname.endswith(".uasset") or fname.endswith(".umap")):
                continue
            if keyword and keyword.lower() not in fname.lower():
                continue
            size_kb = os.path.getsize(os.path.join(root, fname)) // 1024
            stem = os.path.splitext(fname)[0]
            cb_path = f"/{prefix}/{rel_root.replace(os.sep, '/')}/{stem}" if rel_root != "." else f"/{prefix}/{stem}"
            results.append(f"{cb_path}  ({size_kb} KB)")

    if not results:
        return f"No assets found under '{path}'" + (f" matching '{keyword}'" if keyword else "")
    header = f"Assets under '/{prefix}'" + (f" matching '{keyword}'" if keyword else "") + f" — {len(results)} found\n"
    return header + "\n".join(results)


def tool_scan_blueprints_for_class(class_name: str) -> str:
    """Find all assets referencing a class. Uses AssetRegistry if Unreal is running,
    binary scan as fallback."""
    if is_unreal_running():
        return _scan_via_asset_registry(class_name)
    return _scan_via_binary(class_name)


_SCAN_REGISTRY_SCRIPT = """\
import unreal, json

OUTPUT = r"{output}"
search = {class_name}

result = {{"class_name": search, "matching_assets": [], "referencers": [], "errors": []}}

try:
    ar = unreal.AssetRegistryHelpers.get_asset_registry()

    # Find Blueprint assets whose name contains the search term
    # ARFilter attributes are not settable on instances in UE5.5 — filter in Python instead
    all_assets = ar.get_assets(unreal.ARFilter()) or []
    all_assets = [a for a in all_assets
                  if any(c in str(getattr(a, 'asset_class', '') or getattr(a, 'asset_class_path', ''))
                         for c in ("Blueprint", "BlueprintGeneratedClass"))]

    pkg_paths = []
    for ad in all_assets:
        if search.lower() in str(ad.asset_name).lower():
            obj_path = str(ad.object_path)
            result["matching_assets"].append(obj_path)
            pkg = obj_path.split(".")[0] if "." in obj_path else obj_path
            pkg_paths.append(pkg)

    # Gather all referencers
    opts = unreal.AssetRegistryDependencyOptions()
    opts.include_hard_package_references = True
    opts.include_soft_package_references = True
    opts.include_searchable_names = False
    opts.include_soft_management_references = False
    opts.include_hard_management_references = False

    refs_set = set()
    for pkg in pkg_paths:
        for r in ar.get_referencers(pkg, opts):
            refs_set.add(str(r))

    result["referencers"] = sorted(refs_set)

except Exception as e:
    result["errors"].append(str(e))

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2, default=str)
unreal.log("MCP_SCAN: done")
"""


def _scan_via_asset_registry(class_name: str) -> str:

    data = _run_py_tool(_SCAN_REGISTRY_SCRIPT.format(output=BP_TEMP_OUTPUT_FWD, class_name=json.dumps(class_name)))
    if data is None:
        return f"AssetRegistry scan failed — falling back to binary.\n" + _scan_via_binary(class_name)
    lines = [f"AssetRegistry scan for '{class_name}'"]
    if data.get("matching_assets"):
        lines.append(f"\nMatching assets ({len(data['matching_assets'])}):")
        for a in data["matching_assets"]:
            lines.append(f"  {a}")
    if data.get("referencers"):
        lines.append(f"\nReferenced by ({len(data['referencers'])}):")
        for r in data["referencers"]:
            lines.append(f"  {r}")
    if not data.get("matching_assets") and not data.get("referencers"):
        lines.append(f"\nNo assets found matching '{class_name}'.")
    if data.get("errors"):
        lines.append("\nErrors: " + "; ".join(data["errors"]))
    return "\n".join(lines)


def _scan_via_binary(class_name: str) -> str:
    """Binary fallback — scans all HariCore .uasset files for the class name string."""
    haricore_dir = os.path.join(_PROJECT_ROOT, "Plugins", "GameFeatures", "HariCore", "Content")
    if not os.path.exists(haricore_dir):
        return f"HariCore content not found at: {haricore_dir}"
    matches = []
    for root, dirs, files in os.walk(haricore_dir):
        for fname in files:
            if not (fname.endswith(".uasset") or fname.endswith(".umap")):
                continue
            fpath = os.path.join(root, fname)
            try:
                with open(fpath, "rb") as f:
                    if class_name.encode() in f.read():
                        matches.append(os.path.relpath(fpath, haricore_dir))
            except Exception:
                pass
    if matches:
        return f"Binary scan — assets referencing '{class_name}':\n" + "\n".join(matches)
    return f"Binary scan — no assets found referencing '{class_name}' in HariCore."


# ── Blueprint binary parsing helpers ────────────────────────────────────────
# These parse .uasset files directly without requiring Unreal to be running.
# Ported from NUCLEO_KB/Scripts/bp_inventory.py

_BP_NON_FUNC = {
    'ExecuteUbergraph', 'Default', 'GEN_VARIABLE', 'Blueprint',
    'EdGraph', 'EdGraphSchema_K2', 'Function', 'Interact', 'Interaction',
    'InteractionName', 'InteractionDistanceOverride',
}

_BP_VAR_SKIP_PREFIXES = (
    '/', 'Called', 'Event', 'An ', 'The ', 'A second', 'A ', 'Waits',
    'Adds', 'Retrieves', 'Triggering', 'Tag ', 'Optional', 'Polymorphic',
    'Set ', 'Does ', 'Quick', 'Wait ', 'Grant ', 'Remove ', 'Toggle ',
    'Switch', 'Array', 'Dimension', 'BPTYPE', 'ENode', 'ETrigger',
    'COND_', 'Engine.', 'Script.', 'Output', 'Input', '0, ', 'Tags that',
)

_BP_NOISE_SUBSTRINGS = (
    'blueprint', 'Blueprint', 'Property', 'Callstack',
    'ExperienceReady', 'GameplayEvent', '::', '__Delegate',
)


def _bp_find_asset_file(asset_path: str) -> str | None:
    """Convert a content-browser path to a filesystem .uasset path.
    Returns the most recently modified version (main or autosave)."""
    path = asset_path.lstrip("/")
    if "." in path:
        path = path.split(".")[0]
    parts = path.split("/", 1)
    prefix = parts[0]
    rest = parts[1] if len(parts) > 1 else ""

    if prefix in _CONTENT_PATH_MAP:
        content_dir = os.path.join(_PROJECT_ROOT, _CONTENT_PATH_MAP[prefix])
    else:
        content_dir = os.path.join(_PROJECT_ROOT, "Plugins", "GameFeatures", prefix, "Content")

    asset_name = os.path.basename(rest) if rest else prefix
    subdir = os.path.dirname(rest) if rest else ""

    candidates = []
    if subdir:
        main_path = os.path.join(content_dir, subdir.replace("/", os.sep), asset_name + ".uasset")
    else:
        main_path = os.path.join(content_dir, asset_name + ".uasset")
    if os.path.exists(main_path):
        candidates.append(main_path)

    autosave_dir = os.path.join(_PROJECT_ROOT, "Saved", "Autosaves", prefix)
    for p in glob.glob(os.path.join(autosave_dir, "**", f"{asset_name}_Auto*.uasset"), recursive=True):
        candidates.append(p)

    if not candidates:
        for p in glob.glob(os.path.join(content_dir, "**", f"{asset_name}.uasset"), recursive=True):
            candidates.append(p)

    if not candidates:
        return None
    return sorted(candidates, key=os.path.getmtime, reverse=True)[0]


def _bp_extract_strings(data: bytes) -> list:
    """All readable ASCII FString values with their offsets."""
    results = []
    i = 0
    while i < len(data) - 8:
        length = int.from_bytes(data[i:i+4], 'little', signed=True)
        if 2 < length < 300:
            end = i + 4 + length
            if end <= len(data):
                c = data[i+4:end]
                if c and c[-1] == 0:
                    t = c[:-1]
                    if all(32 <= b < 127 for b in t):
                        results.append((i, t.decode('ascii')))
        i += 1
    return results


def _bp_grep_tokens(data: bytes, pattern: str, exclude: str = None) -> list:
    """Return sorted unique tokens matching regex pattern."""
    tokens = set()
    for tok in re.findall(rb'[A-Za-z_][A-Za-z0-9_]*', data):
        try:
            s = tok.decode('ascii')
            if re.search(pattern, s):
                if exclude is None or not re.search(exclude, s):
                    tokens.add(s)
        except Exception:
            pass
    return sorted(tokens)


def _bp_section_functions(data: bytes) -> list:
    found = _bp_grep_tokens(
        data,
        r'^(Update|Set|Get|Apply|Clear|On|Begin|End|Receive|Execute|Initialize|'
        r'Activate|Deactivate|Grant|Equip|Unequip|Add|Remove|Trigger|Wait|'
        r'Reequip|ClearInv|WaitFor|Toggle|Death|Jog|Crouch|Reset|Pickup|Drop|'
        r'Interact|Focus|Sonar|Spawn|Kill|Damage|Heal|Open|Close|Lock|Unlock)',
        exclude=r'^(SetVisibility|SetTimer|SetActive|GetWorld|GetController|'
                r'GetOwner|GetActorLocation|GetForwardVector|GetPlayerViewPoint|'
                r'GetAllItems|GetSlots|GetActiveSlot|GetComponentByClass|'
                r'SetActiveSlot|SetUnequipWeapon|SetFocusState$)',
    )
    fe_names = set()
    idx = 0
    while True:
        idx = data.find(b'K2Node_FunctionEntry', idx)
        if idx == -1:
            break
        window = data[max(0, idx - 400):idx]
        strs = _bp_extract_strings(window)
        for _, s in reversed(strs):
            if (s
                    and ' ' not in s
                    and len(s) > 3
                    and s[0].isupper()
                    and not s.startswith('K2Node')
                    and not s.startswith('Call')
                    and not s.startswith('ENode')
                    and not s.startswith('ETrigger')
                    and not s.startswith('/Script')
                    and not any(n in s for n in ('Ubergraph', 'GEN_VARIABLE', 'Blueprint'))):
                fe_names.add(s)
                break
        idx += 1
    all_funcs = (set(found) | fe_names) - _BP_NON_FUNC
    # Filter UE-internal generated names
    all_funcs = {f for f in all_funcs
                 if 'GEN_VARIABLE' not in f
                 and not f.startswith('ExecuteUbergraph')
                 and len(f) > 2}
    return sorted(all_funcs)


def _bp_section_variables(data: bytes) -> tuple:
    raw_tokens = _bp_grep_tokens(
        data, r'^[A-Z][a-z][A-Za-z]{3,35}$',
        exclude=r'^(Blueprint|K2Node|CallFunc|ENode|ETrigger|'
                r'Default|Target|Return|Output|Input|Event|'
                r'Exec|Object|Actor|Component|Class|Graph|'
                r'GameplayAbility|Gameplay|Lyra|Hari|NPC|Bot|'
                r'Timer|Handle|Delegate|Signature|Struct|'
                r'Interface|Property|Function|Variable|Node|'
                r'Standard|Commutative|Associative|Promotable|'
                r'Dynamic|Enhanced|Physics|Skeletal|Skinned|'
                r'Animation|Cosmetic|Pawn|Controller|Player|'
                r'World|Level|Asset|Package|Object|Actor|Scene|'
                r'Spring|Arrow|Box|Cylinder|Sphere|Mesh|'
                r'Weapon|Inventory|Quickbar|Ability|Slot|'
                r'Proxy|Factory|Metadata|Namespace|Guid|'
                r'Category|Description|DisplayName|Tooltip|'
                r'Condition|Instigator|Magnitude|Payload|'
                r'Context|Polymorphic|Optional|Priority)')
    strings = _bp_extract_strings(data)
    str_values = [s for _, s in strings]
    confirmed_pairs = {}
    for i, s in enumerate(str_values):
        if (' ' in s
                and not any(s.startswith(p) for p in _BP_VAR_SKIP_PREFIXES)
                and not any(sub in s for sub in _BP_NOISE_SUBSTRINGS)
                and len(s) < 40):
            if i > 0:
                prev = str_values[i-1]
                if (prev and ' ' not in prev and 3 < len(prev) < 40
                        and prev[0].isupper()
                        and not prev.startswith('K2Node')
                        and not prev.startswith('Call')
                        and not any(n in prev for n in ('GEN_VAR', 'Ubergraph'))):
                    confirmed_pairs[prev] = s
    return confirmed_pairs, raw_tokens


def _bp_section_variable_defaults(data: bytes) -> tuple:
    strings = _bp_extract_strings(data)
    pairs, _ = _bp_section_variables(data)
    display_labels = set(pairs.values())
    LABEL_NOISE = {
        'Construction Script', 'Event Graph', 'Execute Ubergraph',
        'Can be called', 'Get world context', 'Returns',
    }
    for _, s in strings:
        if (3 < len(s) < 35 and ' ' in s
                and s not in LABEL_NOISE
                and not s.startswith('/')
                and not any(ch in s for ch in (':', ';', '(', ')'))):
            display_labels.add(s)
    ZERO_VALS = {'0.0', '0', '0.000000', '0.00', '(R=0,P=0,Y=0)',
                 '(X=0,Y=0,Z=0)', 'false', 'None'}
    NUMERIC_HINTS = ('Angle', 'Duration', 'Speed', 'Range', 'Distance',
                     'Scale', 'Radius', 'Force', 'Weight', 'Height',
                     'Width', 'Depth', 'Time', 'Delay', 'Rate', 'Sign',
                     'Count', 'Amount', 'Offset', 'Factor', 'Multiplier')

    def is_value(s):
        return (re.match(r'^-?\d+(\.\d+)?$', s)
                or re.match(r'^\(.*=.*\)$', s)
                or s in ('true', 'false'))

    confirmed = {}
    unset_labels = []
    for i, (off, s) in enumerate(strings):
        if s not in display_labels:
            continue
        found_val = None
        for j in range(i + 1, min(i + 8, len(strings))):
            _, candidate = strings[j]
            if candidate in display_labels:
                break
            if is_value(candidate):
                found_val = candidate
                break
        if found_val is not None:
            if found_val not in ZERO_VALS:
                confirmed[s] = found_val
        else:
            if any(h in s for h in NUMERIC_HINTS):
                unset_labels.append(s)
    return confirmed, sorted(set(unset_labels))


def _bp_section_pin_defaults(data: bytes) -> list:
    strings = _bp_extract_strings(data)
    results = []
    seen = set()
    skip_vals = {'', 'None', 'true', 'false', '0', '1', '()', '{}'}
    for i, (off, s) in enumerate(strings):
        if not (s.startswith('CallFunc_') or s.startswith('K2Node_')):
            continue
        for j in range(i + 1, min(i + 4, len(strings))):
            _, candidate = strings[j]
            if (candidate in skip_vals
                    or candidate.startswith('CallFunc_')
                    or candidate.startswith('K2Node_')
                    or candidate.startswith('/Script')
                    or candidate.startswith('/HariCore')
                    or candidate.startswith('K2Node')
                    or len(candidate) > 80):
                continue
            looks_like_value = (
                re.match(r'^-?\d+(\.\d+)?$', candidate)
                or re.match(r'^\(.*\)$', candidate)
                or (len(candidate) < 40 and ' ' not in candidate
                    and any(c.isdigit() for c in candidate))
            )
            if looks_like_value and candidate not in seen:
                pin_ref = s.split('_', 2)[-1] if s.startswith('CallFunc_') else s
                results.append((pin_ref, candidate))
                seen.add(candidate)
            break
    return results


def _bp_section_string_literals(strings: list) -> list:
    skip_pfx = (
        '/', 'Called', 'Event', 'An ', 'The ', 'A second', 'A ', 'Waits',
        'Adds', 'Retrieves', 'Triggering', 'Tag ', 'Optional', 'Polymorphic',
        'BPTYPE', 'ENode', 'ETrigger', 'COND_', 'Engine.', 'Script.',
        'Set ', 'Does ', 'Remove ', 'Toggle ', 'Wait ', 'Grant ',
    )
    skip_sub = (
        'blueprint', 'Blueprint', 'Property', 'Node', 'Callstack',
        'ExperienceReady', 'GameplayEvent', '::', '__Delegate', 'Category',
        'Tooltip', 'DisplayName', 'MetaData', 'Comment',
    )
    seen = set()
    results = []
    for _, s in strings:
        if (len(s) > 5
                and ' ' in s
                and s not in seen
                and not any(s.startswith(p) for p in skip_pfx)
                and not any(sub in s for sub in skip_sub)
                and not s[0].isdigit()
                and not re.match(r'^[\d\.,\s]+$', s)):
            seen.add(s)
            results.append(s)
    return results


# ── Blueprint inspection tools ───────────────────────────────────────────────

def _detect_ai_asset_class(fpath: str, raw: bytes) -> str | None:
    """Identify BehaviorTree / BlackboardData assets from the .uasset file.
    Returns 'BehaviorTree', 'BlackboardData', or None."""
    name = os.path.basename(fpath)
    has_bt_module = b'/Script/AIModule' in raw
    bt_fingerprints = (b'BTComposite', b'BTDecorator', b'BTService', b'BTTask')
    if name.startswith('BT_') and has_bt_module and any(fp in raw for fp in bt_fingerprints):
        return 'BehaviorTree'
    if name.startswith('BB_') and has_bt_module and b'BlackboardKeyType_' in raw:
        return 'BlackboardData'
    if has_bt_module and any(fp in raw for fp in bt_fingerprints) and not name.startswith('BB_'):
        return 'BehaviorTree'
    if has_bt_module and b'BlackboardKeyType_' in raw and not any(fp in raw for fp in bt_fingerprints):
        return 'BlackboardData'
    return None


def tool_bp_inspect(asset_path: str) -> str:
    """Binary-parse a Blueprint .uasset — works offline, no Unreal Python API needed."""
    fpath = _bp_find_asset_file(asset_path)
    if not fpath:
        return (
            f"Asset file not found for: {asset_path}\n"
            f"Expected under HariCore content or autosaves.\n"
            f"Tip: use list_assets to verify the path."
        )

    raw = open(fpath, 'rb').read()
    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(fpath))

    # Early-exit on BT / BB — string dump on those mixes auto-generated
    # decorator labels with real names and has caused fabricated diagnoses.
    ai_class = _detect_ai_asset_class(fpath, raw)
    if ai_class:
        tool = 'bt_inspect' if ai_class == 'BehaviorTree' else 'bb_inspect'
        return (
            f"Asset:    {asset_path}\n"
            f"Class:    {ai_class}\n"
            f"Modified: {mtime}\n\n"
            f"bp_inspect intentionally skipped on {ai_class} assets. "
            f"Use {tool} (preferred) or a screenshot."
        )

    strings = _bp_extract_strings(raw)

    lines = []
    lines.append(f"Blueprint: {os.path.basename(fpath).replace('.uasset', '')}")
    lines.append(f"Asset:     {asset_path}")
    lines.append(f"Modified:  {mtime}")

    # Functions
    funcs = _bp_section_functions(raw)
    lines.append(f"\nFunctions / Graphs ({len(funcs)}):")
    for f in funcs:
        lines.append(f"  {f}()")
    if not funcs:
        lines.append("  (none detected)")

    # Variables
    pairs, tokens = _bp_section_variables(raw)
    var_confirmed, var_unset = _bp_section_variable_defaults(raw)
    lines.append(f"\nVariables ({len(pairs)}):")
    for code, label in sorted(pairs.items(), key=lambda x: x[1]):
        default_str = ""
        if label in var_confirmed:
            default_str = f"  = {var_confirmed[label]}"
        elif label in var_unset:
            default_str = "  (default not seen by binary heuristic)"
        lines.append(f"  {code:<32} '{label}'{default_str}")
    extra = [t for t in tokens if t not in pairs and t not in funcs]
    if extra:
        lines.append("  Also present (PascalCase tokens, may include vars):")
        for t in extra[:20]:
            lines.append(f"    {t}")
    if var_unset:
        # Heuristic only sees FBPVariableDescription defaults; CDO-stored
        # defaults are invisible to this parser. False positives confirmed
        # 2026-04-27 — do NOT phrase as a verdict.
        lines.append(f"\n  [i] Numeric vars whose defaults the binary heuristic could not detect:")
        for label in var_unset:
            lines.append(f"       '{label}'")
        lines.append("       ^ NOT a verdict that the value is 0. CDO-stored defaults are invisible to this parser.")
        # Resolve CDO path so the user/agent can copy-paste it into get_object_properties.
        try:
            _bp_short = asset_path.rsplit("/", 1)[-1]
            lines.append(f"       Verify via get_object_properties on {asset_path}.Default__{_bp_short}_C")
        except Exception:
            lines.append("       Verify via get_object_properties on <asset_path>.Default__<BP_name>_C")

    # Interfaces
    ifaces = _bp_grep_tokens(raw, r'^BPI_')
    if ifaces:
        lines.append(f"\nInterfaces:")
        for i in ifaces:
            lines.append(f"  {i}")

    # Node types
    nodes = _bp_grep_tokens(raw, r'^K2Node_')
    if nodes:
        lines.append(f"\nNode Types ({len(nodes)}):")
        for n in nodes:
            lines.append(f"  {n}")

    # Key function calls
    calls = _bp_grep_tokens(
        raw,
        r'^(SetFocusState|ApplyFocusState|UpdateFocusFeedback|'
        r'K2_SetTimerDelegate|K2_ClearAndInvalidateTimerHandle|'
        r'SphereTraceSingle|LineTraceSingle|'
        r'SendGameplayEventToActor|TriggerAbilityFromGameplayEvent|'
        r'DoesImplementInterface|GatherInteractionOptions|'
        r'SetVisibility|PrintString|IsValid|'
        r'BreakHitResult|GetActorLocation|GetForwardVector|'
        r'GetPlayerViewPoint|GetController)',
    )
    if calls:
        lines.append(f"\nKey Function Calls:")
        for c in calls:
            lines.append(f"  {c}()")

    # String literals
    literals = _bp_section_string_literals(strings)
    if literals:
        lines.append(f"\nString Literals (PrintString content / comments):")
        for s in literals:
            lines.append(f'  "{s}"')

    # Pin defaults
    pin_defaults = _bp_section_pin_defaults(raw)
    if pin_defaults:
        lines.append(f"\nPin Default Values (hardcoded on unconnected pins):")
        for pin_ref, val in pin_defaults[:30]:
            lines.append(f"  {pin_ref:<45} = {val}")

    # Asset refs
    asset_refs = [(off, s) for off, s in strings
                  if s.startswith(('/Game/', '/HariCore', '/ShooterCore', '/LyraExampleContent',
                                   '/ShooterMaps', '/TopDownArena'))]
    if asset_refs:
        lines.append(f"\nAsset References:")
        seen = set()
        for _, s in asset_refs:
            if s not in seen:
                seen.add(s)
                lines.append(f"  {s}")

    lines.append("\nExecution Order / Wiring: REQUIRES SCREENSHOT.")
    lines.append("  Ask Ricardo: 'Screenshot the [FunctionName] graph in [BlueprintName]'")

    return "\n".join(lines)


# ── BehaviorTree / Blackboard inspection ──────────────────────────────────────

_BT_NODE_PREFIXES = ('BTComposite_', 'BTDecorator_', 'BTService_', 'BTTask_')

_BT_DIAG_PROPS = (
    'ObserverAborts', 'FlowAbortMode',
    'FlowAbortsSelf', 'FlowAbortsLowerPriority',
    'bInverseCondition', 'bNotifyBecomeRelevant', 'bNotifyCeaseRelevant',
    'bNotifyTick', 'bNotifyOnSearch',
    'NotifyObserver',
    'Interval', 'RandomDeviation',
    'BlackboardKey', 'EnumName', 'EnumValue',
    'KeySelector', 'BasisKey',
    'NodeName', 'AcceptableRadius',
    'TargetActor', 'TargetLocation',
    'EQSQueryTemplate', 'RunMode',
)

_BT_ENUM_VALUES = (
    'OnResultChange', 'OnValueChange',
    'EBTFlowAbortMode::None', 'EBTFlowAbortMode::LowerPriority',
    'EBTFlowAbortMode::Self', 'EBTFlowAbortMode::Both',
    'LowerPriority',
    'Both', 'Self',
)


def _bt_extract_node_classes(raw: bytes) -> list:
    pattern = (
        r'^(BTComposite_[A-Za-z0-9_]+'
        r'|BTDecorator_[A-Za-z0-9_]+'
        r'|BTService_[A-Za-z0-9_]+'
        r'|BTTask_[A-Za-z0-9_]+)$'
    )
    return _bp_grep_tokens(raw, pattern)


def _bt_extract_diag_props_present(raw: bytes) -> list:
    return [p for p in _BT_DIAG_PROPS if p.encode() in raw]


def _bt_extract_enum_values_present(raw: bytes) -> list:
    return [v for v in _BT_ENUM_VALUES if v.encode() in raw]


def _bt_extract_blackboard_keys_referenced(raw: bytes, bb_keys: set | None = None) -> list:
    strings = [s for _, s in _bp_extract_strings(raw)]
    if bb_keys:
        return sorted(k for k in bb_keys if k in strings)
    candidates = set()
    for s in strings:
        if (3 < len(s) < 40 and ' ' not in s and s[0].isupper()
                and not s.startswith(_BT_NODE_PREFIXES)
                and not s.startswith(('K2Node', 'CallFunc', 'BB_', 'BT_', 'BP_', '/'))
                and re.match(r'^[A-Z][A-Za-z0-9_]+$', s)):
            candidates.add(s)
    return sorted(candidates)


def _bt_extract_asset_refs(raw: bytes) -> list:
    strings = _bp_extract_strings(raw)
    return sorted({s for _, s in strings
                   if s.startswith('/') and '/' in s[1:]
                   and not s.startswith(('/Script/', '/Engine/'))})


def _bt_pair_props_with_values(raw: bytes) -> list:
    strings = _bp_extract_strings(raw)
    enum_set = set(_BT_ENUM_VALUES)
    prop_set = set(_BT_DIAG_PROPS)
    pairs = []
    for i, (_, s) in enumerate(strings):
        if s not in prop_set:
            continue
        for j in range(i + 1, min(i + 6, len(strings))):
            _, candidate = strings[j]
            if candidate in prop_set:
                break
            if candidate in enum_set:
                pairs.append((s, candidate)); break
            if re.match(r'^-?\d+(\.\d+)?$', candidate):
                pairs.append((s, candidate)); break
            if candidate in ('true', 'false', 'True', 'False'):
                pairs.append((s, candidate)); break
    return pairs


def tool_bt_inspect(asset_path: str) -> str:
    """Offline binary inventory of a BehaviorTree .uasset."""
    fpath = _bp_find_asset_file(asset_path)
    if not fpath:
        return f"Asset file not found for: {asset_path}\nTip: use list_assets to verify the path."
    raw = open(fpath, 'rb').read()
    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(fpath))
    detected = _detect_ai_asset_class(fpath, raw)
    if detected != 'BehaviorTree':
        return (
            f"Asset {asset_path} does not look like a BehaviorTree "
            f"(detected: {detected or 'Blueprint/other'}). Use bp_inspect or bb_inspect."
        )

    nodes = _bt_extract_node_classes(raw)
    diag_props = _bt_extract_diag_props_present(raw)
    enum_vals = _bt_extract_enum_values_present(raw)
    pairs = _bt_pair_props_with_values(raw)
    refs = _bt_extract_asset_refs(raw)

    bb_path = next((r for r in refs if '/BB_' in r or r.endswith('BlackboardData')), None)
    bb_keys: set | None = None
    if bb_path:
        bb_fpath = _bp_find_asset_file(bb_path)
        if bb_fpath and os.path.exists(bb_fpath):
            try:
                bb_raw = open(bb_fpath, 'rb').read()
                if _detect_ai_asset_class(bb_fpath, bb_raw) == 'BlackboardData':
                    bb_keys = set(_bb_extract_keys(bb_raw))
            except Exception:
                pass

    bb_refs = _bt_extract_blackboard_keys_referenced(raw, bb_keys)

    composites = [n for n in nodes if n.startswith('BTComposite_')]
    decorators = [n for n in nodes if n.startswith('BTDecorator_')]
    services = [n for n in nodes if n.startswith('BTService_')]
    tasks = [n for n in nodes if n.startswith('BTTask_')]

    lines = [
        f"BehaviorTree: {os.path.basename(fpath).replace('.uasset','')}",
        f"Asset:    {asset_path}",
        f"Modified: {mtime}",
    ]
    if bb_path: lines.append(f"Blackboard: {bb_path}")

    for label, items in (("Composites", composites), ("Decorators", decorators),
                         ("Services", services), ("Tasks", tasks)):
        lines.append(f"\n{label} ({len(items)}):")
        for n in items: lines.append(f"  {n}")
        if not items: lines.append("  (none)")

    if diag_props:
        lines.append(f"\nDiagnostic properties present ({len(diag_props)}):")
        for p in diag_props: lines.append(f"  {p}")
    if enum_vals:
        lines.append(f"\nEnum values referenced ({len(enum_vals)}):")
        for v in enum_vals: lines.append(f"  {v}")
    if pairs:
        lines.append(f"\nBest-effort property -> value pairs (proximity-based, NOT authoritative):")
        for prop, val in pairs: lines.append(f"  {prop:<32} ~= {val}")
    if bb_refs:
        label = "Blackboard keys referenced" if bb_keys else "Blackboard-key candidates"
        lines.append(f"\n{label} ({len(bb_refs)}):")
        for k in bb_refs: lines.append(f"  {k}")
    if refs:
        lines.append(f"\nAsset References ({len(refs)}):")
        for r in refs: lines.append(f"  {r}")

    lines.extend([
        "", "-" * 60,
        "LIMITS -- read this before drawing conclusions:",
        "  * Tree structure (parent/child, sibling order) is NOT reconstructed.",
        "  * Property -> value pairs are proximity-based and may misalign.",
        "  * Decorator-to-composite binding is NOT shown.",
        "  * For exact wiring or to confirm a specific decorator's settings,",
        "    request a screenshot of the BT graph.",
    ])
    return "\n".join(lines)


_BB_KEY_TYPE_PREFIX = 'BlackboardKeyType_'

_BB_STRUCTURAL_NAMES = frozenset({
    'Actor', 'ArrayProperty', 'BaseClass', 'BlackboardData', 'BlackboardEntry',
    'BoolProperty', 'Class', 'EntryCategory', 'EntryDescription', 'EntryName',
    'EnumType', 'KeyType', 'Keys', 'MetaData', 'NameProperty', 'NativeClass',
    'None', 'ObjectProperty', 'Package', 'PackageLocalizationNamespace',
    'PackageMetaData', 'Reference', 'States', 'StrProperty', 'StructProperty',
    'UserDefinedEnum', 'CharacterMovementComponent', 'LyraCharacter',
    'Movement', 'MovementComponent',
})

_BB_HEX_BLOB_RE = re.compile(r'^[0-9A-F]{16,}$')


def _bb_extract_candidate_keys(raw: bytes) -> list:
    strings = [s for _, s in _bp_extract_strings(raw)]
    out, seen = [], set()
    for s in strings:
        if s in seen: continue
        if not (3 < len(s) < 60) or ' ' in s: continue
        if not re.match(r'^[A-Z][A-Za-z0-9_]+$', s): continue
        if s in _BB_STRUCTURAL_NAMES: continue
        if s.endswith('Property'): continue
        if s.startswith(('BB_', 'BT_', 'BP_', 'Enum_', 'BlackboardKeyType_')): continue
        if _BB_HEX_BLOB_RE.match(s): continue
        out.append(s); seen.add(s)
    return sorted(out)


def _bb_extract_key_type_classes(raw: bytes) -> list:
    strings = {s for _, s in _bp_extract_strings(raw)}
    return sorted(s for s in strings if s.startswith(_BB_KEY_TYPE_PREFIX))


def _bb_extract_keys(raw: bytes) -> list:
    return _bb_extract_candidate_keys(raw)


def tool_bb_inspect(asset_path: str) -> str:
    """Offline binary inventory of a BlackboardData .uasset."""
    fpath = _bp_find_asset_file(asset_path)
    if not fpath:
        return f"Asset file not found for: {asset_path}"
    raw = open(fpath, 'rb').read()
    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(fpath))
    detected = _detect_ai_asset_class(fpath, raw)
    if detected != 'BlackboardData':
        return (
            f"Asset {asset_path} does not look like BlackboardData "
            f"(detected: {detected or 'Blueprint/other'}). Use bp_inspect or bt_inspect."
        )

    candidates = _bb_extract_candidate_keys(raw)
    key_types = _bb_extract_key_type_classes(raw)
    refs = _bt_extract_asset_refs(raw)
    parent_bb = next((r for r in refs if '/BB_' in r and r != asset_path), None)

    lines = [
        f"Blackboard: {os.path.basename(fpath).replace('.uasset','')}",
        f"Asset:    {asset_path}",
        f"Modified: {mtime}",
    ]
    if parent_bb: lines.append(f"Parent:   {parent_bb}")

    lines.append(f"\nCandidate keys ({len(candidates)}) -- own + inherited, NOT type-paired:")
    if candidates:
        for k in candidates: lines.append(f"  {k}")
    else:
        lines.append("  (none extracted)")

    lines.append(f"\nKeyType classes referenced ({len(key_types)}):")
    if key_types:
        for kt in key_types: lines.append(f"  {kt}")
    else:
        lines.append("  (none)")

    if refs:
        lines.append(f"\nAsset References ({len(refs)}):")
        for r in refs: lines.append(f"  {r}")

    lines.extend([
        "", "-" * 60,
        "LIMITS -- read before drawing conclusions:",
        "  * Key -> Type binding is NOT reconstructed (name table is sorted alphabetically,",
        "    not in serialization order). Use a screenshot to confirm types.",
        "  * Instance-sync flag per key is NOT shown.",
        "  * Parent-blackboard inherited keys appear alongside own keys, not de-duplicated.",
        "  * Enum-key -> enum-asset binding is in Asset References (above), not paired to the key.",
    ])
    return "\n".join(lines)


# ── Blueprint graph tools ────────────────────────────────────────────────────

_BP_READ_SCRIPT = """\
import unreal, json, os

OUTPUT = r"{output}"
asset_path = {asset_path}

result = {{"asset_path": asset_path, "variables": {variable_names}, "errors": [], "t3d_exported": False}}

bp = unreal.load_asset(asset_path)
if not bp or not isinstance(bp, unreal.Blueprint):
    result["errors"].append("Could not load blueprint: " + asset_path)
else:
    t3d_path = OUTPUT.replace(".json", ".t3d")
    try:
        task = unreal.AssetExportTask()
        task.set_editor_property("object", bp)
        task.set_editor_property("filename", t3d_path)
        task.set_editor_property("automated", True)
        task.set_editor_property("replace_identical", True)
        success = unreal.Exporter.run_asset_export_task(task)
        result["t3d_exported"] = bool(success)
        result["t3d_path"] = t3d_path
        if not success:
            result["errors"].append("Exporter.run_asset_export_task returned False")
    except Exception as e:
        result["errors"].append("Export: " + str(e))

    try:
        func_graphs = unreal.BlueprintEditorLibrary.get_blueprint_function_graphs(bp)
        if func_graphs:
            result["function_graphs"] = [g.get_name() for g in func_graphs]
    except Exception as _fe:
        result["errors"].append("get_blueprint_function_graphs: " + str(_fe))

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2, default=str)
unreal.log("MCP_BP_READ: done -> " + OUTPUT)
"""


def _t3d_parse_pin(content: str, graph_name: str) -> dict | None:
    """Parse a CustomProperties Pin (...) content string into a raw pin dict."""
    def _val(key: str) -> str | None:
        m = re.search(r'\b' + re.escape(key) + r'="([^"]*)"', content)
        if m:
            return m.group(1)
        m = re.search(r'\b' + re.escape(key) + r'=([^,\) ]+)', content)
        return m.group(1).strip() if m else None

    pin_id = _val("PinId")
    pin_name = _val("PinName") or ""
    direction_raw = _val("Direction") or ""
    direction = "output" if "Output" in direction_raw else "input"
    category = _val("PinType.PinCategory") or ""
    dv = _val("DefaultValue")
    if dv in (None, "None", "false", "true", "0", ""):
        dv = None

    linked_ids: list[tuple[str, str]] = []
    m_lt = re.search(r'LinkedTo=\(([^)]*)\)', content)
    if m_lt:
        for pair in re.finditer(r'(\w+)\s+([0-9A-Fa-f]{32})', m_lt.group(1)):
            linked_ids.append((pair.group(1), pair.group(2).upper()))

    return {
        "name": pin_name,
        "direction": direction,
        "category": category,
        "default_value": dv,
        "_pin_id": pin_id.upper() if pin_id else None,
        "_linked_ids": linked_ids,
    }


def _parse_t3d_graphs(t3d_text: str, graph_filter: str = "", variable_names: list | None = None) -> dict:
    """Parse a UE Blueprint T3D export into the graph dict format _format_flow expects."""
    result: dict = {"graphs": [], "variables": variable_names or [], "errors": []}

    RE_BEGIN_CLASS = re.compile(r'^\s*Begin Object Class=[^\s]+\.(\w+)\s+Name="([^"]+)"')
    RE_BEGIN_NAME = re.compile(r'^\s*Begin Object Name="([^"]+)"')
    RE_END = re.compile(r'^\s*End Object\b')
    RE_PIN = re.compile(r'^\s*CustomProperties Pin \((.+)\)\s*$')
    RE_EVENT_REF = re.compile(r'EventReference=\(.*?MemberName="([^"]+)"')
    RE_FUNC_REF = re.compile(r'FunctionReference=\(.*?MemberName="([^"]+)"')
    RE_VAR_REF = re.compile(r'VariableReference=\(.*?MemberName="([^"]+)"')
    RE_TARGET_TYPE = re.compile(r"TargetType=\"[^']*'[^.]*\.([^']+)'\"")
    RE_CUSTOM_FUNC = re.compile(r'CustomFunctionName="([^"]+)"')

    lines = t3d_text.splitlines()

    # --- Pass 1: collect node class names from declaration blocks ---
    graph_node_classes: dict[str, dict[str, str]] = {}
    stk1: list[tuple[str, str]] = []
    cur_g_decl: str | None = None
    for line in lines:
        m = RE_BEGIN_CLASS.match(line)
        if m:
            cls, name = m.group(1), m.group(2)
            stk1.append((cls, name))
            if cls == "EdGraph":
                cur_g_decl = name
                graph_node_classes.setdefault(name, {})
            elif cur_g_decl is not None:
                graph_node_classes[cur_g_decl][name] = cls
        elif RE_END.match(line) and stk1:
            if stk1.pop()[0] == "EdGraph":
                cur_g_decl = None

    # --- Pass 2: parse definition blocks for properties and pins ---
    all_graphs: dict[str, list] = {}
    pin_id_to_name: dict[tuple[str, str], str] = {}  # (graph_name, pin_id) → pin_name

    stack2: list[tuple[bool, str]] = []  # (has_class, name)
    cur_graph: str | None = None
    cur_node: dict | None = None

    for line in lines:
        m_cls = RE_BEGIN_CLASS.match(line)
        m_name = RE_BEGIN_NAME.match(line) if not m_cls else None
        m_end = RE_END.match(line)

        if m_cls:
            stack2.append((True, m_cls.group(2)))
        elif m_name:
            obj_name = m_name.group(1)
            stack2.append((False, obj_name))
            nc_depth = sum(1 for h, _ in stack2 if not h)
            if nc_depth == 1:
                cur_graph = obj_name
                all_graphs.setdefault(obj_name, [])
                cur_node = None
            elif nc_depth == 2 and cur_graph is not None:
                cls_short = graph_node_classes.get(cur_graph, {}).get(obj_name, "Unknown")
                # Derive default title from class
                default_title = obj_name
                if cls_short == "K2Node_IfThenElse":
                    default_title = "Branch"
                elif cls_short == "K2Node_FunctionEntry":
                    default_title = cur_graph  # graph name = function name
                elif cls_short.startswith("K2Node_"):
                    default_title = cls_short[7:]
                cur_node = {
                    "name": obj_name,
                    "class": cls_short,
                    "title": default_title,
                    "pins": [],
                    "_raw_pins": [],
                }
        elif m_end and stack2:
            has_cls, _ = stack2.pop()
            if not has_cls:
                nc_after = sum(1 for h, _ in stack2 if not h)
                if nc_after == 1 and cur_node is not None:
                    all_graphs[cur_graph].append(cur_node)
                    cur_node = None
                elif nc_after == 0:
                    cur_graph = None
        elif cur_node is not None and cur_graph is not None:
            stripped = line.strip()
            m_pin = RE_PIN.match(line)
            if m_pin:
                pd = _t3d_parse_pin(m_pin.group(1), cur_graph)
                if pd:
                    if pd["_pin_id"]:
                        pin_id_to_name[(cur_graph, pd["_pin_id"])] = pd["name"]
                    cur_node["_raw_pins"].append(pd)
            else:
                cls = cur_node["class"]
                m = RE_EVENT_REF.search(stripped)
                if m:
                    cur_node["title"] = "Event " + m.group(1)
                m = RE_FUNC_REF.search(stripped)
                if m and cls == "K2Node_CallFunction":
                    cur_node["title"] = m.group(1)
                m = RE_VAR_REF.search(stripped)
                if m:
                    if "Get" in cls:
                        cur_node["title"] = "Get " + m.group(1)
                    elif "Set" in cls:
                        cur_node["title"] = "Set " + m.group(1)
                m = RE_TARGET_TYPE.search(stripped)
                if m and cls == "K2Node_DynamicCast":
                    cur_node["title"] = "Cast To " + m.group(1)
                m = RE_CUSTOM_FUNC.search(stripped)
                if m and cls == "K2Node_CustomEvent":
                    cur_node["title"] = m.group(1)

    # --- Resolve pin links and build final graph list ---
    for graph_name, node_list in all_graphs.items():
        if graph_filter and graph_name != graph_filter:
            continue
        nodes_out = []
        for nd in node_list:
            if nd["class"].startswith("EdGraphNode_Comment"):
                continue
            for rp in nd.pop("_raw_pins", []):
                resolved = []
                for tgt_node, tgt_pin_id in rp.get("_linked_ids", []):
                    tgt_pin = pin_id_to_name.get((graph_name, tgt_pin_id), tgt_pin_id[:8])
                    resolved.append({"node": tgt_node, "pin": tgt_pin})
                nd["pins"].append({
                    "name": rp["name"],
                    "direction": rp["direction"],
                    "category": rp["category"],
                    "default_value": rp.get("default_value"),
                    "linked_to": resolved,
                })
            nodes_out.append(nd)
        result["graphs"].append({"name": graph_name, "nodes": nodes_out})

    return result


def _bp_run_export_script(asset_path: str, variable_names: list[str]) -> tuple[dict | None, str]:
    """Run T3D export script in Unreal; return (script_result_dict, error_str)."""
    script = _BP_READ_SCRIPT.format(
        output=BP_TEMP_OUTPUT_FWD,
        asset_path=json.dumps(asset_path),
        variable_names=json.dumps(variable_names),
    )
    data = _run_py_tool(script)
    if data is None:
        return None, "Script failed — is Python Script Plugin enabled?"
    if data.get("errors"):
        return data, "; ".join(data["errors"])
    if not data.get("t3d_exported"):
        return data, "T3D export did not succeed"
    return data, ""


def tool_bp_read_graph(asset_path: str, graph_name: str = "") -> str:
    """Raw graph JSON — use bp_get_flow for a human-readable version."""
    if not is_unreal_running():
        return "Unreal Editor not reachable."

    fpath = _bp_find_asset_file(asset_path)
    variable_names: list[str] = []
    if fpath:
        try:
            raw = open(fpath, "rb").read()
            var_pairs, _ = _bp_section_variables(raw)
            variable_names = sorted(var_pairs.keys())
        except Exception:
            pass

    data, err = _bp_run_export_script(asset_path, variable_names)
    if data is None:
        return err

    t3d_path = data.get("t3d_path", "")
    if not t3d_path or not os.path.exists(t3d_path):
        return f"T3D file not found: {t3d_path}\nScript result: {json.dumps(data, indent=2)}"

    try:
        t3d_text = open(t3d_path, encoding="utf-8", errors="replace").read()
    except Exception as e:
        return f"Could not read T3D file: {e}"

    parsed = _parse_t3d_graphs(t3d_text, graph_name, data.get("variables", variable_names))
    if err:
        parsed.setdefault("errors", []).insert(0, err)
    return json.dumps(parsed, indent=2)


def _format_flow(graph_data: dict) -> str:
    """Convert bp_read_graph JSON into compact human-readable execution flow."""
    MAX_DEPTH = 30
    # Entry node classes (start of execution chains)
    ENTRY_CLASSES = {
        "K2Node_FunctionEntry", "K2Node_Event", "K2Node_CustomEvent",
        "K2Node_Tunnel", "K2Node_FunctionTerminator"
    }
    # Nodes to skip (invisible wiring helpers)
    SKIP_CLASSES = {"K2Node_Knot"}

    output_lines = []

    for graph in graph_data.get("graphs", []):
        graph_name = graph.get("name", "?")
        nodes = graph.get("nodes", [])
        if not nodes:
            continue

        by_name = {n["name"]: n for n in nodes}

        # ── Build exec forward map and data source map ──
        # exec_fwd: node_name → [(pin_name, target_node_name)]
        # data_src: (target_node, target_pin) → source_title string
        exec_fwd: dict[str, list] = {}
        data_src: dict[tuple, str] = {}

        for node in nodes:
            for pin in node.get("pins", []):
                if pin["direction"] != "output":
                    continue
                for link in pin.get("linked_to", []):
                    tgt = link["node"]
                    tgt_pin = link["pin"]
                    if pin.get("category") == "exec":
                        exec_fwd.setdefault(node["name"], []).append((pin["name"], tgt))
                    else:
                        src_title = node.get("title", node["name"]).split("\n")[0].strip()
                        data_src[(tgt, tgt_pin)] = src_title

        # Collect default values for unconnected input data pins
        for node in nodes:
            for pin in node.get("pins", []):
                if pin["direction"] == "input" and pin.get("category") != "exec":
                    k = (node["name"], pin["name"])
                    if k not in data_src and pin.get("default_value"):
                        data_src[k] = f'"{pin["default_value"]}"'

        # ── Find entry nodes ──
        entry_nodes = [n for n in nodes if n.get("class") in ENTRY_CLASSES]
        if not entry_nodes:
            has_exec_in = {tgt for nexts in exec_fwd.values() for _, tgt in nexts}
            entry_nodes = [
                n for n in nodes
                if n["name"] not in has_exec_in
                and n.get("class") not in SKIP_CLASSES
                and exec_fwd.get(n["name"])
            ]

        output_lines.append(f"\n── Graph: {graph_name}")

        visited: set[str] = set()

        def node_label(node_name: str) -> str:
            n = by_name.get(node_name, {})
            title = n.get("title", n.get("class", node_name)).split("\n")[0].strip()
            parts = []
            for pin in n.get("pins", []):
                if (pin["direction"] == "input"
                        and pin.get("category") != "exec"
                        and pin["name"] not in ("self", "WorldContextObject", "execute", "")):
                    k = (node_name, pin["name"])
                    if k in data_src:
                        src = data_src[k]
                        if src.startswith('"'):
                            parts.append(f"{pin['name']}={src}")
                        else:
                            parts.append(f"{pin['name']}←{src}")
            if parts:
                shown = parts[:3]
                suffix = ", …" if len(parts) > 3 else ""
                return f"{title} ({', '.join(shown)}{suffix})"
            return title

        def walk(node_name: str, depth: int):
            if depth > MAX_DEPTH:
                output_lines.append("  " * depth + "… (depth limit)")
                return

            # Transparently pass through reroute nodes
            node_class = by_name.get(node_name, {}).get("class", "")
            if node_class in SKIP_CLASSES:
                nexts = exec_fwd.get(node_name, [])
                if nexts:
                    walk(nexts[0][1], depth)
                return

            if node_name in visited:
                output_lines.append("  " * depth + "↩ […]")
                return
            visited.add(node_name)

            label = node_label(node_name)
            prefix = ("  " * depth) + ("→ " if depth > 0 else "")
            output_lines.append(prefix + label)

            nexts = exec_fwd.get(node_name, [])

            if len(nexts) == 0:
                pass  # end of chain
            elif len(nexts) == 1:
                pin_name = nexts[0][0]
                if pin_name in ("then", "execute", ""):
                    # Unlabeled single exit — continue inline (no extra indent)
                    walk(nexts[0][1], depth)
                else:
                    # Named single exit (e.g. "Completed" on a Timeline)
                    output_lines.append("  " * depth + f"  [{pin_name}]:")
                    walk(nexts[0][1], depth + 2)
            else:
                # Multiple exec outputs — show each branch
                for pin_name, tgt in nexts:
                    # Normalize IfThenElse pin names
                    display = pin_name
                    if node_class == "K2Node_IfThenElse":
                        display = "True" if pin_name == "then" else ("False" if pin_name == "else" else pin_name)
                    if display in ("then", "execute", ""):
                        walk(tgt, depth)
                    else:
                        output_lines.append("  " * depth + f"  [{display}]:")
                        walk(tgt, depth + 2)

        for entry in entry_nodes:
            walk(entry["name"], 0)

        if graph.get("error"):
            output_lines.append(f"  ! Graph error: {graph['error']}")

    result = "\n".join(output_lines).strip()
    return result if result else "[No executable graphs found]"


def tool_bp_get_flow(asset_path: str, graph_name: str = "") -> str:
    """Compact execution flow per function/event — much less verbose than bp_read_graph."""
    if not is_unreal_running():
        return "Unreal Editor not reachable."

    fpath = _bp_find_asset_file(asset_path)
    variable_names: list[str] = []
    if fpath:
        try:
            raw = open(fpath, "rb").read()
            var_pairs, _ = _bp_section_variables(raw)
            variable_names = sorted(var_pairs.keys())
        except Exception:
            pass

    data, err = _bp_run_export_script(asset_path, variable_names)
    if data is None:
        return err

    t3d_path = data.get("t3d_path", "")
    if not t3d_path or not os.path.exists(t3d_path):
        return f"T3D file not found: {t3d_path}"

    try:
        t3d_text = open(t3d_path, encoding="utf-8", errors="replace").read()
    except Exception as e:
        return f"Could not read T3D file: {e}"

    parsed = _parse_t3d_graphs(t3d_text, graph_name, data.get("variables", variable_names))
    flow = _format_flow(parsed)
    if err:
        return f"Partial result (errors occurred):\n  ! {err}\n\n{flow}"
    return flow


# ── bp_write_node ─────────────────────────────────────────────────────────────

_BP_WRITE_SCRIPT = """\
import unreal, json

OUTPUT = r"{output}"
PARAMS = r"{params_file}"
asset_path = {asset_path}
graph_name = {graph_name}
operation = {operation_type}
node_x = {node_x}
node_y = {node_y}

with open(PARAMS, "r", encoding="utf-8") as _pf:
    params = json.load(_pf)

result = {{"success": False, "details": None, "error": None}}

def _find_graph(bp, name):
    try:
        eg = unreal.BlueprintEditorLibrary.find_event_graph(bp)
        if eg and eg.get_name() == name:
            return eg
    except Exception:
        pass
    g = unreal.find_object(bp, name)
    if g:
        return g
    raise ValueError("Graph '" + name + "' not found")

_autosave_cfg = None
_autosave_was_on = None
try:
    _autosave_cfg = unreal.get_default_object(unreal.AutoSaveConfig)
    _autosave_was_on = _autosave_cfg.get_editor_property('auto_save_enabled')
    _autosave_cfg.set_editor_property('auto_save_enabled', False)
except Exception:
    pass

try:
    if operation == "create_bp":
        parent_class_path = params.get("parent_class", "/Script/Engine.Actor")
        parent_cls = unreal.load_class(None, parent_class_path)
        if not parent_cls:
            result["error"] = "Could not load parent class: " + parent_class_path
        else:
            new_bp = unreal.BlueprintEditorLibrary.create_blueprint_asset_with_parent(asset_path, parent_cls)
            if new_bp:
                unreal.EditorAssetLibrary.save_loaded_asset(new_bp)
                result["success"] = True
                result["details"] = "Blueprint created at " + asset_path
            else:
                # Creation failed — check if it already exists (load_asset only called here,
                # never before create, to avoid poisoning the package registry).
                _an = asset_path.split('/')[-1]
                existing = unreal.find_object(None, asset_path + '.' + _an) or unreal.load_asset(asset_path)
                if existing:
                    result["success"] = True
                    result["details"] = "Blueprint already exists at " + asset_path
                else:
                    result["error"] = "create_blueprint_asset_with_parent returned None"

    elif operation == "create_bpi":
        existing = unreal.load_asset(asset_path)
        if existing:
            result["success"] = True
            result["details"] = "Blueprint Interface already exists at " + asset_path
        else:
            asset_name = asset_path.split('/')[-1]
            package_path = '/'.join(asset_path.split('/')[:-1])
            factory = unreal.BlueprintInterfaceFactory()
            new_bpi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                asset_name, package_path, unreal.Blueprint, factory)
            if new_bpi:
                unreal.BlueprintEditorLibrary.compile_blueprint(new_bpi)
                unreal.EditorAssetLibrary.save_loaded_asset(new_bpi)
                result["success"] = True
                result["details"] = "Blueprint Interface created at " + asset_path
            else:
                result["error"] = "BlueprintInterfaceFactory.create_asset returned None"

    elif operation == "create_ia":
        asset_name = asset_path.split('/')[-1]
        package_path = '/'.join(asset_path.split('/')[:-1])
        ia_cls = unreal.load_class(None, '/Script/EnhancedInput.InputAction')
        if not ia_cls:
            result["error"] = "Could not load InputAction class — is EnhancedInput plugin enabled?"
        else:
            new_ia = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                asset_name, package_path, ia_cls, None)
            if new_ia:
                unreal.EditorAssetLibrary.save_loaded_asset(new_ia)
                result["success"] = True
                result["details"] = "InputAction created at " + asset_path
            else:
                result["error"] = "create_asset returned None for InputAction"

    elif operation == "create_imc":
        asset_name = asset_path.split('/')[-1]
        package_path = '/'.join(asset_path.split('/')[:-1])
        imc_cls = unreal.load_class(None, '/Script/EnhancedInput.InputMappingContext')
        if not imc_cls:
            result["error"] = "Could not load InputMappingContext class — is EnhancedInput plugin enabled?"
        else:
            new_imc = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                asset_name, package_path, imc_cls, None)
            if new_imc:
                unreal.EditorAssetLibrary.save_loaded_asset(new_imc)
                result["success"] = True
                result["details"] = "InputMappingContext created at " + asset_path
            else:
                result["error"] = "create_asset returned None for InputMappingContext"

    elif operation == "delete_asset":
        # Standalone op — DO NOT chain with create_bp in one custom_python
        # script, the asset registry needs a tick to settle.
        #
        # Safe sequence (verified 2026-04-30): save → collect_garbage →
        # unload_packages → delete_asset. Skipping any of these while the BP
        # has a live GCObjectReferencer reference causes ForceDeleteObjects to
        # fail with an ensure and leaves the package corrupt.
        #
        # Idempotency: a second delete on the same path is supposed to be a
        # no-op (`Asset did not exist`), but does_asset_exist() can briefly
        # return True post-delete because the asset registry hasn't ticked.
        # If we then run the full delete flow against the phantom package, the
        # editor crashes (verified 2026-05-01 — second delete_asset call on a
        # freshly-deleted BP brought down Unreal). Two-step guard:
        #   (a) re-check does_asset_exist() AFTER collect_garbage to flush
        #       stale entries BEFORE we touch EditorAssetLibrary.delete_asset.
        #   (b) wrap the whole thing in try/except so a phantom-load-asset
        #       never raises out of the script (script crash = editor crash).
        try:
            if unreal.EditorAssetLibrary.does_asset_exist(asset_path):
                # Flush stale registry first — this catches the
                # already-deleted-but-not-yet-ticked case before we proceed.
                try:
                    unreal.SystemLibrary.collect_garbage()
                except Exception:
                    pass
                if not unreal.EditorAssetLibrary.does_asset_exist(asset_path):
                    result["success"] = True
                    result["details"] = "Asset did not exist (no-op after GC): " + asset_path
                else:
                    # Step 1: load + save to clear the dirty flag (required for unload).
                    _bp_ref = unreal.load_asset(asset_path)
                    if _bp_ref:
                        try:
                            unreal.EditorAssetLibrary.save_loaded_asset(_bp_ref)
                        except Exception:
                            pass
                        _pkg = _bp_ref.get_outermost()
                        _bp_ref = None  # release Python reference before GC
                    else:
                        _pkg = unreal.find_package(asset_path)
                    # Step 2: collect garbage to release Python-side refs.
                    try:
                        unreal.SystemLibrary.collect_garbage()
                    except Exception:
                        pass
                    # Step 3: unload the package (only works if the package is clean).
                    if _pkg:
                        try:
                            unreal.EditorLoadingAndSavingUtils.unload_packages([_pkg])
                        except Exception:
                            pass
                    # Step 4: delete from registry.
                    _deleted = False
                    try:
                        _deleted = bool(unreal.EditorAssetLibrary.delete_asset(asset_path))
                    except Exception as _de:
                        result["error"] = "delete_asset raised: " + str(_de)
                    if _deleted:
                        result["success"] = True
                        result["details"] = "Deleted " + asset_path
                        # Step 5: also remove the .uasset file from disk — EditorAssetLibrary
                        # sometimes deregisters from the AssetRegistry but leaves the file,
                        # causing ghost assets that crash on load (verified 2026-04-30).
                        import os as _os2
                        try:
                            _disk_path = unreal.Paths.package_name_to_filename(asset_path, '.uasset')
                            if _disk_path and _os2.path.exists(_disk_path):
                                _os2.remove(_disk_path)
                        except Exception:
                            pass  # non-fatal: registry delete already succeeded
                    elif not result.get("error"):
                        result["error"] = "EditorAssetLibrary.delete_asset returned False — file may still exist on disk"
            else:
                result["success"] = True
                result["details"] = "Asset did not exist (no-op): " + asset_path
        except Exception as _de_outer:
            # Phantom packages and stale registry entries can raise C++-side
            # asserts that surface as Python exceptions. Convert to a soft
            # error rather than letting it propagate (which crashes the
            # script and, on phantoms, can take the editor with it).
            result["error"] = "delete_asset crashed in registry path: " + str(_de_outer)
        # Clear autosave files so the UPackage is released by the autosave system.
        _parts = [p for p in asset_path.split('/') if p]
        if _parts:
            _an = _parts[-1]
            _proj_dir = unreal.SystemLibrary.get_project_directory()
            _autosave_dir = _proj_dir + 'Saved/Autosaves/' + '/'.join(_parts[:-1]) + '/'
            import glob as _g, os as _os
            for _af in _g.glob(_autosave_dir + _an + '_Auto*.uasset'):
                try:
                    _os.remove(_af)
                except Exception:
                    pass

    else:
        bp = unreal.load_asset(asset_path)
        if not bp:
            _an = asset_path.split('/')[-1]
            bp = unreal.find_object(None, asset_path + '.' + _an)
        if not bp:
            result["error"] = "Could not load: " + asset_path

        elif operation == "compile":
            unreal.BlueprintEditorLibrary.compile_blueprint(bp)
            try:
                bp_status = str(bp.get_editor_property('status'))
                if 'Error' in bp_status or 'error' in bp_status:
                    result["compile_status"] = bp_status
                    result["warning"] = "Compilation finished with errors. Status: " + bp_status
                else:
                    result["compile_status"] = bp_status
            except Exception as _ce:
                result["compile_status_error"] = str(_ce)
            result["success"] = True
            result["details"] = "Blueprint compiled."
            unreal.EditorAssetLibrary.save_loaded_asset(bp)

        elif operation == "add_function":
            func_name = params.get("function_name", "NewFunction")
            new_graph = unreal.BlueprintEditorLibrary.add_function_graph(bp, func_name)
            if new_graph:
                result["success"] = True
                result["details"] = f"Function '{{func_name}}' added."
                unreal.EditorAssetLibrary.save_loaded_asset(bp)
            else:
                result["error"] = f"add_function_graph returned None for '{{func_name}}'"

        elif operation == "remove_function":
            func_name = params.get("function_name", "")
            if not func_name:
                result["error"] = "remove_function: params.function_name is required"
            else:
                try:
                    unreal.BlueprintEditorLibrary.remove_function_graph(bp, func_name)
                    result["success"] = True
                    result["details"] = f"Function '{{func_name}}' removed."
                except Exception as _e1:
                    graph = unreal.find_object(bp, func_name)
                    if not graph:
                        try:
                            graph = unreal.BlueprintEditorLibrary.find_graph(bp, func_name)
                        except Exception:
                            pass
                    if not graph:
                        result["error"] = f"Graph '{{func_name}}' not found (tried name and object): {{_e1}}"
                    else:
                        try:
                            unreal.BlueprintEditorLibrary.remove_function_graph(bp, graph)
                            result["success"] = True
                            result["details"] = f"Function '{{func_name}}' removed."
                        except Exception as _e2:
                            result["error"] = f"remove_function_graph failed: {{_e2}}"
            if result.get("success"):
                unreal.EditorAssetLibrary.save_loaded_asset(bp)

        elif operation == "rename_function":
            old_name = params.get("old_name", "")
            new_name = params.get("new_name", "")
            if not old_name or not new_name:
                result["error"] = "rename_function: params.old_name and params.new_name are required"
            else:
                graph = unreal.find_object(bp, old_name)
                if not graph:
                    try:
                        graph = unreal.BlueprintEditorLibrary.find_graph(bp, old_name)
                    except Exception:
                        pass
                if not graph:
                    result["error"] = f"Graph '{{old_name}}' not found"
                else:
                    unreal.BlueprintEditorLibrary.rename_graph(bp, graph, new_name)
                    result["success"] = True
                    result["details"] = f"Graph '{{old_name}}' renamed to '{{new_name}}'."
                    unreal.EditorAssetLibrary.save_loaded_asset(bp)

        elif operation == "add_variable":
            var_name = params.get("variable_name", "NewVar")
            var_type_str = params.get("var_type", "bool").lower()
            is_array = bool(params.get("is_array", False))
            # UE5.7 get_basic_type_by_name silently returns int for any string it
            # doesn't recognise (verified via editor log warnings "Primitive type:
            # X not recognized, defaulting to int" for: float, double, vector,
            # rotator, transform, int8, int16, uint8). Tested working strings:
            #   real   → PinCategory="real",PinSubCategory="double"  (float in BP)
            #   struct → via get_struct_type(find_object(None, struct_path))
            BASIC_TYPES = ["bool", "int", "int64", "string", "name", "text"]
            REAL_TYPES = {{"float", "double", "real"}}
            STRUCT_TYPES = {{
                "vector":    "/Script/CoreUObject.Vector",
                "rotator":   "/Script/CoreUObject.Rotator",
                "transform": "/Script/CoreUObject.Transform",
            }}
            if var_type_str in BASIC_TYPES:
                pin_type = unreal.BlueprintEditorLibrary.get_basic_type_by_name(var_type_str)
                if is_array:
                    pin_type = unreal.BlueprintEditorLibrary.get_array_type(pin_type)
                ok = unreal.BlueprintEditorLibrary.add_member_variable(bp, var_name, pin_type)
                suffix = " array" if is_array else ""
                result["success"] = bool(ok)
                result["details"] = f"Variable '{{var_name}}' ({{var_type_str}}{{suffix}}) added." if ok else None
                if not ok:
                    result["error"] = "add_member_variable returned False"
            elif var_type_str in REAL_TYPES:
                real_pin = unreal.BlueprintEditorLibrary.get_basic_type_by_name("real")
                if is_array:
                    real_pin = unreal.BlueprintEditorLibrary.get_array_type(real_pin)
                ok = unreal.BlueprintEditorLibrary.add_member_variable(bp, var_name, real_pin)
                suffix = " array" if is_array else ""
                result["success"] = bool(ok)
                result["details"] = f"Variable '{{var_name}}' (double{{suffix}}) added." if ok else None
                if not ok:
                    result["error"] = "add_member_variable returned False"
            elif var_type_str in STRUCT_TYPES:
                struct_path = STRUCT_TYPES[var_type_str]
                # ScriptStructs are not UClass — load_class() fails and emits a
                # "Failed to find object 'Class /Script/...'" warning. Use
                # find_object() which works for both UClass and UScriptStruct.
                struct_cls = unreal.find_object(None, struct_path)
                if not struct_cls:
                    result["error"] = f"Could not load struct class for {{var_type_str}}: {{struct_path}}"
                else:
                    struct_pin = unreal.BlueprintEditorLibrary.get_struct_type(struct_cls)
                    if is_array:
                        struct_pin = unreal.BlueprintEditorLibrary.get_array_type(struct_pin)
                    ok = unreal.BlueprintEditorLibrary.add_member_variable(bp, var_name, struct_pin)
                    suffix = " array" if is_array else ""
                    result["success"] = bool(ok)
                    result["details"] = f"Variable '{{var_name}}' ({{var_type_str}}{{suffix}}) added." if ok else None
                    if not ok:
                        result["error"] = "add_member_variable returned False"
            elif var_type_str == "object_ref":
                obj_cls_path = params.get("object_class", "/Script/Engine.Object")
                obj_cls = unreal.load_class(None, obj_cls_path)
                if not obj_cls:
                    _hint = " — use /Script/CoreUObject.Object for base object ref" if "Engine.Object" in obj_cls_path else ""
                    result["error"] = "Could not load class: " + obj_cls_path + _hint
                else:
                    pin_type = unreal.BlueprintEditorLibrary.get_object_reference_type(obj_cls)
                    if is_array:
                        pin_type = unreal.BlueprintEditorLibrary.get_array_type(pin_type)
                    ok = unreal.BlueprintEditorLibrary.add_member_variable(bp, var_name, pin_type)
                    suffix = " array" if is_array else ""
                    result["success"] = bool(ok)
                    result["details"] = f"Variable '{{var_name}}' (object_ref{{suffix}}: {{obj_cls_path}}) added." if ok else None
                    if not ok:
                        result["error"] = "add_member_variable returned False"
            else:
                result["error"] = (
                    f"Unknown var_type '{{var_type_str}}'. "
                    "Supported: bool|int|int64|float|double|real|string|name|text|vector|rotator|transform|object_ref. "
                    "float/double/real → BP double-precision real. vector/rotator/transform → struct types. "
                    "Add is_array=true to any type. object_ref requires object_class e.g. '/Script/Engine.Actor'."
                )

            # Post-write CDO type verification — catches future regressions where
            # a type silently falls back to the wrong primitive (e.g. the
            # float→int trap fixed above). One CDO read per add.
            if result.get("success") and not is_array:
                try:
                    unreal.BlueprintEditorLibrary.compile_blueprint(bp)
                    gc = bp.generated_class()
                    cdo = unreal.get_default_object(gc) if gc else None
                    if cdo is not None:
                        val = cdo.get_editor_property(var_name)
                        actual = type(val).__name__
                        result["actual_type"] = actual
                        expected_map = {{"bool": "bool", "int": "int", "int64": "int",
                                        "float": "float", "double": "float", "real": "float",
                                        "string": "str", "name": "Name", "text": "Text",
                                        "vector": "Vector", "rotator": "Rotator",
                                        "transform": "Transform"}}
                        exp = expected_map.get(var_type_str)
                        if exp and actual != exp:
                            result["warning"] = (
                                f"Variable '{{var_name}}' created but CDO type is '{{actual}}', "
                                f"expected '{{exp}}' for var_type='{{var_type_str}}'. "
                                "Type mismatch — created but wrong type."
                            )
                except Exception as _ve:
                    result["verify_error"] = "post-write CDO check failed: " + str(_ve)
            if result.get("success"):
                unreal.EditorAssetLibrary.save_loaded_asset(bp)

        elif operation == "set_variable_flags":
            var_name = params.get("variable_name", "")
            if not var_name:
                result["error"] = "set_variable_flags: params.variable_name is required"
            else:
                bel = unreal.BlueprintEditorLibrary
                if "instance_editable" in params:
                    bel.set_blueprint_variable_instance_editable(bp, var_name, bool(params["instance_editable"]))
                if "expose_on_spawn" in params:
                    bel.set_blueprint_variable_expose_on_spawn(bp, var_name, bool(params["expose_on_spawn"]))
                if "expose_to_cinematics" in params:
                    bel.set_blueprint_variable_expose_to_cinematics(bp, var_name, bool(params["expose_to_cinematics"]))
                result["success"] = True
                result["details"] = f"Flags updated on '{{var_name}}'."
                unreal.EditorAssetLibrary.save_loaded_asset(bp)

        elif operation == "reparent":
            parent_class_path = params.get("parent_class", "")
            if not parent_class_path:
                result["error"] = "reparent: params.parent_class is required (e.g. '/Script/Engine.Actor')"
            else:
                parent_cls = unreal.load_class(None, parent_class_path)
                if not parent_cls:
                    result["error"] = "Could not load class: " + parent_class_path
                else:
                    unreal.BlueprintEditorLibrary.reparent_blueprint(bp, parent_cls)
                    # Must compile after reparent — a reparented-but-uncompiled BP has
                    # GeneratedClass=null, which hard-crashes the editor if anything calls
                    # bp.generated_class() (e.g. the add_variable CDO check).
                    unreal.BlueprintEditorLibrary.compile_blueprint(bp)
                    unreal.EditorAssetLibrary.save_loaded_asset(bp)
                    result["success"] = True
                    result["details"] = f"Reparented to {{parent_class_path}}, compiled, saved."

        elif operation == "remove_unused":
            unreal.BlueprintEditorLibrary.remove_unused_variables(bp)
            unreal.BlueprintEditorLibrary.remove_unused_nodes(bp)
            result["success"] = True
            result["details"] = "Removed unused variables and nodes."
            unreal.EditorAssetLibrary.save_loaded_asset(bp)

        elif operation == "list_components":
            # SubobjectData itself exposes nothing via get_editor_property —
            # `data.get_editor_property("object" | "variable_name" | "is_root")`
            # all raise "Failed to find property" (verified live 2026-04-30).
            # Use SubobjectDataBlueprintFunctionLibrary on the dereferenced
            # SubobjectData (NOT the handle).
            ss = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
            lib = unreal.SubobjectDataBlueprintFunctionLibrary
            handles = ss.k2_gather_subobject_data_for_blueprint(bp)
            components = []
            for h in handles:
                d = ss.k2_find_subobject_data_from_handle(h)
                entry = {{}}
                try:
                    entry["variable_name"] = str(lib.get_variable_name(d))
                except Exception:
                    entry["variable_name"] = ""
                try:
                    obj = lib.get_object(d)
                    entry["object_class"] = obj.get_class().get_name() if obj else None
                    entry["object_path"] = str(obj.get_path_name()) if obj else None
                except Exception:
                    entry["object_class"] = None
                    entry["object_path"] = None
                for flag, fn_name in (
                    ("is_root", "is_root_component"),
                    ("is_scene_component", "is_scene_component"),
                    ("is_inherited", "is_inherited_component"),
                    ("is_native", "is_native_component"),
                    ("is_default_scene_root", "is_default_scene_root"),
                ):
                    try:
                        entry[flag] = bool(getattr(lib, fn_name)(d))
                    except Exception:
                        entry[flag] = None
                components.append(entry)
            # Inherited *scene* root is the corruption-trigger case — Lyra
            # heroes inherit a CapsuleComponent root; SDS attach_subobject to
            # reroot it from Python destroys the components tree (verified
            # 2026-04-28 BP_PhysicsInteractable incident).
            inherited_scene_root = next(
                (c for c in components
                 if c.get("is_root") is True
                 and c.get("is_scene_component") is True
                 and c.get("is_inherited") is True),
                None,
            )
            result["success"] = True
            result["details"] = components
            if inherited_scene_root is not None:
                result["warning"] = (
                    "Root scene component '" + str(inherited_scene_root.get("variable_name", "?"))
                    + "' is INHERITED. Do NOT call SubobjectDataSubsystem.attach_subobject(...) "
                    "to reroot it via custom_python — that corrupts the BP (verified 2026-04-28). "
                    "Add the new component as a sibling and have the user drag-to-top "
                    "in the editor's Components panel."
                )

        elif operation == "add_component":
            comp_class_path = params.get("component_class", "")
            comp_name       = params.get("component_name", "")
            if not comp_class_path:
                result["error"] = "add_component: component_class required (e.g. '/Script/Engine.PointLightComponent')"
            else:
                comp_class = unreal.load_class(None, comp_class_path)
                if not comp_class:
                    result["error"] = f"add_component: could not load class '{{comp_class_path}}'"
                else:
                    # Detect idempotency via NodeAuthoring's C++ SCS check — UE 5.7 Python
                    # SubobjectDataSubsystem bindings are unreliable for inspecting handles.
                    # See docs/PRD-AddComponentToBlueprint.md.
                    _was_present = False
                    try:
                        _was_present = bool(unreal.NodeAuthoringLibrary.blueprint_has_component_class(bp, comp_class))
                    except Exception:
                        pass
                    _desired = unreal.Name(comp_name) if comp_name else unreal.Name("None")
                    _var_name = unreal.NodeAuthoringLibrary.add_component_to_blueprint(bp, comp_class, _desired)
                    if not _var_name:
                        result["error"] = f"add_component: AddComponentToBlueprint failed for '{{comp_class_path}}'"
                    else:
                        unreal.BlueprintEditorLibrary.compile_blueprint(bp)
                        try:
                            unreal.EditorAssetLibrary.save_loaded_asset(bp)
                        except Exception:
                            pass
                        result["success"] = True
                        result["details"] = {{"component_name": str(_var_name), "class": comp_class_path, "already_existed": _was_present}}

        elif operation == "add_comment":
            graph = _find_graph(bp, graph_name)
            comment_text = params.get("text", "Comment")
            width = params.get("width", 400)
            height = params.get("height", 200)
            new_node = unreal.EditorBlueprintUtilities.add_comment_node(graph, comment_text, node_x, node_y, width, height) if hasattr(unreal, "EditorBlueprintUtilities") else None
            if new_node:
                new_node.node_comment = comment_text
                new_node.node_pos_x = node_x
                new_node.node_pos_y = node_y
                new_node.node_width = width
                new_node.node_height = height
                result["success"] = True
                result["details"] = f"Comment '{{comment_text}}' placed."
                unreal.EditorAssetLibrary.save_loaded_asset(bp)
            else:
                result["error"] = "add_comment: EditorBlueprintUtilities not available — use custom_python"

        elif operation == "set_component_property":
            comp_name = params.get("component_name", "")
            prop_name  = params.get("property_name", "")
            value      = params.get("value")
            if not (comp_name and prop_name):
                result["error"] = "set_component_property: component_name and property_name required"
            else:
                bp_name = asset_path.split('/')[-1]
                # Strategy 1: direct find_object on own component templates
                comp = unreal.find_object(None, f"{{asset_path}}.{{bp_name}}_C:{{comp_name}}_GEN_VARIABLE")
                if comp is None:
                    comp = unreal.find_object(None, f"{{asset_path}}.{{bp_name}}_C:{{comp_name}}")
                # Strategy 2: SubobjectDataSubsystem — also reaches inherited components
                _is_inherited = False
                if comp is None:
                    try:
                        _ss  = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
                        _lib = unreal.SubobjectDataBlueprintFunctionLibrary
                        for _h in _ss.k2_gather_subobject_data_for_blueprint(bp):
                            _d = _ss.k2_find_subobject_data_from_handle(_h)
                            try:
                                if str(_lib.get_variable_name(_d)) == comp_name:
                                    _obj = _lib.get_object(_d)
                                    if _obj:
                                        comp = _obj
                                        _is_inherited = bool(_lib.is_inherited_component(_d))
                                    break
                            except Exception:
                                continue
                    except Exception:
                        pass
                if comp is None:
                    result["error"] = (
                        f"Component '{{comp_name}}' not found via find_object or SubobjectData. "
                        f"If inherited, set in the parent BP or edit manually in the Components panel."
                    )
                else:
                    # Enum coercion for ByteProperty properties that reject int/str natively
                    _MOBILITY_MAP = {{
                        'static': unreal.ComponentMobility.STATIC,
                        'stationary': unreal.ComponentMobility.STATIONARY,
                        'movable': unreal.ComponentMobility.MOVABLE,
                    }}
                    _prop_lower = prop_name.lower().replace('_','').replace(' ','')
                    if _prop_lower == 'mobility' and isinstance(value, (str, int)):
                        _coerced = _MOBILITY_MAP.get(str(value).lower().replace('_','').replace(' ',''))
                        if _coerced is not None:
                            value = _coerced
                        else:
                            result["error"] = (
                                f"Unknown Mobility value '{{value}}'. Valid: static, stationary, movable"
                            )
                    elif isinstance(value, dict) and set(value.keys()) <= {{'X','Y','Z'}}:
                        value = unreal.Vector(value.get('X',0.0), value.get('Y',0.0), value.get('Z',0.0))
                    elif isinstance(value, str) and value.startswith('/'):
                        loaded = unreal.load_asset(value)
                        if loaded is None:
                            result["error"] = f"Could not load asset: {{value}}"
                        value = loaded
                    if result.get("error") is None:
                        try:
                            comp.set_editor_property(prop_name, value)
                            # Always save the current BP; for inherited components also save the parent asset
                            unreal.EditorAssetLibrary.save_loaded_asset(bp)
                            if _is_inherited:
                                try:
                                    _parent_pkg = comp.get_path_name().split('.')[0]
                                    _parent_bp = unreal.load_asset(_parent_pkg)
                                    if _parent_bp:
                                        unreal.EditorAssetLibrary.save_loaded_asset(_parent_bp)
                                except Exception:
                                    pass
                            result["success"] = True
                            result["details"] = f"Set {{comp_name}}.{{prop_name}}"
                            if _is_inherited:
                                result["warning"] = (
                                    f"'{{comp_name}}' is inherited — this modifies the parent BP's template "
                                    f"and affects ALL child BPs using this component. To override in this "
                                    f"child only, select the component in the child BP's Components panel "
                                    f"and change it in the Details panel, then save."
                                )
                        except Exception as _se:
                            result["error"] = f"set_editor_property failed: {{_se}}"

        elif operation == "get_collision_profile":
            profile_name = params.get("profile_name", "")
            if not profile_name:
                result["error"] = "get_collision_profile: profile_name required"
            else:
                try:
                    _cp_cls = unreal.load_class(None, '/Script/Engine.CollisionProfile')
                    _cp     = unreal.get_default_object(_cp_cls)
                    _profiles = _cp.get_editor_property('Profiles')
                    _found = None
                    for _p in _profiles:
                        try:
                            if str(_p.get_editor_property('Name')).lower() == profile_name.lower():
                                _found = _p
                                break
                        except Exception:
                            continue
                    if _found is None:
                        result["error"] = f"Collision profile '{{profile_name}}' not found in CollisionProfile CDO"
                    else:
                        _ce = None
                        _responses = []
                        try:
                            _ce = str(_found.get_editor_property('CollisionEnabled'))
                        except Exception:
                            pass
                        try:
                            for _r in _found.get_editor_property('CustomResponses'):
                                try:
                                    _responses.append({{
                                        'channel': str(_r.get_editor_property('Channel')),
                                        'response': str(_r.get_editor_property('Response')),
                                    }})
                                except Exception:
                                    pass
                        except Exception:
                            pass
                        result["success"] = True
                        result["details"] = {{
                            'name': profile_name,
                            'collision_enabled': _ce,
                            'custom_responses': _responses,
                            'note': 'custom_responses lists overrides only; unlisted channels use the profile default',
                        }}
                except Exception as _e:
                    result["error"] = f"get_collision_profile failed: {{_e}}"

        elif operation == "custom_python":
            custom = params.get("script", "")
            if not custom:
                result["error"] = "custom_python: params.script is empty"
            else:
                # Capture stdout/stderr — Unreal's Python doesn't echo to the RC
                # API result, so previously print() output was lost. Wraps exec
                # in try/except so a raise becomes a real diagnostic instead of
                # a generic script failure (verified gap from 2026-04-27 retro).
                import io as _io, sys as _sys, traceback as _tb
                _stdout_buf = _io.StringIO()
                _stderr_buf = _io.StringIO()
                _orig_out, _orig_err = _sys.stdout, _sys.stderr
                _sys.stdout, _sys.stderr = _stdout_buf, _stderr_buf
                _exc_text = None
                try:
                    exec(compile(custom, "<custom_python>", "exec"), {{"unreal": unreal, "bp": bp, "result": result}})
                except Exception as _ce:
                    _exc_text = "".join(_tb.format_exception(type(_ce), _ce, _ce.__traceback__))
                finally:
                    _sys.stdout, _sys.stderr = _orig_out, _orig_err
                _stdout_text = _stdout_buf.getvalue()
                _stderr_text = _stderr_buf.getvalue()
                if _exc_text is None:
                    if result.get("error") is None and not result.get("success"):
                        result["success"] = True
                    if result.get("success") and not result.get("details"):
                        result["details"] = "custom_python executed."
                else:
                    result["success"] = False
                    result["error"] = "custom_python raised an exception"
                    result["traceback"] = _exc_text
                # Always return captured streams (cap at 4 KB each) — print()
                # is the user's primary diagnostic path.
                if _stdout_text:
                    result["stdout"] = _stdout_text[-4096:]
                if _stderr_text:
                    result["stderr"] = _stderr_text[-4096:]

        elif operation == "add_node":
            node_class_path = params.get("node_class", "")
            if not node_class_path:
                result["error"] = "add_node: params.node_class is required (e.g. '/Script/BlueprintGraph.K2Node_IfThenElse')"
            else:
                graph = _find_graph(bp, graph_name)
                node_cls = unreal.load_class(None, node_class_path)
                if not node_cls:
                    result["error"] = "Could not load node class: " + node_class_path
                else:
                    lib = unreal.NodeAuthoringLibrary
                    node_name = lib.add_node_to_graph(graph, node_cls, node_x, node_y)
                    if node_name:
                        result["success"] = True
                        result["details"] = {{"node_name": node_name}}
                    else:
                        result["error"] = "add_node_to_graph returned empty name"

        elif operation == "connect_pins":
            from_node = params.get("from_node", "")
            from_pin  = params.get("from_pin", "")
            to_node   = params.get("to_node", "")
            to_pin    = params.get("to_pin", "")
            if not (from_node and from_pin and to_node and to_pin):
                result["error"] = "connect_pins: from_node, from_pin, to_node, to_pin all required"
            else:
                graph = _find_graph(bp, graph_name)
                lib = unreal.NodeAuthoringLibrary
                ok = lib.connect_graph_pins(graph, from_node, from_pin, to_node, to_pin)
                if ok:
                    result["success"] = True
                    result["details"] = f"Connected {{from_node}}.{{from_pin}} -> {{to_node}}.{{to_pin}}"
                else:
                    # Diagnose: report which nodes/pins could not be found
                    fn_obj = lib.find_node_by_name(graph, from_node)
                    tn_obj = lib.find_node_by_name(graph, to_node)
                    fn_pins = lib.list_node_pins(fn_obj) if fn_obj else None
                    tn_pins = lib.list_node_pins(tn_obj) if tn_obj else None
                    if not fn_obj:
                        diag = f"source node '{{from_node}}' not found"
                    elif not tn_obj:
                        diag = f"target node '{{to_node}}' not found"
                    elif fn_pins is not None and f"out:{{from_pin}}" not in fn_pins:
                        diag = f"output pin '{{from_pin}}' not on '{{from_node}}'. Available: {{fn_pins}}"
                    elif tn_pins is not None and f"in:{{to_pin}}" not in tn_pins:
                        diag = f"input pin '{{to_pin}}' not on '{{to_node}}'. Available: {{tn_pins}}"
                    else:
                        diag = f"pin types incompatible. {{from_node}} pins: {{fn_pins}}; {{to_node}} pins: {{tn_pins}}"
                    result["error"] = f"connect_pins failed: {{diag}}"

        elif operation == "disconnect_pins":
            from_node = params.get("from_node", "")
            from_pin  = params.get("from_pin", "")
            to_node   = params.get("to_node", "")
            to_pin    = params.get("to_pin", "")
            if not (from_node and from_pin and to_node and to_pin):
                result["error"] = "disconnect_pins: from_node, from_pin, to_node, to_pin all required"
            else:
                graph = _find_graph(bp, graph_name)
                lib = unreal.NodeAuthoringLibrary
                ok = lib.disconnect_pins(graph, from_node, from_pin, to_node, to_pin)
                if ok:
                    result["success"] = True
                    result["details"] = f"Disconnected {{from_node}}.{{from_pin}} -> {{to_node}}.{{to_pin}}"
                else:
                    result["error"] = f"disconnect_pins failed: nodes or pins not found / not connected"

        elif operation == "delete_node":
            node_name = params.get("node_name", "")
            if not node_name:
                result["error"] = "delete_node: params.node_name required"
            else:
                graph = _find_graph(bp, graph_name)
                lib = unreal.NodeAuthoringLibrary
                ok = lib.delete_node(graph, node_name)
                result["success"] = bool(ok)
                if not ok:
                    result["error"] = f"delete_node failed: node '{{node_name}}' not found in '{{graph_name}}'"
                else:
                    result["details"] = f"Node '{{node_name}}' deleted"

        elif operation == "set_function_ref":
            node_name    = params.get("node_name", "")
            member_name  = params.get("member_name", "")
            self_context = bool(params.get("self_context", True))
            member_parent = params.get("member_parent", "")
            if not (node_name and member_name):
                result["error"] = "set_function_ref: node_name and member_name required"
            else:
                graph = _find_graph(bp, graph_name)
                lib = unreal.NodeAuthoringLibrary
                node = lib.find_node_by_name(graph, node_name)
                if not node:
                    result["error"] = f"Node '{{node_name}}' not found in graph '{{graph_name}}'"
                else:
                    ok = lib.set_call_function_reference(node, member_name, self_context, member_parent)
                    result["success"] = bool(ok)
                    if not ok:
                        result["error"] = "set_call_function_reference returned False"
                    else:
                        result["details"] = f"Function ref set to {{member_name}}"

        elif operation == "set_variable_ref":
            node_name   = params.get("node_name", "")
            var_name    = params.get("variable_name", "")
            var_guid    = params.get("var_guid", "")
            self_ctx    = bool(params.get("self_context", True))
            if not (node_name and var_name):
                result["error"] = "set_variable_ref: node_name and variable_name required"
            else:
                graph = _find_graph(bp, graph_name)
                lib = unreal.NodeAuthoringLibrary
                node = lib.find_node_by_name(graph, node_name)
                if not node:
                    result["error"] = f"Node '{{node_name}}' not found"
                else:
                    ok = lib.set_variable_reference(node, var_name, var_guid, self_ctx)
                    result["success"] = bool(ok)
                    if not ok:
                        result["error"] = "set_variable_reference returned False (node must be VariableGet or VariableSet)"
                    else:
                        result["details"] = f"Variable ref set to {{var_name}}"

        elif operation == "list_nodes":
            graph = _find_graph(bp, graph_name)
            lib = unreal.NodeAuthoringLibrary
            names_str = lib.list_node_names(graph)
            node_names = names_str.split() if names_str else []
            annotations = {{}}
            try:
                import json as _json
                gn_str = lib.get_graph_nodes(bp, graph_name)
                gn_data = _json.loads(gn_str)
                for _n in gn_data.get("nodes", []):
                    _nname = _n.get("name", "")
                    _title = _n.get("title", "")
                    if _nname and _title and _nname.startswith("K2Node_Event"):
                        annotations[_nname] = _title
            except Exception as _e:
                annotations["_error"] = str(_e)
            result["success"] = True
            result["details"] = {{"node_names": node_names, "annotations": annotations}}

        elif operation == "get_graph_nodes":
            import json as _json
            lib = unreal.NodeAuthoringLibrary
            gn_str = lib.get_graph_nodes(bp, graph_name)
            result["success"] = True
            result["details"] = _json.loads(gn_str)

        elif operation == "set_custom_event_name":
            node_name  = params.get("node_name", "")
            event_name = params.get("event_name", "")
            if not (node_name and event_name):
                result["error"] = "set_custom_event_name: node_name and event_name required"
            else:
                graph = _find_graph(bp, graph_name)
                lib = unreal.NodeAuthoringLibrary
                node = lib.find_node_by_name(graph, node_name)
                if not node:
                    result["error"] = f"Node '{{node_name}}' not found"
                else:
                    ok = lib.set_custom_event_name(node, event_name)
                    result["success"] = bool(ok)
                    if not ok:
                        result["error"] = "set_custom_event_name returned False (node must be CustomEvent)"
                    else:
                        result["details"] = f"Custom event renamed to '{{event_name}}'"

        elif operation == "add_call":
            member_name   = params.get("member_name", "")
            member_parent = params.get("member_parent", "")
            self_ctx      = bool(params.get("self_context", True))
            if not member_name:
                result["error"] = "add_call: member_name required"
            else:
                graph    = _find_graph(bp, graph_name)
                lib      = unreal.NodeAuthoringLibrary
                call_cls = unreal.load_class(None, '/Script/BlueprintGraph.K2Node_CallFunction')
                if not call_cls:
                    result["error"] = "Could not load K2Node_CallFunction class"
                else:
                    nn = lib.add_node_to_graph(graph, call_cls, node_x, node_y)
                    if not nn:
                        result["error"] = "add_node_to_graph returned empty name"
                    else:
                        ok = lib.set_call_function_reference(
                            lib.find_node_by_name(graph, nn), member_name, self_ctx, member_parent
                        )
                        result["success"] = bool(ok)
                        if ok:
                            result["details"] = {{"node_name": nn}}
                        else:
                            result["error"] = f"set_call_function_reference failed for '{{member_name}}'"

        elif operation == "add_var_get":
            var_name = params.get("variable_name", "")
            if not var_name:
                result["error"] = "add_var_get: variable_name required"
            else:
                graph   = _find_graph(bp, graph_name)
                lib     = unreal.NodeAuthoringLibrary
                get_cls = unreal.load_class(None, '/Script/BlueprintGraph.K2Node_VariableGet')
                if not get_cls:
                    result["error"] = "Could not load K2Node_VariableGet class"
                else:
                    nn = lib.add_node_to_graph(graph, get_cls, node_x, node_y)
                    if not nn:
                        result["error"] = "add_node_to_graph returned empty name"
                    else:
                        ok = lib.set_variable_reference(
                            lib.find_node_by_name(graph, nn), var_name, "", True
                        )
                        result["success"] = bool(ok)
                        if ok:
                            result["details"] = {{"node_name": nn}}
                        else:
                            result["error"] = f"set_variable_reference failed for '{{var_name}}'"

        elif operation == "add_var_set":
            var_name = params.get("variable_name", "")
            if not var_name:
                result["error"] = "add_var_set: variable_name required"
            else:
                graph   = _find_graph(bp, graph_name)
                lib     = unreal.NodeAuthoringLibrary
                set_cls = unreal.load_class(None, '/Script/BlueprintGraph.K2Node_VariableSet')
                if not set_cls:
                    result["error"] = "Could not load K2Node_VariableSet class"
                else:
                    nn = lib.add_node_to_graph(graph, set_cls, node_x, node_y)
                    if not nn:
                        result["error"] = "add_node_to_graph returned empty name"
                    else:
                        ok = lib.set_variable_reference(
                            lib.find_node_by_name(graph, nn), var_name, "", True
                        )
                        result["success"] = bool(ok)
                        if ok:
                            result["details"] = {{"node_name": nn}}
                        else:
                            result["error"] = f"set_variable_reference failed for '{{var_name}}'"

        elif operation == "add_custom_event":
            event_name = params.get("event_name", "")
            if not event_name:
                result["error"] = "add_custom_event: event_name required"
            else:
                graph   = _find_graph(bp, graph_name)
                lib     = unreal.NodeAuthoringLibrary
                evt_cls = unreal.load_class(None, '/Script/BlueprintGraph.K2Node_CustomEvent')
                if not evt_cls:
                    result["error"] = "Could not load K2Node_CustomEvent class"
                else:
                    nn = lib.add_node_to_graph(graph, evt_cls, node_x, node_y)
                    if not nn:
                        result["error"] = "add_node_to_graph returned empty name"
                    else:
                        ok = lib.set_custom_event_name(lib.find_node_by_name(graph, nn), event_name)
                        result["success"] = bool(ok)
                        if ok:
                            result["details"] = {{"node_name": nn}}
                        else:
                            result["error"] = f"set_custom_event_name failed for '{{event_name}}'"

        elif operation == "set_pin_default":
            node_name  = params.get("node_name", "")
            pin_name   = params.get("pin_name", "")
            pin_value  = str(params.get("value", ""))
            if not node_name or not pin_name:
                result["error"] = "set_pin_default: node_name and pin_name required"
            else:
                graph = _find_graph(bp, graph_name)
                lib   = unreal.NodeAuthoringLibrary
                node  = lib.find_node_by_name(graph, node_name)
                if not node:
                    result["error"] = f"Node '{{node_name}}' not found in '{{graph_name}}'"
                else:
                    ok = lib.set_pin_default_value(node, pin_name, pin_value)
                    result["success"] = bool(ok)
                    if not ok:
                        result["error"] = f"set_pin_default_value returned False (pin '{{pin_name}}' not found or not input)"

        elif operation == "list_pins":
            node_name = params.get("node_name", "")
            if not node_name:
                result["error"] = "list_pins: params.node_name required"
            else:
                graph = _find_graph(bp, graph_name)
                lib = unreal.NodeAuthoringLibrary
                node = lib.find_node_by_name(graph, node_name)
                if not node:
                    result["error"] = f"Node '{{node_name}}' not found in graph '{{graph_name}}'"
                else:
                    pins_str = lib.list_node_pins(node)
                    pins = []
                    for tok in (pins_str or "").split():
                        if ':' in tok:
                            d, n = tok.split(':', 1)
                            pins.append({{"direction": d, "name": n}})
                    result["success"] = True
                    result["details"] = {{"node": node_name, "pins": pins, "raw": pins_str}}

        elif operation == "compile_and_check":
            import glob as _glob, os as _os
            # Capture log position before compile so we only scan new lines.
            _log_dir = unreal.Paths.project_log_dir()
            _logs = sorted(_glob.glob(_log_dir + '*.log'), key=_os.path.getmtime, reverse=True)
            _pre_pos = _os.path.getsize(_logs[0]) if _logs else 0
            _log_file = _logs[0] if _logs else None

            compile_errors = []
            try:
                unreal.BlueprintEditorLibrary.compile_blueprint(bp)
                has_class = bp.generated_class() is not None
                status_str = "compiled" if has_class else "error"
            except Exception as ce:
                status_str = "error"
                compile_errors.append(str(ce))

            # Scan new log lines for compile errors on this asset.
            # UE marks generated_class non-null even with compile errors, so the
            # exception check above is insufficient. The 'AssetLog'/'Compiler'
            # filter was wrong — those are Message Log UI categories, not output
            # log prefixes. Output log uses 'LogBlueprint: Error: ...' format.
            _bp_name = asset_path.split('/')[-1]
            if _log_file and _os.path.exists(_log_file):
                try:
                    with open(_log_file, 'r', encoding='utf-8', errors='replace') as _lf:
                        _lf.seek(_pre_pos)
                        _new_lines = _lf.read().splitlines()
                    for _line in _new_lines:
                        if 'Error:' in _line and _bp_name in _line:
                            compile_errors.append(_line.strip())
                except Exception as _le:
                    compile_errors.append("[log scan failed: " + str(_le) + "]")
            elif not _log_file:
                compile_errors.append("[no log file found — compile errors may be undetected]")

            ok = status_str != "error" and not compile_errors
            if ok:
                unreal.EditorAssetLibrary.save_loaded_asset(bp)
            result["success"] = ok
            details = {{"compile_status": status_str}}
            if compile_errors:
                details["errors"] = compile_errors
                details["hint"] = f"{{len(compile_errors)}} blueprint compiler error(s) found."
            else:
                details["hint"] = "Clean compile. Asset saved."
            result["details"] = details

        elif operation == "add_event_override":
            func_name   = params.get("function_name", "")
            iface_path  = params.get("interface_path", "")
            if not func_name:
                result["error"] = "add_event_override: function_name required"
            else:
                graph = _find_graph(bp, graph_name)
                lib = unreal.NodeAuthoringLibrary
                node_cls = unreal.load_class(None, '/Script/BlueprintGraph.K2Node_Event')
                node_name = lib.add_node_to_graph(graph, node_cls, node_x, node_y)
                if not node_name:
                    result["error"] = "add_event_override: failed to create K2Node_Event"
                else:
                    node = lib.find_node_by_name(graph, node_name)
                    ok = lib.configure_event_node(node, func_name, True, iface_path)
                    if ok:
                        result["success"] = True
                        result["details"] = {{"node_name": node_name, "function": func_name}}
                    else:
                        result["error"] = f"configure_event_node failed for '{{func_name}}'"

        elif operation == "add_interface":
            iface_path = params.get("interface_path", "")
            if not iface_path:
                result["error"] = "add_interface: params.interface_path required (full _C path, e.g. '/Game/BPI_Interactable.BPI_Interactable_C')"
            else:
                lib = unreal.NodeAuthoringLibrary
                ok = lib.implement_interface(bp, iface_path)
                if ok:
                    unreal.BlueprintEditorLibrary.compile_blueprint(bp)
                    unreal.EditorAssetLibrary.save_loaded_asset(bp)
                    result["success"] = True
                    result["details"] = f"Interface implemented: {{iface_path}}"
                else:
                    result["error"] = f"implement_interface failed — check path and that it is a Blueprint Interface"

        elif operation == "add_function_pin":
            func_name = params.get("function_name", "")
            pin_name  = params.get("pin_name", "")
            pin_type  = params.get("pin_type", "bool")
            is_input  = bool(params.get("is_input", True))
            if not func_name or not pin_name:
                result["error"] = "add_function_pin: function_name and pin_name required"
            else:
                graph = unreal.find_object(bp, func_name)
                if not graph:
                    result["error"] = f"Function graph '{{func_name}}' not found — add_function first"
                else:
                    lib = unreal.NodeAuthoringLibrary
                    # Output pins require a K2Node_FunctionResult node. Auto-create
                    # one if it doesn't exist yet (add_function doesn't place it).
                    if not is_input:
                        result_cls = unreal.load_class(None, '/Script/BlueprintGraph.K2Node_FunctionResult')
                        has_result = any(
                            type(n).__name__ == 'K2Node_FunctionResult'
                            for n in graph.nodes
                        ) if hasattr(graph, 'nodes') else False
                        if result_cls and not has_result:
                            lib.add_node_to_graph(graph, result_cls, 500, 0)
                    ok = lib.add_function_pin(graph, pin_name, pin_type, is_input)
                    if ok:
                        result["success"] = True
                        direction = "input" if is_input else "output"
                        result["details"] = f"Pin '{{pin_name}}' ({{pin_type}}, {{direction}}) added to '{{func_name}}'"
                        result["warning"] = (
                            f"Existing K2Node_CallFunction nodes referencing '{{func_name}}' will NOT "
                            "pick up this new pin after compile. Delete and re-add each call site to refresh pin lists."
                        )
                    else:
                        node_type = "FunctionEntry" if is_input else "FunctionResult"
                        result["error"] = f"add_function_pin failed — {{node_type}} node not found in '{{func_name}}'"

        elif operation == "add_imc_mapping":
            imc_path = params.get("imc_path", "")
            ia_path  = params.get("ia_path", "")
            key_name = params.get("key", "")
            if not (imc_path and ia_path and key_name):
                result["error"] = "add_imc_mapping: imc_path, ia_path, and key required"
            else:
                imc = unreal.load_asset(imc_path)
                ia  = unreal.load_asset(ia_path)
                if not imc:
                    result["error"] = f"Could not load IMC: {{imc_path}}"
                elif not ia:
                    result["error"] = f"Could not load InputAction: {{ia_path}}"
                else:
                    _key = unreal.Key()
                    _key.set_editor_property('KeyName', key_name)
                    imc.map_key(ia, _key)
                    unreal.EditorAssetLibrary.save_loaded_asset(imc)
                    result["success"] = True
                    result["details"] = f"Mapped {{key_name}} -> {{ia_path}} in {{imc_path}}"

        elif operation == "configure_eia_node":
            node_name = params.get("node_name", "")
            ia_path   = params.get("ia_path", "")
            if not (node_name and ia_path):
                result["error"] = "configure_eia_node: node_name and ia_path required"
            else:
                ia = unreal.load_asset(ia_path)
                if not ia:
                    result["error"] = f"Could not load InputAction: {{ia_path}}"
                else:
                    graph = _find_graph(bp, graph_name)
                    lib = unreal.NodeAuthoringLibrary
                    node = lib.find_node_by_name(graph, node_name)
                    if not node:
                        result["error"] = f"Node not found: {{node_name}}"
                    else:
                        ok = lib.configure_enhanced_input_action_node(node, ia)
                        if ok:
                            result["success"] = True
                            result["details"] = f"Set InputAction {{ia_path}} on {{node_name}}"
                        else:
                            result["error"] = f"configure_enhanced_input_action_node returned false — node may not be K2Node_EnhancedInputAction"

        else:
            ops = ("create_bp, create_bpi, create_ia, create_imc, "
                   "add_function, remove_function, rename_function, add_variable, "
                   "set_variable_flags, reparent, remove_unused, list_components, add_component, "
                   "add_comment, compile, compile_and_check, custom_python, "
                   "add_interface, add_function_pin, add_imc_mapping, configure_eia_node, "
                   "add_event_override, list_pins, set_pin_default, "
                   "set_component_property, get_collision_profile, "
                   "add_node, connect_pins, disconnect_pins, delete_node, "
                   "set_function_ref, set_variable_ref, "
                   "list_nodes, get_graph_nodes, set_custom_event_name, "
                   "add_call, add_var_get, add_var_set, add_custom_event")
            result["error"] = f"Unknown operation '{{operation}}'. Supported: {{ops}}"

except Exception as e:
    result["error"] = str(e)
finally:
    if _autosave_cfg is not None and _autosave_was_on is not None:
        try:
            _autosave_cfg.set_editor_property('auto_save_enabled', _autosave_was_on)
        except Exception:
            pass

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2, default=str)
if result["success"]:
    unreal.log("MCP_BP_WRITE: ok | " + str(result.get("details", ""))[:120])
else:
    unreal.log_error("MCP_BP_WRITE Error: " + str(result.get("error", "unknown")))
"""


_MAT_READ_SCRIPT = """\
import unreal, json, os

OUTPUT = r"{output}"
asset_path = {asset_path}

result = {{"asset_path": asset_path, "errors": [], "t3d_exported": False}}

mat = unreal.load_asset(asset_path)
if not mat or not isinstance(mat, (unreal.Material, unreal.MaterialInstance, unreal.MaterialInstanceConstant, unreal.MaterialInstanceDynamic)):
    result["errors"].append("Could not load material: " + asset_path)
else:
    t3d_path = OUTPUT.replace(".json", ".t3d")
    try:
        task = unreal.AssetExportTask()
        task.set_editor_property("object", mat)
        task.set_editor_property("filename", t3d_path)
        task.set_editor_property("automated", True)
        task.set_editor_property("replace_identical", True)
        success = unreal.Exporter.run_asset_export_task(task)
        result["t3d_exported"] = bool(success)
        result["t3d_path"] = t3d_path
        if not success:
            result["errors"].append("Exporter.run_asset_export_task returned False")
    except Exception as e:
        result["errors"].append("Export: " + str(e))

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2, default=str)
unreal.log("MCP_MAT_READ: done -> " + OUTPUT)
"""


def _expr_name_from_ref(ref: str) -> str:
    """Extract node name from 'TypePath'Outer:NodeName'' style reference."""
    m = re.search(r":(\w+)'\"?\s*$", ref)
    if m:
        return m.group(1)
    m = re.search(r"'([^']+)'", ref)
    if m:
        parts = m.group(1).split(":")
        return parts[-1] if parts else ref
    return ref


def _parse_material_t3d(t3d_text: str) -> dict:
    """Parse a UE Material T3D export into nodes+connections dict."""
    nodes: dict[str, dict] = {}
    output_connections: list[dict] = []
    errors: list[str] = []

    # Pass 1 — split into top-level named sub-objects (definition blocks)
    block_re = re.compile(
        r'Begin Object Name="(\w+)"[^\n]*\n(.*?)End Object',
        re.DOTALL
    )
    for m in block_re.finditer(t3d_text):
        name = m.group(1)
        body = m.group(2)

        # Skip the EditorOnlyData structural block (handle separately below)
        if "EditorOnlyData" in name:
            continue

        cls_m = re.search(r'Begin Object Class=[^\s]*/Engine\.(\w+)\s+Name="' + re.escape(name) + '"', t3d_text)
        cls = cls_m.group(1) if cls_m else "Unknown"

        # Skip comment nodes and thumbnails
        if cls in ("MaterialExpressionComment", "SceneThumbnailInfoWithPrimitive"):
            continue

        # Friendly title from class name
        title = cls.replace("MaterialExpression", "")

        x_m = re.search(r'MaterialExpressionEditorX\s*=\s*(-?\d+)', body)
        y_m = re.search(r'MaterialExpressionEditorY\s*=\s*(-?\d+)', body)
        guid_m = re.search(r'MaterialExpressionGuid\s*=\s*([0-9A-Fa-f]{32})', body)

        node: dict = {
            "name": name,
            "title": title,
            "class": cls,
            "x": int(x_m.group(1)) if x_m else 0,
            "y": int(y_m.group(1)) if y_m else 0,
            "guid": guid_m.group(1) if guid_m else "",
            "inputs": [],
            "params": {},
        }

        # Extract input connections — lines like: InputName=(Expression="Type'Outer:NodeName'",...)
        # Also handles FunctionInputs array items
        conn_re = re.compile(
            r'(?:^|\s)(\w+)\s*=\s*\((?:[^)]*,\s*)?Expression\s*=\s*"([^"]+)"',
            re.MULTILINE
        )
        for cm in conn_re.finditer(body):
            input_name = cm.group(1)
            # Skip array items and Material= reference
            if input_name in ("Material",):
                continue
            from_node = _expr_name_from_ref(cm.group(2))
            node["inputs"].append({"pin": input_name, "from_node": from_node})

        # Also capture FunctionInputs(N)=(ExpressionInputId=...,Input=(Expression="...",InputName="..."))
        fi_re = re.compile(
            r'FunctionInputs\(\d+\)=\(.*?Input=\((?:.*?)Expression="([^"]+)".*?InputName="([^"]+)"',
            re.DOTALL
        )
        for fi in fi_re.finditer(body):
            from_node = _expr_name_from_ref(fi.group(1))
            input_name = fi.group(2)
            node["inputs"].append({"pin": input_name, "from_node": from_node})

        # Parameter nodes: grab ParameterName, DefaultValue
        pname_m = re.search(r'ParameterName\s*=\s*"([^"]*)"', body)
        if pname_m:
            node["params"]["ParameterName"] = pname_m.group(1)
        defval_m = re.search(r'DefaultValue\s*=\s*([^\n,\)]+)', body)
        if defval_m:
            node["params"]["DefaultValue"] = defval_m.group(1).strip()

        # Texture reference
        tex_m = re.search(r'Texture\s*=\s*"([^"]+)"', body)
        if tex_m:
            node["params"]["Texture"] = tex_m.group(1)

        # MaterialFunction reference
        mf_m = re.search(r'MaterialFunction\s*=\s*"([^"]+)"', body)
        if mf_m:
            node["params"]["MaterialFunction"] = mf_m.group(1)

        nodes[name] = node

    # Pass 2 — parse MaterialEditorOnlyData for output slot connections
    eo_m = re.search(r'Begin Object Name="[^"]*EditorOnlyData[^"]*".*?End Object', t3d_text, re.DOTALL)
    if eo_m:
        eo_body = eo_m.group(0)
        slot_re = re.compile(
            r'^      (\w+)=\(.*?Expression\s*=\s*"([^"]+)"',
            re.MULTILINE
        )
        for sm in slot_re.finditer(eo_body):
            slot = sm.group(1)
            from_node = _expr_name_from_ref(sm.group(2))
            output_connections.append({"slot": slot, "from_node": from_node})

    return {
        "nodes": list(nodes.values()),
        "output_connections": output_connections,
        "errors": errors,
    }


def _format_material_flow(parsed: dict) -> str:
    """Format parsed material data into a readable text representation."""
    nodes = parsed.get("nodes", [])
    output_connections = parsed.get("output_connections", [])
    lines: list[str] = []

    lines.append(f"Material Graph — {len(nodes)} expression nodes\n")

    if output_connections:
        lines.append("Output Slots:")
        for oc in output_connections:
            lines.append(f"  {oc['slot']}  ←  {oc['from_node']}")
        lines.append("")

    lines.append("Nodes:")
    for n in nodes:
        title = n["title"]
        pname = n["params"].get("ParameterName", "")
        if pname:
            title += f' "{pname}"'
        mf = n["params"].get("MaterialFunction", "")
        if mf:
            short_mf = mf.split("/")[-1].split(".")[0]
            title += f" [{short_mf}]"
        tex = n["params"].get("Texture", "")
        if tex:
            short_tex = tex.split("/")[-1].split(".")[0].rstrip("'\"")
            title += f" [{short_tex}]"

        inp_strs = [f"{i['pin']}←{i['from_node']}" for i in n["inputs"]]
        inp_part = "  inputs: " + ", ".join(inp_strs) if inp_strs else ""
        lines.append(f"  {n['name']}  ({title})  @({n['x']},{n['y']}){inp_part}")

    if parsed.get("errors"):
        lines.append("\nErrors: " + "; ".join(parsed["errors"]))

    return "\n".join(lines)


def tool_material_read(asset_path: str) -> str:
    """Read and display a material's node graph via T3D export."""
    if not is_unreal_running():
        return "Unreal Editor not reachable."

    script = _MAT_READ_SCRIPT.format(
        output=BP_TEMP_OUTPUT_FWD,
        asset_path=json.dumps(asset_path),
    )
    data = _run_py_tool(script)
    if data is None:
        return "Script failed — is Python Script Plugin enabled?"
    if data.get("errors"):
        return "Export errors: " + "; ".join(data["errors"])
    if not data.get("t3d_exported"):
        return "T3D export did not succeed."

    t3d_path = data.get("t3d_path", "")
    if not t3d_path or not os.path.exists(t3d_path):
        return f"T3D file not found: {t3d_path}"

    try:
        t3d_text = open(t3d_path, "r", encoding="utf-8", errors="replace").read()
    except Exception as e:
        return f"Could not read T3D file: {e}"

    parsed = _parse_material_t3d(t3d_text)
    return _format_material_flow(parsed)


_SCRIPT_FILE = os.path.abspath(__file__)
_SCRIPT_MTIME = 0.0

def _maybe_reload_write_script():
    """Re-read _BP_WRITE_SCRIPT from disk if the file has changed since last load."""
    global _BP_WRITE_SCRIPT, _SCRIPT_MTIME
    try:
        mtime = os.path.getmtime(_SCRIPT_FILE)
        if mtime <= _SCRIPT_MTIME:
            return
        src = open(_SCRIPT_FILE, encoding='utf-8').read()
        sm = '_BP_WRITE_SCRIPT = """\\\n'
        em = '\n"""'
        a = src.index(sm) + len(sm)
        b = src.index(em, a)
        _BP_WRITE_SCRIPT = src[a:b]
        _SCRIPT_MTIME = mtime
    except Exception:
        pass  # keep existing script on failure


def _bp_write_node_raw(
    asset_path: str,
    operation_type: str,
    graph_name: str = "EventGraph",
    node_x: int = 0,
    node_y: int = 0,
    params: dict | None = None
) -> dict | None:
    """Run a bp_write_node operation and return the raw result dict (or None on script failure)."""
    _maybe_reload_write_script()
    if params is None:
        params = {}
    if isinstance(params, str):
        params, _ = json.JSONDecoder().raw_decode(params.strip())
    os.makedirs(os.path.dirname(BP_TEMP_PARAMS), exist_ok=True)
    with open(BP_TEMP_PARAMS, "w", encoding="utf-8") as f:
        json.dump(params, f)
    script = _BP_WRITE_SCRIPT.format(
        output=BP_TEMP_OUTPUT_FWD, params_file=BP_TEMP_PARAMS_FWD, asset_path=json.dumps(asset_path), graph_name=json.dumps(graph_name),
        operation_type=json.dumps(operation_type), node_x=node_x, node_y=node_y
    )
    return _run_py_tool(script)


def tool_bp_write_node(
    asset_path: str,
    operation_type: str,
    graph_name: str = "EventGraph",
    node_x: int = 0,
    node_y: int = 0,
    params: dict | None = None
) -> str:
    if not is_unreal_running():
        return "Unreal Editor not reachable."
    data = _bp_write_node_raw(asset_path, operation_type, graph_name, node_x, node_y, params)
    if data is None:
        return "Script failed — is Python Script Plugin enabled?"
    return _format_bp_write_result(data)


def _format_bp_write_result(data: dict) -> str:
    """Render bp_write_node result, surfacing stdout / stderr / traceback /
    type-mismatch warnings / verify errors that earlier got dropped silently."""
    lines = []
    if data.get("success"):
        lines.append(f"Success: {data.get('details', 'done')}")
    else:
        lines.append(f"Failed: {data.get('error', 'unknown')}")
    if data.get("warning"):
        lines.append(f"Warning: {data['warning']}")
    if data.get("compile_status"):
        lines.append(f"Compile status: {data['compile_status']}")
    if data.get("actual_type"):
        lines.append(f"Verified CDO type: {data['actual_type']}")
    if data.get("verify_error"):
        lines.append(f"Verify: {data['verify_error']}")
    if data.get("stdout"):
        lines.append("--- stdout ---")
        lines.append(data["stdout"].rstrip())
    if data.get("stderr"):
        lines.append("--- stderr ---")
        lines.append(data["stderr"].rstrip())
    if data.get("traceback"):
        lines.append("--- traceback ---")
        lines.append(data["traceback"].rstrip())
    if not data.get("success") and not data.get("traceback"):
        lines.append(json.dumps(data, indent=2))
    return "\n".join(lines)


def _resolve_aliases(params: dict, alias_map: dict) -> dict:
    """Replace '@alias' string values in params with stored node names."""
    if not alias_map or not params:
        return params
    out = {}
    for k, v in params.items():
        if isinstance(v, str) and v.startswith('@') and v[1:] in alias_map:
            out[k] = alias_map[v[1:]]
        elif isinstance(v, dict):
            out[k] = _resolve_aliases(v, alias_map)
        else:
            out[k] = v
    return out


def tool_bp_write_batch(asset_path: str, ops: list, graph_name: str = "EventGraph") -> str:
    """Execute a sequence of bp_write_node operations in one call.

    Each op dict: {op, graph_name?, x?, y?, params?, alias?, stop_on_error?}
    - alias: if set and the op returns a node_name, stores it so later ops can reference it as '@alias'
    - stop_on_error: defaults True — aborts the batch on first failure

    Example: add two nodes then wire them:
      ops=[
        {"op":"add_node","params":{"node_class":"...K2Node_IfThenElse"},"x":0,"y":0,"alias":"branch"},
        {"op":"connect_pins","params":{"from_node":"@myEvent","from_pin":"then","to_node":"@branch","to_pin":"execute"}}
      ]
    """
    if not is_unreal_running():
        return "Unreal Editor not reachable."

    alias_map: dict[str, str] = {}
    all_results: list[dict] = []

    if isinstance(ops, str):
        ops = json.loads(ops)

    for i, op_spec in enumerate(ops):
        if isinstance(op_spec, str):
            op_spec = json.loads(op_spec)
        op_type     = op_spec.get("op", "")
        raw_params  = op_spec.get("params") or {}
        alias       = op_spec.get("alias")
        x           = op_spec.get("x", 0)
        y           = op_spec.get("y", 0)
        gname       = op_spec.get("graph_name", graph_name)
        stop_on_err = op_spec.get("stop_on_error", True)

        resolved = _resolve_aliases(raw_params, alias_map)
        data = _bp_write_node_raw(asset_path, op_type, gname, x, y, resolved)
        if data is None:
            data = {"success": False, "error": "Script failed (Python plugin unavailable?)"}

        entry: dict = {"i": i, "op": op_type}
        if alias:
            entry["alias"] = alias
        entry["ok"] = bool(data.get("success"))
        if not entry["ok"]:
            entry["error"] = data.get("error", "unknown")
        elif data.get("details"):
            entry["details"] = data["details"]

        # Store alias → node_name so later ops can reference via @alias
        if alias and data.get("success"):
            details = data.get("details")
            if isinstance(details, dict) and "node_name" in details:
                alias_map[alias] = details["node_name"]
                entry["node_name"] = details["node_name"]

        all_results.append(entry)

        if not entry["ok"] and stop_on_err:
            entry["batch_stopped"] = True
            break

    succeeded = sum(1 for r in all_results if r["ok"])
    total_run  = len(all_results)
    total_ops  = len(ops)
    lines = [f"Batch {asset_path}: {succeeded}/{total_ops} ops OK (ran {total_run})"]
    for r in all_results:
        alias_str = f" [{r['alias']}={r.get('node_name','?')}]" if r.get("alias") else ""
        status    = "OK" if r["ok"] else f"FAIL: {r.get('error','?')}"
        stopped   = " ← stopped" if r.get("batch_stopped") else ""
        detail_inline = ""
        if r["ok"] and r.get("op") == "list_nodes" and isinstance(r.get("details"), dict):
            d = r["details"]
            detail_inline = f" → {d.get('node_names', [])}"
            if d.get("annotations"):
                detail_inline += f" | events: {d['annotations']}"
        lines.append(f"  [{r['i']}] {r['op']}{alias_str}: {status}{detail_inline}{stopped}")

    return "\n".join(lines)


# ── Asset discovery tools ────────────────────────────────────────────────────

_FIND_ASSETS_SCRIPT = """\
import unreal, json

OUTPUT = r"{output}"
keyword = {keyword}
asset_class = {asset_class}

result = {{"keyword": keyword, "asset_class": asset_class, "assets": [], "errors": []}}

try:
    ar = unreal.AssetRegistryHelpers.get_asset_registry()
    _search_paths = ['/Game', '/HariCore', '/ShooterCore', '/LyraStarterGame']
    all_assets = ar.get_assets(unreal.ARFilter(package_paths=_search_paths, recursive_paths=True)) or []

    def _cls_name(a):
        try:
            return str(a.asset_class_path.asset_name)
        except Exception:
            return str(a.asset_class or '')

    if asset_class:
        cls_lower = asset_class.lower()
        all_assets = [a for a in all_assets if cls_lower in _cls_name(a).lower()]
    kl = keyword.lower()

    for ad in all_assets:
        name = str(ad.asset_name)
        if not keyword or kl in name.lower():
            obj_path = str(ad.package_name) + '.' + name
            result["assets"].append({{"name": name, "path": obj_path, "class": _cls_name(ad)}})

    result["assets"].sort(key=lambda x: (0 if x["name"].lower() == kl else 1, x["name"].lower()))
    result["assets"] = result["assets"][:60]

except Exception as e:
    result["errors"].append(str(e))

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2, default=str)
unreal.log("MCP_FIND_ASSETS: done -> " + OUTPUT)
"""


def tool_find_assets(keyword: str = "", asset_class: str = "") -> str:
    if not is_unreal_running():
        return "Unreal Editor not reachable. Use list_assets for offline file listing."

    data = _run_py_tool(_FIND_ASSETS_SCRIPT.format(
        output=BP_TEMP_OUTPUT_FWD, keyword=json.dumps(keyword), asset_class=json.dumps(asset_class)
    ))
    if data is None:
        return "Script failed — is Python Script Plugin enabled?"
    assets = data.get("assets", [])
    if not assets:
        desc = f"'{keyword}'" if keyword else "(all)"
        cls_desc = f" class={asset_class}" if asset_class else ""
        msg = f"No assets found matching {desc}{cls_desc}."
        if data.get("errors"):
            msg += "\nErrors: " + "; ".join(data["errors"])
        return msg
    desc = f"'{keyword}'" if keyword else "(all)"
    cls_desc = f" [class: {asset_class}]" if asset_class else ""
    lines = [f"Assets matching {desc}{cls_desc} — {len(assets)} results\n"]
    for a in assets:
        lines.append(f"  {a['path']:<64}  [{a['class']}]")
    if data.get("errors"):
        lines.append("\nErrors: " + "; ".join(data["errors"]))
    return "\n".join(lines)


_GET_REFERENCES_SCRIPT = """\
import unreal, json

OUTPUT = r"{output}"
asset_path = r"{asset_path}"

# Package path = object path without the .AssetName suffix
pkg_path = asset_path.split(".")[0] if "." in asset_path else asset_path

result = {{"asset": asset_path, "package": pkg_path, "dependencies": [], "referencers": [], "errors": []}}

try:
    ar = unreal.AssetRegistryHelpers.get_asset_registry()
    opts = unreal.AssetRegistryDependencyOptions()
    opts.include_hard_package_references = True
    opts.include_soft_package_references = True
    opts.include_searchable_names = False
    opts.include_soft_management_references = False
    opts.include_hard_management_references = False

    result["dependencies"] = sorted([str(d) for d in ar.get_dependencies(pkg_path, opts)])
    result["referencers"] = sorted([str(r) for r in ar.get_referencers(pkg_path, opts)])

except Exception as e:
    result["errors"].append(str(e))

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2, default=str)
unreal.log("MCP_GET_REFS: done -> " + OUTPUT)
"""


def tool_get_asset_references(asset_path: str) -> str:
    if not is_unreal_running():
        return "Unreal Editor not reachable."

    data = _run_py_tool(_GET_REFERENCES_SCRIPT.format(output=BP_TEMP_OUTPUT_FWD, asset_path=asset_path))
    if data is None:
        return "Script failed — is Python Script Plugin enabled?"
    lines = [f"References for: {data.get('asset', asset_path)}"]
    deps = data.get("dependencies", [])
    refs = data.get("referencers", [])
    lines.append(f"\nDEPENDS ON ({len(deps)}) — this asset uses these:")
    for d in deps:
        lines.append(f"  {d}")
    if not deps:
        lines.append("  (none)")
    lines.append(f"\nREFERENCED BY ({len(refs)}) — these assets use it:")
    for r in refs:
        lines.append(f"  {r}")
    if not refs:
        lines.append("  (none)")
    if data.get("errors"):
        lines.append("\nErrors: " + "; ".join(data["errors"]))
    return "\n".join(lines)


_GET_INPUT_MAPPINGS_SCRIPT = """\
import unreal, json

OUTPUT = r"{output}"
keyword = {keyword}

result = {{"contexts": [], "errors": []}}

try:
    ar = unreal.AssetRegistryHelpers.get_asset_registry()
    _search_paths = ['/Game', '/HariCore', '/ShooterCore', '/LyraStarterGame']
    all_assets = ar.get_assets(unreal.ARFilter(package_paths=_search_paths, recursive_paths=True)) or []

    def _cls_name(a):
        try:
            return str(a.asset_class_path.asset_name)
        except Exception:
            return str(a.asset_class or '')

    imc_assets = [a for a in all_assets if "InputMappingContext" in _cls_name(a)]

    for ad in imc_assets:
        ctx_name = str(ad.asset_name)
        if keyword and keyword.lower() not in ctx_name.lower():
            continue

        pkg_path = str(ad.package_name)
        ctx = {{"name": ctx_name, "path": pkg_path, "mappings": [], "error": None}}

        try:
            imc = unreal.load_asset(pkg_path)
            if imc:
                try:
                    mappings = imc.get_editor_property("mappings")
                except Exception:
                    mappings = []

                for m in mappings:
                    try:
                        action = m.get_editor_property("action")
                        action_name = action.get_name() if action else "None"
                        k = m.get_editor_property("key")
                        key_str = str(k.key_name) if hasattr(k, "key_name") else str(k)
                        ctx["mappings"].append({{"action": action_name, "keys": [key_str]}})
                    except Exception as me:
                        ctx["mappings"].append({{"parse_error": str(me)}})
        except Exception as le:
            ctx["error"] = str(le)

        result["contexts"].append(ctx)

except Exception as e:
    result["errors"].append(str(e))

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2, default=str)
unreal.log("MCP_INPUT_MAPS: done -> " + OUTPUT)
"""


def tool_get_input_mappings(keyword: str = "") -> str:
    if not is_unreal_running():
        return "Unreal Editor not reachable."

    data = _run_py_tool(_GET_INPUT_MAPPINGS_SCRIPT.format(output=BP_TEMP_OUTPUT_FWD, keyword=json.dumps(keyword)))
    if data is None:
        return "Script failed — is Python Script Plugin enabled?"
    contexts = data.get("contexts", [])
    if not contexts:
        msg = "No InputMappingContext assets found."
        if data.get("errors"):
            msg += "\nErrors: " + "; ".join(data["errors"])
        return msg
    lines = [f"Input Mapping Contexts — {len(contexts)} found\n"]
    for ctx in contexts:
        lines.append(f"── {ctx['name']}  ({ctx['path']})")
        if ctx.get("error"):
            lines.append(f"  ! Load error: {ctx['error']}")
            continue
        mappings = ctx.get("mappings", [])
        if not mappings:
            lines.append("  (no mappings)")
        else:
            lines.append(f"  {'Action':<36} Keys")
            lines.append("  " + "─" * 64)
            for m in mappings:
                if "parse_error" in m:
                    lines.append(f"  ! {m['parse_error']}")
                    continue
                keys = ", ".join(m.get("keys", []))
                lines.append(f"  {m.get('action', '?'):<36} {keys}")
        lines.append("")
    if data.get("errors"):
        lines.append("Errors: " + "; ".join(data["errors"]))
    return "\n".join(lines)


# ── Level Actors ────────────────────────────────────────────────────────────

_LEVEL_ACTORS_SCRIPT = """\
import unreal, json

OUTPUT = r"{output}"
operation = {operation}
params = json.loads({params_json!r})

result = {{"success": False, "details": None, "error": None, "actors": []}}

try:
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)

    if operation == "list_actors":
        all_actors = subsystem.get_all_level_actors()
        actor_list = []
        for actor in all_actors[:200]:
            try:
                loc = actor.get_actor_location()
                rot = actor.get_actor_rotation()
                actor_list.append({{
                    "name": actor.get_name(),
                    "class": actor.get_class().get_name(),
                    "path": actor.get_path_name(),
                    "location": {{"x": round(loc.x, 1), "y": round(loc.y, 1), "z": round(loc.z, 1)}},
                    "rotation": {{"pitch": round(rot.pitch, 1), "roll": round(rot.roll, 1), "yaw": round(rot.yaw, 1)}}
                }})
            except Exception as ae:
                result["error"] = ("actor: " + str(ae)) if not result["error"] else result["error"]
        result["success"] = True
        result["actors"] = actor_list
        result["details"] = f"Listed {{len(actor_list)}} actors"

    elif operation == "spawn_actor":
        asset_path = params.get("asset_path", "")
        location_list = params.get("location", [0, 0, 0])
        rotation_list = params.get("rotation", [0, 0, 0])
        label = params.get("label", "")

        if not asset_path:
            result["error"] = "spawn_actor: asset_path is required"
        else:
            obj = unreal.load_asset(asset_path)
            if not obj:
                result["error"] = f"Could not load asset: {{asset_path}}"
            else:
                loc = unreal.Vector(location_list[0], location_list[1], location_list[2])
                rot = unreal.Rotator(rotation_list[0], rotation_list[1], rotation_list[2])
                spawned = subsystem.spawn_actor_from_object(obj, loc, rot)
                if spawned:
                    if label:
                        spawned.set_actor_label(label)
                    result["success"] = True
                    result["details"] = f"Spawned {{spawned.get_name()}} at {{asset_path}}"
                else:
                    result["error"] = "spawn_actor_from_object returned None"

    elif operation == "set_actor_transform":
        actor_label = params.get("actor_label", "")
        location_list = params.get("location")
        rotation_list = params.get("rotation")
        scale_list = params.get("scale")

        if not actor_label:
            result["error"] = "set_actor_transform: actor_label is required"
        else:
            all_actors = subsystem.get_all_level_actors()
            found = None
            for actor in all_actors:
                if actor.get_name() == actor_label or actor.get_actor_label() == actor_label:
                    found = actor
                    break

            if not found:
                result["error"] = f"Actor not found: {{actor_label}}"
            else:
                if location_list:
                    loc = unreal.Vector(location_list[0], location_list[1], location_list[2])
                    found.set_actor_location(loc, False, False)
                if rotation_list:
                    rot = unreal.Rotator(rotation_list[0], rotation_list[1], rotation_list[2])
                    found.set_actor_rotation(rot, False)
                if scale_list:
                    scale = unreal.Vector(scale_list[0], scale_list[1], scale_list[2])
                    found.set_actor_scale3d(scale)

                final_loc = found.get_actor_location()
                final_rot = found.get_actor_rotation()
                final_scale = found.get_actor_scale3d()
                result["success"] = True
                result["details"] = {{
                    "location": {{"x": round(final_loc.x, 1), "y": round(final_loc.y, 1), "z": round(final_loc.z, 1)}},
                    "rotation": {{"pitch": round(final_rot.pitch, 1), "roll": round(final_rot.roll, 1), "yaw": round(final_rot.yaw, 1)}},
                    "scale": {{"x": round(final_scale.x, 2), "y": round(final_scale.y, 2), "z": round(final_scale.z, 2)}}
                }}

    elif operation == "duplicate_actor":
        actor_label = params.get("actor_label", "")
        offset_list = params.get("offset", [100, 0, 0])

        if not actor_label:
            result["error"] = "duplicate_actor: actor_label is required"
        else:
            all_actors = subsystem.get_all_level_actors()
            found = None
            for actor in all_actors:
                if actor.get_name() == actor_label or actor.get_actor_label() == actor_label:
                    found = actor
                    break

            if not found:
                result["error"] = f"Actor not found: {{actor_label}}"
            else:
                src_loc = found.get_actor_location()
                dup = subsystem.duplicate_actor(found, None)
                if dup is None:
                    result["error"] = "duplicate_actor returned None"
                else:
                    new_loc = unreal.Vector(
                        src_loc.x + offset_list[0],
                        src_loc.y + offset_list[1],
                        src_loc.z + offset_list[2],
                    )
                    dup.set_actor_location(new_loc, False, False)
                    result["success"] = True
                    result["details"] = (
                        f"Duplicated {{actor_label}} -> {{dup.get_name()}} "
                        f"at ({{round(new_loc.x,1)}}, {{round(new_loc.y,1)}}, {{round(new_loc.z,1)}})"
                    )

    else:
        result["error"] = f"Unknown operation: {{operation}}"

except Exception as e:
    result["error"] = str(e)
    unreal.log_error("MCP_LEVEL_ACTORS error: " + str(e))

with open(OUTPUT, "w") as fh:
    json.dump(result, fh, indent=2, default=str)
"""


def tool_level_actors(operation: str, params: dict | None = None) -> str:
    if not is_unreal_running():
        return "Unreal Editor not reachable."

    if params is None:
        params = {}

    script = _LEVEL_ACTORS_SCRIPT.format(
        output=BP_TEMP_OUTPUT_FWD,
        operation=json.dumps(operation),
        params_json=json.dumps(params)
    )

    data = _run_py_tool(script)
    if data is None:
        return "Script failed — is Python Script Plugin enabled?"

    if not data.get("success"):
        error = data.get("error", "unknown error")
        return f"Operation '{operation}' failed: {error}"

    if operation == "list_actors":
        actors = data.get("actors", [])
        return f"Listed {len(actors)} actors:\n" + json.dumps(actors, indent=2)

    elif operation in ("spawn_actor", "duplicate_actor"):
        details = data.get("details", "")
        return f"Success: {details}"

    elif operation == "set_actor_transform":
        details = data.get("details", {})
        return f"Transform updated:\n{json.dumps(details, indent=2)}"

    else:
        return f"Operation '{operation}' completed"


# ── MCP Protocol ─────────────────────────────────────────────────────────────

TOOLS = {
    "unreal_status": {
        "description": "Check if Unreal Editor is running and the Remote Control API is reachable.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
        "fn": lambda args: tool_unreal_status()
    },
    "get_output_log": {
        "description": "Get recent errors and warnings from the Unreal Output Log. Use when Ricardo reports a crash, compile error, or unexpected behavior.",
        "inputSchema": {"type": "object", "properties": {
            "max_lines": {"type": "integer", "description": "Max lines to scan (default 500)"}
        }, "required": []},
        "fn": lambda args: tool_get_output_log(args.get("max_lines", 500))
    },
    "get_selected_actors": {
        "description": "Get properties of actors currently selected in the Unreal viewport — name, class, location, components.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
        "fn": lambda args: tool_get_selected_actors()
    },
    "get_object_properties": {
        "description": "Get all properties of a specific Unreal object by path. Use to inspect Blueprint CDOs, component settings, or actor instances.",
        "inputSchema": {"type": "object", "properties": {
            "object_path": {"type": "string", "description": "Full Unreal object path"}
        }, "required": ["object_path"]},
        "fn": lambda args: tool_get_object_properties(args["object_path"])
    },
    "set_property": {
        "description": "Set a property value live on an actor or component. Use for tuning (sonar radius, speeds, light intensity) without stopping PIE.",
        "inputSchema": {"type": "object", "properties": {
            "object_path": {"type": "string"},
            "property_name": {"type": "string"},
            "value": {"description": "New value (number, string, or bool)"}
        }, "required": ["object_path", "property_name", "value"]},
        "fn": lambda args: tool_set_property(args["object_path"], args["property_name"], args["value"])
    },
    "run_console_command": {
        "description": "Execute an Unreal console command via Python (e.g. 'stat fps', 'r.Lumen.Reflections 0', 'ShowFlag.Fog 1').",
        "inputSchema": {"type": "object", "properties": {
            "command": {"type": "string"}
        }, "required": ["command"]},
        "fn": lambda args: tool_run_console_command(args["command"])
    },
    "list_assets": {
        "description": (
            "List assets under a content path by file walk (works without Unreal running). "
            "path examples: 'HariCore', 'Game', 'ShooterCore', 'HariCore/Blueprint/Interaction'. "
            "keyword filters by asset name substring."
        ),
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Content path prefix (default: HariCore)"},
            "keyword": {"type": "string", "description": "Optional name filter"}
        }, "required": []},
        "fn": lambda args: tool_list_assets(args.get("path", "Game"), args.get("keyword", ""))
    },
    "scan_blueprints_for_class": {
        "description": "Find all assets referencing a class. Uses AssetRegistry (accurate) if Unreal is running, binary scan as fallback.",
        "inputSchema": {"type": "object", "properties": {
            "class_name": {"type": "string", "description": "Class name to find references for, e.g. 'BP_InteractableBase'"}
        }, "required": ["class_name"]},
        "fn": lambda args: tool_scan_blueprints_for_class(args["class_name"])
    },
    "bp_inspect": {
        "description": (
            "Binary snapshot of a Blueprint .uasset: functions/graphs, variables with display labels "
            "and defaults, interfaces (BPI_*), node types used, key function calls, string literals, "
            "pin default values, and asset references. Works offline — no Unreal running required. "
            "Use before any BP advice. On BehaviorTree / BlackboardData assets this tool early-exits "
            "and points at bt_inspect / bb_inspect — the raw string dump on those classes is misleading."
        ),
        "inputSchema": {"type": "object", "properties": {
            "asset_path": {"type": "string", "description": "e.g. '/HariCore/Blueprint/Interaction/BP_InteractableBase'"}
        }, "required": ["asset_path"]},
        "fn": lambda args: tool_bp_inspect(args["asset_path"])
    },
    "bt_inspect": {
        "description": (
            "Offline binary inventory of a BehaviorTree .uasset — node classes, decorator/service properties "
            "with best-effort values, blackboard keys referenced, and asset refs. Tree wiring is NOT "
            "reconstructed (request a screenshot for that). Works offline."
        ),
        "inputSchema": {"type": "object", "properties": {
            "asset_path": {"type": "string", "description": "e.g. '/HariCore/AI/BT_Drone'"}
        }, "required": ["asset_path"]},
        "fn": lambda args: tool_bt_inspect(args["asset_path"])
    },
    "bb_inspect": {
        "description": (
            "Offline binary inventory of a BlackboardData .uasset — candidate key names and KeyType "
            "classes (separately; key→type binding requires a screenshot). Works offline."
        ),
        "inputSchema": {"type": "object", "properties": {
            "asset_path": {"type": "string", "description": "e.g. '/HariCore/AI/BB_Drone'"}
        }, "required": ["asset_path"]},
        "fn": lambda args: tool_bb_inspect(args["asset_path"])
    },
    "bp_get_flow": {
        "description": (
            "Compact execution flow for Blueprint functions and events. "
            "Shows the execution chain with data inputs inline — much less verbose than bp_read_graph. "
            "Use this to understand what a function does without filling context. "
            "Optionally filter to a single graph with graph_name."
        ),
        "inputSchema": {"type": "object", "properties": {
            "asset_path": {"type": "string"},
            "graph_name": {"type": "string", "description": "Filter to one graph (e.g. 'EventGraph', 'SetLocked'). Empty = all graphs."}
        }, "required": ["asset_path"]},
        "fn": lambda args: tool_bp_get_flow(args["asset_path"], args.get("graph_name", ""))
    },
    "bp_read_graph": {
        "description": (
            "Raw Blueprint graph JSON (nodes, pins, connections). "
            "Use when you need precise wiring details. For a readable summary use bp_get_flow instead."
        ),
        "inputSchema": {"type": "object", "properties": {
            "asset_path": {"type": "string"},
            "graph_name": {"type": "string", "description": "Filter to one graph. Empty = all."}
        }, "required": ["asset_path"]},
        "fn": lambda args: tool_bp_read_graph(args["asset_path"], args.get("graph_name", ""))
    },
    "bp_write_node": {
        "description": (
            "Create or mutate Blueprints via Unreal Python. "
            "operation_type options: "
            "'create_bp' (asset_path=new BP path, params: parent_class e.g. '/Script/Engine.Actor'); "
            "'add_function' (params: function_name); "
            "'remove_function' (params: function_name); "
            "'rename_function' (params: old_name, new_name); "
            "'add_variable' (params: variable_name, var_type: bool|int|int64|float|double|string|name|text|vector|rotator|transform|object_ref, "
            "is_array?: bool, object_class?: '/Script/Engine.Actor' — required for object_ref); "
            "'set_variable_flags' (params: variable_name, instance_editable?, expose_on_spawn?, expose_to_cinematics?); "
            "'reparent' (params: parent_class); "
            "'remove_unused' — removes unused variables and nodes; "
            "'list_components' — lists all subobject components; "
            "'add_comment' (params: text, width?, height?); "
            "'compile'; "
            "'set_component_property' (params: component_name, property_name, value) — sets a property on a Blueprint component template by name, e.g. relative_scale3d / relative_location / static_mesh. Value: number, bool, string, or {X,Y,Z} dict for vectors. No compile triggered — safe for BPs placed in the level; "
            "'custom_python' (params: script). "
            "ASSET CREATION: "
            "'create_bpi' — create a Blueprint Interface asset (asset_path is the full path incl. name). "
            "'create_ia' — create an Enhanced Input InputAction asset. "
            "'create_imc' — create an Enhanced Input InputMappingContext asset. "
            "INTERFACE/INPUT SYSTEM: "
            "'add_interface' (params: interface_path — full _C class path e.g. '/Game/BPI_Interactable.BPI_Interactable_C') — implement interface on BP; compiles after. "
            "'add_function_pin' (params: function_name, pin_name, pin_type [bool|int|float|double|string|name|text|vector|rotator|transform], is_input [true=input/false=output]) — add a typed parameter to a user function. WARNING: after adding a pin, all existing K2Node_CallFunction nodes for this function must be deleted and re-added — compile alone does not refresh call node pin lists. "
            "'add_imc_mapping' (params: imc_path, ia_path, key e.g. 'E') — bind an InputAction to a key in an IMC. "
            "'configure_eia_node' (params: node_name, ia_path) — set the InputAction reference on a K2Node_EnhancedInputAction node; requires NodeAuthoring plugin rebuild. "
            "NODE AUTHORING (requires NodeAuthoring plugin): "
            "'add_node' (params: node_class e.g. '/Script/BlueprintGraph.K2Node_IfThenElse') — adds a node, returns node_name. For interface calls use K2Node_Message; "
            "'connect_pins' (params: from_node, from_pin, to_node, to_pin) — connects two pins; "
            "'disconnect_pins' (params: from_node, from_pin, to_node, to_pin) — breaks a specific pin connection; "
            "'delete_node' (params: node_name) — removes a node and all its connections from the graph; "
            "'set_function_ref' (params: node_name, member_name, self_context?, member_parent?) — configures a CallFunction or Message node. For K2Node_Message set member_parent to the BPI _C class path; "
            "'set_variable_ref' (params: node_name, variable_name, self_context?, var_guid?) — configures a VariableGet/Set node; "
            "'set_custom_event_name' (params: node_name, event_name) — renames a CustomEvent node; "
            "'list_nodes' — returns all node names in the graph."
        ),
        "inputSchema": {"type": "object", "properties": {
            "asset_path": {"type": "string"},
            "operation_type": {"type": "string", "enum": [
                "create_bp", "create_bpi", "create_ia", "create_imc", "delete_asset",
                "add_function", "remove_function", "rename_function",
                "add_variable", "set_variable_flags", "reparent", "remove_unused",
                "list_components", "add_component", "add_comment", "compile", "compile_and_check",
                "set_component_property", "get_collision_profile", "custom_python",
                "add_interface", "add_function_pin", "add_imc_mapping", "configure_eia_node",
                "add_event_override", "list_pins", "set_pin_default",
                "add_node", "connect_pins", "disconnect_pins", "delete_node",
                "set_function_ref", "set_variable_ref",
                "list_nodes", "get_graph_nodes", "set_custom_event_name",
                "add_call", "add_var_get", "add_var_set", "add_custom_event"
            ]},
            "graph_name": {"type": "string", "description": "Target graph (default: EventGraph)"},
            "node_x": {"type": "integer"},
            "node_y": {"type": "integer"},
            "params": {"type": "object"}
        }, "required": ["asset_path", "operation_type"]},
        "fn": lambda args: tool_bp_write_node(
            args["asset_path"], args["operation_type"],
            args.get("graph_name", "EventGraph"),
            args.get("node_x", 0), args.get("node_y", 0),
            args.get("params")
        )
    },
    "bp_write_batch": {
        "description": (
            "Execute multiple bp_write_node operations in one call — dramatically reduces round trips when building graphs. "
            "ops is an array of {op, params?, graph_name?, x?, y?, alias?, stop_on_error?}. "
            "alias: name a node after add_node so later ops can reference it as '@alias' in params (from_node, to_node, node_name, etc.). "
            "stop_on_error defaults true (abort on first failure). "
            "Returns a compact summary line per op showing OK or FAIL reason. "
            "Example: add BeginPlay event, add EnableInput call, wire them — 3 ops, 1 MCP call."
        ),
        "inputSchema": {"type": "object", "properties": {
            "asset_path": {"type": "string"},
            "ops": {"type": "array", "items": {"type": "object"},
                    "description": "Ordered list of operations. Each: {op, params?, graph_name?, x?, y?, alias?, stop_on_error?}"},
            "graph_name": {"type": "string", "description": "Default graph for ops that don't specify one (default: EventGraph)"}
        }, "required": ["asset_path", "ops"]},
        "fn": lambda args: tool_bp_write_batch(
            args["asset_path"], args["ops"], args.get("graph_name", "EventGraph")
        )
    },
    "find_assets": {
        "description": (
            "Search all project content (HariCore, ShooterCore, Lyra, Engine) by keyword and/or class. "
            "Requires Unreal running (uses AssetRegistry). "
            "asset_class examples: Blueprint, InputMappingContext, InputAction, StaticMesh, WidgetBlueprint, SoundCue."
        ),
        "inputSchema": {"type": "object", "properties": {
            "keyword": {"type": "string", "description": "Name substring to search for"},
            "asset_class": {"type": "string", "description": "Optional class filter"}
        }, "required": []},
        "fn": lambda args: tool_find_assets(args.get("keyword", ""), args.get("asset_class", ""))
    },
    "get_asset_references": {
        "description": (
            "Reference Viewer equivalent. Given an asset path, returns: "
            "what it depends on (its dependencies) and what references it (its referencers). "
            "Use before refactoring or deleting anything."
        ),
        "inputSchema": {"type": "object", "properties": {
            "asset_path": {"type": "string", "description": "e.g. '/HariCore/Blueprint/Interaction/BP_InteractableBase'"}
        }, "required": ["asset_path"]},
        "fn": lambda args: tool_get_asset_references(args["asset_path"])
    },
    "get_input_mappings": {
        "description": (
            "List all Enhanced Input Mapping Contexts with their key→action bindings. "
            "Use to answer 'what key does X' or 'what actions are mapped to gamepad'. "
            "Optional keyword filters by IMC name."
        ),
        "inputSchema": {"type": "object", "properties": {
            "keyword": {"type": "string", "description": "Optional filter by IMC name"}
        }, "required": []},
        "fn": lambda args: tool_get_input_mappings(args.get("keyword", ""))
    },
    "level_actors": {
        "description": (
            "Manage actors in the current level. Operations: 'list_actors' (returns all actors), "
            "'spawn_actor' (spawn from asset, params: asset_path, location [x,y,z], rotation [p,r,y], label), "
            "'set_actor_transform' (move/rotate/scale, params: actor_label, location, rotation, scale), "
            "'duplicate_actor' (duplicate with offset, params: actor_label, offset [x,y,z])."
        ),
        "inputSchema": {"type": "object", "properties": {
            "operation": {"type": "string", "enum": ["list_actors", "spawn_actor", "set_actor_transform", "duplicate_actor"]},
            "params": {"type": "object", "description": "Operation-specific parameters"}
        }, "required": ["operation"]},
        "fn": lambda args: tool_level_actors(args["operation"], args.get("params"))
    },
    "material_read": {
        "description": (
            "Read a Material asset's node graph. Returns all expression nodes, their connections, "
            "parameter names/values, and which nodes feed the output slots (BaseColor, Metallic, Roughness, etc.). "
            "asset_path uses the /Game/... content path."
        ),
        "inputSchema": {"type": "object", "properties": {
            "asset_path": {"type": "string", "description": "Content path to the material, e.g. /Game/Characters/Mannequins/Materials/M_Mannequin"}
        }, "required": ["asset_path"]},
        "fn": lambda args: tool_material_read(args["asset_path"])
    },
}


def handle_message(msg: dict) -> dict:
    method = msg.get("method", "")
    msg_id = msg.get("id")

    if method == "initialize":
        client_version = msg.get("params", {}).get("protocolVersion", "2024-11-05")
        server_version = "2025-03-26" if client_version == "2025-03-26" else "2024-11-05"
        return {
            "jsonrpc": "2.0", "id": msg_id,
            "result": {
                "protocolVersion": server_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "unreal-mcp", "version": "2.0.0"}
            }
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0", "id": msg_id,
            "result": {"tools": [
                {"name": name, "description": t["description"], "inputSchema": t["inputSchema"]}
                for name, t in TOOLS.items()
            ]}
        }

    if method == "tools/call":
        tool_name = msg.get("params", {}).get("name", "")
        tool_args = msg.get("params", {}).get("arguments", {})
        if tool_name not in TOOLS:
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"}}
        try:
            result_text = TOOLS[tool_name]["fn"](tool_args)
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": result_text}]}}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32603, "message": str(e)}}

    if method == "notifications/initialized":
        return None

    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Unknown method: {method}"}}


def main():
    while True:
        try:
            line = sys.stdin.readline()
            if not line:
                break
            msg = json.loads(line.strip())
            response = handle_message(msg)
            if response is not None:
                print(json.dumps(response), flush=True)
        except json.JSONDecodeError:
            pass
        except KeyboardInterrupt:
            break
        except Exception as e:
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": str(e)}}), flush=True)


if __name__ == "__main__":
    main()
