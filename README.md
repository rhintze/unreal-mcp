# unreal-mcp

MCP server + NodeAuthoring plugin for authoring Unreal Engine Blueprints from Claude Code.

## What's in here

- **`unreal_mcp.py`** — the MCP server. Bridges Claude Code to Unreal Editor via the Remote Control API and Unreal Python.
- **`plugin/NodeAuthoring/`** — a C++ editor plugin that exposes Blueprint graph operations (add node, connect pins, configure EnhancedInput, etc.) to Python. Required for node-authoring ops.
- **`tests/`** — unit tests (no Unreal needed) and integration tests (Unreal must be running).

## Setup

### 1. Install the plugin

Copy `plugin/NodeAuthoring/` into your UE project's `Plugins/` folder, then rebuild the project. The plugin is Editor-only and has no runtime cost.

### 2. Enable Unreal prerequisites

In your project:
- Enable **Python Script Plugin** (Editor → Plugins)
- Enable **Remote Control API** (Editor → Plugins)
- Enable **Enhanced Input** if using input binding ops

### 3. Register the MCP server globally

Add to `~/.claude/settings.json`:

```json
{
  "mcpServers": {
    "unreal": {
      "command": "python",
      "args": ["C:/Users/YOU/Documents/unreal-mcp/unreal_mcp.py"]
    }
  }
}
```

No per-project `.mcp.json` needed. The server connects to whichever Unreal editor is running on port 30010.

### 4. Optional: env vars

```json
"env": {
  "UNREAL_PORT": "30011",
  "UNREAL_PROJECT_ROOT": "C:/Users/YOU/Documents/Unreal Projects/MyProject"
}
```

- **`UNREAL_PORT`** — override the Remote Control port (default `30010`). Useful when you run a dedicated test project alongside your main one.
- **`UNREAL_PROJECT_ROOT`** — put temp files inside this project's `Saved/` folder instead of `~/.unreal-mcp/tmp`.

## Running tests

Unit tests (no Unreal needed):
```
python -m pytest tests/test_unreal_mcp.py -v
```

Integration tests (Unreal must be open with a level loaded). The component tests
live in a second file and must run in a separate pytest invocation against a
fresh editor session — see "Known limitations" below.

```
pytest tests/test_integration.py -v       # 14 graph/var/function/compile tests
# Restart the test editor here.
pytest tests/test_components.py -v        # 5 SCS-component tests, incl. 20x regression loop
```

## Supported operations

See `unreal_mcp.py` tool descriptions for the full op list. Major categories:

- **Asset creation** — `create_bp`, `create_bpi`, `create_ia`, `create_imc`
- **Blueprint variables/functions** — `add_variable`, `add_function`, `add_function_pin`, `add_interface`
- **Node authoring** — `add_node`, `connect_pins`, `disconnect_pins`, `delete_node`, `set_function_ref`, `set_variable_ref`, `configure_eia_node`
- **Components** — `add_component`, `set_component_property`
- **Input** — `add_imc_mapping`
- **Compile** — `compile`, `compile_and_check`

## UE version

Developed and tested on Unreal Engine 5.7. The NodeAuthoring plugin must be rebuilt for each engine version.

## Known limitations

- **`add_component` is fully stable** thanks to the C++ `UNodeAuthoringLibrary::AddComponentToBlueprint` path (added in `plugin/NodeAuthoring/`). It bypasses `SubobjectDataSubsystem` entirely, which fixes the UE 5.7 `Object.h` assertion crash that the older Python implementation hit on BP delete. The 20× create→add→delete regression loop in `tests/test_components.py` covers this directly. See `docs/PRD-AddComponentToBlueprint.md`.

- **The full integration suite must be split into two pytest invocations** with a UE editor restart between them. Combining the 14 graph tests and the 5 component tests in one run reliably destabilizes UE 5.7 around the 12th BP create/delete cycle (separate from the `add_component` issue — appears to be cumulative editor state). Each file passes cleanly on its own. The split is enforced by file structure, not test markers.
