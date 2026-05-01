# MCP Reference
*Quick ops cheat sheet. Full server: `unreal_mcp.py`. Tests: `tests/test_unreal_mcp.py` (150 passing).*

---

## Read-Only Tools

**Offline (no Unreal needed):**

| Tool | Use |
|------|-----|
| `bp_inspect asset_path` | Binary read — variables, functions, components, call graph |
| `bt_inspect asset_path` | Behavior Tree |
| `bb_inspect asset_path` | Blackboard |
| `list_assets path` | All assets under a path |
| `find_assets query` | Search by name |
| `get_asset_references asset_path` | What references this asset |
| `scan_blueprints_for_class class_name` | All BPs using a class |
| `material_read asset_path` | Material graph |

**Live (Unreal must be running):**

| Tool | Use |
|------|-----|
| `unreal_status` | Is editor running |
| `get_object_properties path` | CDO property values — authoritative for defaults |
| `get_selected_actors` | Current selection |
| `get_scene_info` | World/level overview |
| `level_actors` | op: `list_actors` `spawn_actor` `set_actor_transform` `duplicate_actor` |
| `get_input_mappings` | All input bindings |
| `get_output_log` | Latest log tail (errors + warnings) |
| `run_console_command cmd` | Any console command |
| `set_property` | Set a runtime object property |

---

## bp_write_node — All 38 Ops

All require `asset_path`. Optional: `graph_name` (default: `EventGraph`), `node_x`, `node_y`, `params`.

### Asset Lifecycle

| Op | params | Notes |
|----|--------|-------|
| `create_bp` | `parent_class`? | default `/Script/Engine.Actor` |
| `create_bpi` | — | Blueprint Interface |
| `create_ia` | — | Input Action |
| `create_imc` | — | Input Mapping Context |
| `delete_asset` | — | Idempotent — second call returns no error ✅. May say "Deleted" twice on rapid successive calls (asset registry lag); that's fine. |
| `compile` | — | |
| `compile_and_check` | — | Verifies GeneratedClass exists; auto-saves on success |
| `reparent` | `new_parent_class` | |
| `remove_unused` | — | |

### Variables

| Op | params | Notes |
|----|--------|-------|
| `add_variable` | `variable_name`, `var_type` | Types: `bool` `int` `int64` `float` `double` `string` `name` `text` `vector` `rotator` `transform` `object_ref` |
| | | `float`/`double` → BP double-precision real (correct since Fix 1). CDO verify in every response. |
| | | `object_ref` also needs `object_class` (use `/Script/CoreUObject.Object` for base; `/Script/Engine.Object` does NOT load) |
| | | `is_array: true` for arrays |
| `set_variable_flags` | `variable_name` | bools: `instance_editable` `blueprint_read_only` `replicated` |

### Functions & Interfaces

| Op | params | Notes |
|----|--------|-------|
| `add_function` | `function_name` | |
| `remove_function` | `function_name` | |
| `rename_function` | `old_name`, `new_name` | |
| `add_function_pin` | `function_name`, `pin_name`, `pin_type` | `is_input` bool (true=input, false=output). Output pins auto-create FunctionResult node if missing. ⚠ After adding a pin, every existing K2Node_CallFunction referencing this function must be **deleted and re-added** — compile alone does not refresh call node pin lists. Success response includes a `warning` field with this reminder. |
| `add_interface` | `interface_path` | Full `_C` class path |
| `add_event_override` | `function_name` | `interface_path` optional. BeginPlay = `"ReceiveBeginPlay"` ✅ verified. `"ReceiveHit"` ✅ verified — pins: `out:then out:MyComp out:Other out:OtherComp out:bSelfMoved out:HitLocation out:HitNormal out:NormalImpulse out:Hit`. Fires on physics body hit when `bNotifyRigidBodyCollision=true` on the simulating component. Use this instead of K2Node_ComponentBoundEvent for physics props — fully MCP-native. |

### Graph Nodes — require NodeAuthoring plugin

| Op | params | Notes |
|----|--------|-------|
| `add_node` | `node_class` | Returns `node_name`. See common classes below. |
| `set_function_ref` | `node_name`, `member_name` | `self_context` (default true); `member_parent` for interface calls. For static lib fns: `self_context=false`, `member_parent=/Script/Engine.KismetSystemLibrary` ✅ |
| `set_variable_ref` | `node_name`, `variable_name` | Node must be VariableGet or VariableSet |
| `set_custom_event_name` | `node_name`, `event_name` | Node must be K2Node_CustomEvent |
| **Composite ops (add + wire in one step)** | | |
| `add_call` | `member_name`, `member_parent`?, `self_context`? | Adds K2Node_CallFunction + sets function ref. Returns `node_name`. For static libs: `self_context=false`, `member_parent=/Script/Engine.KismetSystemLibrary` |
| `add_var_get` | `variable_name` | Adds K2Node_VariableGet + sets variable ref. Returns `node_name`. |
| `add_var_set` | `variable_name` | Adds K2Node_VariableSet + sets variable ref. Returns `node_name`. |
| `add_custom_event` | `event_name` | Adds K2Node_CustomEvent + sets name. Returns `node_name`. |
| `connect_pins` | `from_node`, `from_pin`, `to_node`, `to_pin` | On fail: reports which node/pin missing + available pins |
| `disconnect_pins` | `from_node`, `from_pin`, `to_node`, `to_pin` | |
| `delete_node` | `node_name` | |
| `set_pin_default` | `node_name`, `pin_name`, `value` | value is string |
| `list_nodes` | — | Returns `{node_names: [...], annotations: {K2Node_Event_N: "Event BeginPlay", ...}}` |
| `get_graph_nodes` | — | Returns full node data: name, type, title, x/y, pins. Use instead of list_nodes when you need titles or pin shapes. ✅ |
| `list_pins` | `node_name` | Returns `[{direction, name}]`. Format: `in:execute`, `out:then` |
| `add_comment` | `text` | `width`, `height` optional |

**Common node_class paths:**
```
/Script/BlueprintGraph.K2Node_IfThenElse     Branch — pins: in:execute in:Condition out:then out:else ✅
/Script/BlueprintGraph.K2Node_CallFunction   Function call — NO pins until set_function_ref is called ✅
/Script/BlueprintGraph.K2Node_VariableGet    Variable getter — NO pins until set_variable_ref is called ✅
/Script/BlueprintGraph.K2Node_VariableSet    Variable setter — follow with set_variable_ref
/Script/BlueprintGraph.K2Node_CustomEvent    Custom event — follow with set_custom_event_name
/Script/BlueprintGraph.K2Node_Message        Interface call — set_function_ref + member_parent=BPI_C path
```

**PrintString (KismetSystemLibrary) confirmed pins** ✅: `in:execute out:then in:self in:WorldContextObject in:InString in:bPrintToScreen in:bPrintToLog in:TextColor in:Duration in:Key`

**Add_IntInt (KismetMathLibrary) confirmed pins** ✅: `in:self in:A in:B out:ReturnValue` — no exec pins (pure node)

**KismetMathLibrary arithmetic ops (Add_*, Subtract_*, Multiply_*, Divide_*)** ✅: all pure nodes, all use `in:A in:B out:ReturnValue` — no exec pins. Skip `list_pins` probe for any of these.

**Fresh user function graph — predictable node names** ✅: `add_function` creates exactly `K2Node_FunctionEntry_0` and (after first `add_function_pin is_input=false`) `K2Node_FunctionResult_0`. Safe to hard-code these names when wiring a freshly created function — no `list_nodes` probe needed.

**K2Node_VariableSet confirmed pins** ✅: `in:execute out:then in:<VarName> out:Output_Get in:self` — value pin name matches the variable name

**K2Node_FunctionEntry (user function) confirmed pins** ✅: `out:then` + one `out:<PinName>` per added function pin

**list_pins in bp_write_batch** ⚠: returns `OK` but does NOT surface pin data inline — call `list_pins` via `bp_write_node` individually to read actual pin names

**NodeAuthoringLibrary.get_graph_nodes(bp, graph_name)** ✅: Returns JSON string. Parse with `json.loads()`. Structure: `{"graph": name, "nodes": [{name, type, title, x, y, comment, pins:[{name, direction, type, ...}]}]}`. `title` field gives human-readable event name ("Event BeginPlay"). Arg 1 must be the `Blueprint` object (not an EdGraph) — passing EdGraph raises TypeError.

**NodeAuthoringLibrary.list_node_pins(node)** ✅: Takes only the node (not graph+node). Returns space-separated string `"out:OutputDelegate out:then"`. Different from `list_pins` op which returns `[{direction, name}]` dicts.

**list_nodes event annotations** ✅: Returns `{K2Node_Event_N: "Event BeginPlay"}` etc. Values are display titles not UE function names ("Event BeginPlay" not "ReceiveBeginPlay"). Root cause of old bug: `K2Node_Event.get_editor_property("EventReference")` is protected in UE5.7 — fix uses `get_graph_nodes` instead. Errors now surface as `annotations["_error"]` instead of silent `{}`.

**Default Actor EventGraph node order** ✅ (verified on fresh Actor BP):
- `K2Node_Event_0` = BeginPlay — pins: `out:OutputDelegate out:then` only
- `K2Node_Event_1` = ActorBeginOverlap — pins: `out:OutputDelegate out:then out:OtherActor`
- `K2Node_Event_2` = Tick — pins: `out:OutputDelegate out:then out:DeltaSeconds`
Use `list_pins` to confirm if in doubt — these are placement-order dependent.

### Components

| Op | params | Notes |
|----|--------|-------|
| `list_components` | — | Returns `[{variable_name, object_class, is_root, is_scene_component, is_inherited, is_native, is_default_scene_root}]` ✅ |
| | | ⚠ Warning fires when root is both `is_scene_component` and `is_inherited` — do NOT reroot via custom_python (corrupts BP) |
| | | ⚠ Newly added components may appear twice in the list (SubobjectData API quirk) — deduplicate by `variable_name` if needed |
| `add_component` | `component_class` | `component_name` optional. Auto-compiles+saves. Uses NodeAuthoring. ✅ |
| `set_component_property` | `component_name`, `property_name`, `value` | value = dict `{X,Y,Z}` for vectors or scalar. `RelativeScale3D` ✅. Mobility: `property_name: "mobility"`, value: `"Movable"` / `"Stationary"` / `"Static"` (string, enum-coerced). Searches own component templates first, then SubobjectDataSubsystem (also reaches inherited components). ⚠ Modifying an inherited component edits the parent BP template — affects all children. Response includes `warning` field when this happens. |
| `get_collision_profile` | `component_name`? | Returns `collision_enabled` + `custom_responses` for a named profile or component. Tries CollisionProfile CDO, falls back to component. |

**Common component_class paths:**
```
/Script/Engine.StaticMeshComponent
/Script/Engine.PointLightComponent
/Script/Engine.SphereComponent
/Script/Engine.BoxComponent
/Script/Engine.AudioComponent
```

### Input

| Op | params | Notes |
|----|--------|-------|
| `add_imc_mapping` | `ia_path`, `key` | `modifiers` optional |
| `configure_eia_node` | `node_name`, `ia_path` | Requires NodeAuthoring plugin rebuild |

### custom_python

```
params: { script: "python code here" }
```
Returns `{success, stdout, stderr, traceback}` — stdout/stderr captured.
⚠ Do NOT chain `delete_asset` + `create_bp` in one script — AssetRegistry needs a tick between.
⚠ Parallel `custom_python` calls clobber each other (shared temp file). Run sequentially.
⚠ JSON `true`/`false` in params crashes template substitution. Use Python booleans inside the script string.

---

## bp_write_batch

Multiple ops, one call. Use `alias` to reference nodes across ops.

```json
{
  "ops": [
    {"op": "add_node", "params": {"node_class": "..."}, "alias": "branch"},
    {"op": "connect_pins", "params": {"from_node": "@eventNode", "from_pin": "then", "to_node": "@branch", "to_pin": "execute"}}
  ]
}
```
`stop_on_error` defaults to true.

---

## Active Gotchas

| # | Issue | Status |
|---|-------|--------|
| 1 | `add_variable float` → was silently int in UE5.7 | ✅ Fixed — now correct double |
| 2 | `list_components` returned `{}` dicts | ✅ Fixed — uses SubobjectDataBlueprintFunctionLibrary |
| 3 | `bp_inspect` falsely flagged unset numeric defaults as `[!!]` | ✅ Fixed — now `[i]` with explicit "not a verdict" note |
| 4 | `custom_python` stdout silently dropped | ✅ Fixed — captured in response |
| 5 | `generated_class()` crashes on corrupted BP | ⚠ Active — guard before calling on any BP that may have GeneratedClass=null |
| 6 | NodeAuthoring ops fail if plugin not loaded | ⚠ Active — verify plugin is enabled before graph ops |
| 7 | `set_variable_ref` / `set_function_ref` produce "bSelfContext, no scope" warnings | ✅ Fixed — auto-lookup GUID from `BP->NewVariables`; uses `SetSelfMember(name, guid)` overload. Requires NodeAuthoring plugin recompile. |
| 8 | `delete_asset` leaves .uasset on disk — ghost asset crashes on load | ✅ Fixed — `if _deleted:` + `os.remove` filesystem fallback |
| 9 | `add_variable int64` crashed — `unreal.BlueprintVariableType.INT64` doesn't exist in UE5.7 | ✅ Fixed — `"int64"` added to `BASIC_TYPES` |
| 10 | `custom_python` via `bp_write_node` direct call — "Extra data" JSON error | ✅ Fixed — `json.JSONDecoder().raw_decode(params.strip())` |
| 11 | `add_function_pin is_input=false` fails — "FunctionResult node not found" | ✅ Fixed — handler auto-creates FunctionResult node |
| 12 | `bp_inspect` / `list_assets` look in `~/.unreal-mcp/tmp/` — wrong path | ✅ Fixed — `UNREAL_PROJECT_ROOT` in `.mcp.json` env block |
| 13 | `object_ref` class path `/Script/Engine.Object` fails to load | ✅ Known — use `/Script/CoreUObject.Object` |
| 14 | `list_nodes annotations` always returned `{}` | ✅ Fixed — switched to `get_graph_nodes` for event titles |
| 15 | `Multiply_FloatFloat` wired to float Result pin inserts implicit cast | ℹ️ Benign — UE5 auto-inserts implicit cast node. Compiles clean. |
| 16 | `K2Node_CallParentFunction` added to EventGraph has zero pins | ℹ️ Not an error — use only in function graph overrides, not EventGraph |
| 17 | `set_pin_default` with numeric values for enum pins fails compile | ✅ Fix — use enum name strings: `"NoCollision"` `"QueryOnly"` `"KeepRelative"` etc. |
| 18 | Unconnected default EventGraph event stubs disappear on compile | ℹ️ UE5 prunes `K2Node_Event` stubs with nothing wired to exec pin. Always wire the exec pin in the same batch as placing the node. |
| 19 | `find_assets` / `get_input_mappings` returned 0 results | ✅ Fixed — `ARFilter()` with no args returns nothing in UE5.7; now uses `ARFilter(package_paths=[...], recursive_paths=True)`. Also fixed `asset_class_path.asset_name` for class extraction and `package_name + '.' + asset_name` for object path. |
| 20 | `delete_asset` second call crashed editor | ✅ Fixed — stale registry + phantom package C++ assert. Fix: `collect_garbage()` + re-check + outer `try/except`. |
| 21 | `duplicate_actor` offset parameter ignored | ✅ Fixed — offset never applied to new actor; now calls `set_actor_location(src + offset)` on duplicate. |
