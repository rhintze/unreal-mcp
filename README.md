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

### 4. Optional: per-project temp path

If you want temp files inside the project's `Saved/` folder (avoids cluttering `~/.unreal-mcp/tmp`), set the env var in the MCP server config:

```json
"env": {
  "UNREAL_PROJECT_ROOT": "C:/Users/YOU/Documents/Unreal Projects/MyProject"
}
```

## Running tests

Unit tests (no Unreal needed):
```
python -m pytest tests/test_unreal_mcp.py -v
```

Integration tests (Unreal must be open with a level loaded):
```
python -m pytest tests/test_integration.py -v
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
