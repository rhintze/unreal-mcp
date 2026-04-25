# PRD — `AddComponentToBlueprint` (C++ replacement for Python `add_component`)

**Project:** `unreal-mcp`
**Component:** `plugin/NodeAuthoring` (UE 5.7 Editor plugin)
**Author:** Ricardo Hintze
**Status:** Ready for implementation
**Target branch:** `master` (current head: `611411f`)

---

## 1. Summary

The MCP `add_component` operation currently uses `unreal.SubobjectDataSubsystem` from Python because it is the only Python-callable component-authoring API in UE 5.7. That subsystem leaves the editor in an inconsistent internal state: the component appears correctly, but the Blueprint package retains an unclean sub-object reference. When the BP is later deleted in the same editor session via `EditorAssetLibrary.delete_asset`, package GC trips an assertion in `Object.h` (line ~1888) and the editor process exits.

This PRD replaces the Python SCS-by-proxy approach with a single new C++ entry point, `UNodeAuthoringLibrary::AddComponentToBlueprint`, that manipulates `USimpleConstructionScript` directly — the same code path the Blueprint Editor uses when a user clicks "+ Add Component". A symmetric `RemoveComponentFromBlueprint` is added for tests and teardown. The Python side is reduced to a single library call plus the standard compile/save tail.

---

## 2. Goals

- **G1.** Eliminate the Object.h assertion crash that occurs when a Blueprint authored via `add_component` is later deleted in the same session.
- **G2.** Bring `add_component` onto the same C++-first authoring pattern already used for nodes (`AddNodeToGraph`), pin connections (`ConnectGraphPins`), and interface implementation (`ImplementInterface`).
- **G3.** Un-skip `tests/test_integration.py::TestComponents` and keep the full 16-test suite green across at least 5 consecutive runs in one editor session.
- **G4.** Preserve current external behaviour of `add_component` from the MCP caller's perspective — same arguments, same return shape, same idempotency, same compile/save semantics.

---

## 3. Non-goals

- **NG1.** Replacing the SCS-template approach with a runtime `AddComponentByClass`. That code path does not persist into the generated BP class and is wrong for this use case.
- **NG2.** Component property editing. `set_component_property` continues to own that surface.
- **NG3.** A general sweep to remove every `SubobjectDataSubsystem` reference. `add_component` is the only consumer in this codebase; other usages (if any are added later) are out of scope.
- **NG4.** Changing the MCP tool contract for `bp_write_node` or `bp_write_batch`. The `add_component` op continues to accept `class` and (optional) `name` and to return the same JSON shape.
- **NG5.** Compiling inside the new C++ function. Compile/save remain the Python caller's responsibility, matching `AddNodeToGraph` and the rest of the library.

---

## 4. Background and design

### 4.1 Why the current Python implementation is broken

`SubobjectDataSubsystem.add_new_subobject` is a high-level API designed for the **Subobject Editor** UI (the panel you see in modern BP editor tabs). It writes a component template into the BP's SCS through an indirection layer that maintains its own caches. When called from Python with a `blueprint_context` parameter, the subsystem succeeds in placing the template, but does not flush all of the editor-side bookkeeping that the SCS path performs natively. The unflushed state is benign while the asset is loaded — the BP looks correct, compiles correctly, and runs correctly. It only becomes lethal when `UPackage::ConditionalDestroy` walks the asset's sub-objects during `delete_asset`: one of the sub-object references fails the validity check at `Object.h:1888` and `check()` aborts the process.

We confirmed this is not a Python-binding artifact:

| Attempted workaround | Outcome |
| --- | --- |
| `bp.simple_construction_script` access via Python | Property is not exposed in 5.7. `getattr` returns `None`; `get_editor_property` raises "Failed to find property". `dir(bp)` has no `cons`/`scs`/`subobj` entries. |
| `EditorAssetLibrary.save_loaded_asset(bp)` after compile | Survives single isolated tests; still accumulates fragile state across the integration suite. Currently shipped as defence-in-depth. |
| `unreal.SystemLibrary.collect_garbage()` between tests | Crashes harder and earlier with components present. Reverted. |
| `@unittest.skip` on `TestComponents` | Currently shipped (14 passed / 2 skipped). Buys stability at the cost of coverage and remains the visible reminder this PRD addresses. |

### 4.2 Why the fix has to be C++

The SCS APIs the Blueprint Editor uses internally are not reflected to Python in 5.7. The required types and methods — `USCS_Node`, `USimpleConstructionScript::CreateNode`, `USCS_Node::AddChildNode`, `FBlueprintEditorUtils::AddComponentTemplate`, `FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified` — are C++-only. These are the functions that keep BP-internal state consistent because they are the very functions the editor itself calls. Going through them is precisely what avoids the Object.h trap.

The `NodeAuthoring` plugin is the established home for exactly this pattern: every time the standard Python API can't reach what the editor's UI does, we add a `UFUNCTION(BlueprintCallable)` to `UNodeAuthoringLibrary` and call it from Python via `unreal.NodeAuthoringLibrary.<snake_case_name>(...)`. No new module, no new build target, no plugin manifest changes.

### 4.3 Approach

Add two static functions to `UNodeAuthoringLibrary`:

- `AddComponentToBlueprint(Blueprint, ComponentClass, DesiredName) -> FString`
  Idempotent. Returns the variable name (existing or newly created), or `""` on failure. Marks BP structurally modified. Does **not** compile.
- `RemoveComponentFromBlueprint(Blueprint, VariableName) -> bool`
  Returns `true` if a node with that variable name was found and removed. Marks BP structurally modified. Used by tests and the Python teardown helper.

The Python `bp_write_node` script is reduced to one library call plus the existing compile/save tail. The `SubobjectDataSubsystem` block (lines 1718–1777) is deleted.

### 4.4 Decisions and rationale

- **Idempotency by class, not by name.** Existing Python behaviour matches by class — `add_component(StaticMeshComponent)` returns the existing one regardless of variable name. The C++ implementation walks `SCS->GetAllNodes()` and short-circuits when `Node->ComponentClass == ComponentClass`. Tests rely on this; the contract is preserved.
- **Scene component attachment.** If the new component is a `USceneComponent` subclass and the BP already has a `DefaultSceneRoot`, attach the new node as a child of the root so the Components panel renders the same hierarchy a human would get from the "+ Add Component" button. Non-scene components (e.g. `UAudioComponent` configured as not-a-scene-component, custom `UActorComponent` subclasses) go through `SCS->AddNode` at the top level. This mirrors the editor's own logic.
- **`MarkBlueprintAsStructurallyModified`, not `MarkBlueprintAsModified`.** Adding/removing components changes the generated class layout; `Modified` alone does not invalidate cached layout, and downstream compiles can produce stale results. `StructurallyModified` is the editor's own choice in `FBlueprintEditorUtils::AddComponentTemplate`.
- **No `Compile` inside the C++.** Matches `AddNodeToGraph`'s pattern. Lets batch operations (e.g. `bp_write_batch`) defer compile cost until the end of a multi-op session.
- **`FScopedTransaction` + `Blueprint->Modify()`.** Authoring operations must be undoable; this also forces correct dirty-flag bookkeeping.
- **Reject non-Actor parents.** SCS only exists on Actor-derived BPs. If `Blueprint->ParentClass` is not a subclass of `AActor`, return empty string and `UE_LOG` a warning. Python sees an empty string and surfaces the standard `add_component` failure path.

---

## 5. API surface

### 5.1 Header

`plugin/NodeAuthoring/Source/NodeAuthoring/Public/NodeAuthoringLibrary.h`

```cpp
/**
 * Add a component template to a Blueprint via direct SCS manipulation —
 * bypasses SubobjectDataSubsystem to avoid the UE 5.7 Object.h assertion
 * that fires when a BP modified via that subsystem is later deleted.
 *
 * Returns the variable name of the added component on success ("Mesh",
 * "PointLight1", …), or an empty string on failure. Marks the BP as
 * structurally modified so the next compile picks up the change.
 *
 * If a component with the same class already exists, returns its existing
 * variable name (idempotent). DesiredName is honored when provided and
 * unique; otherwise UE auto-generates one.
 *
 * The Blueprint is not compiled — callers are responsible for compiling
 * after the call (matching AddNodeToGraph's contract).
 */
UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
static FString AddComponentToBlueprint(
    UBlueprint* Blueprint,
    TSubclassOf<UActorComponent> ComponentClass,
    FName DesiredName);

/**
 * Remove a component template from a Blueprint by variable name.
 * Returns true if a node with that variable name was found and removed.
 * Marks the BP structurally modified.
 *
 * Useful for tests and for Python-side teardown helpers that clear
 * components before deleting an asset.
 */
UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
static bool RemoveComponentFromBlueprint(
    UBlueprint* Blueprint,
    FName VariableName);
```

### 5.2 Implementation outline

`plugin/NodeAuthoring/Source/NodeAuthoring/Private/NodeAuthoringLibrary.cpp`

Required includes (verify against existing file; only add what is missing):

```cpp
#include "Engine/SCS_Node.h"
#include "Engine/SimpleConstructionScript.h"
#include "Components/SceneComponent.h"
#include "Components/ActorComponent.h"
#include "GameFramework/Actor.h"
#include "Kismet2/BlueprintEditorUtils.h"
#include "ScopedTransaction.h"
```

`AddComponentToBlueprint` skeleton:

```cpp
FString UNodeAuthoringLibrary::AddComponentToBlueprint(
    UBlueprint* Blueprint,
    TSubclassOf<UActorComponent> ComponentClass,
    FName DesiredName)
{
    if (!Blueprint || !ComponentClass)
    {
        UE_LOG(LogNodeAuthoring, Warning, TEXT("AddComponentToBlueprint: null Blueprint or ComponentClass"));
        return FString();
    }

    if (!Blueprint->ParentClass || !Blueprint->ParentClass->IsChildOf(AActor::StaticClass()))
    {
        UE_LOG(LogNodeAuthoring, Warning,
            TEXT("AddComponentToBlueprint: %s is not Actor-derived; SCS unavailable"),
            *Blueprint->GetName());
        return FString();
    }

    USimpleConstructionScript* SCS = Blueprint->SimpleConstructionScript;
    if (!SCS)
    {
        UE_LOG(LogNodeAuthoring, Warning,
            TEXT("AddComponentToBlueprint: %s has no SCS"), *Blueprint->GetName());
        return FString();
    }

    // Idempotency: match by class.
    for (USCS_Node* Existing : SCS->GetAllNodes())
    {
        if (Existing && Existing->ComponentClass == ComponentClass.Get())
        {
            return Existing->GetVariableName().ToString();
        }
    }

    FScopedTransaction Transaction(NSLOCTEXT("NodeAuthoring", "AddComponent", "Add Component"));
    Blueprint->Modify();
    SCS->Modify();

    USCS_Node* NewNode = SCS->CreateNode(ComponentClass, DesiredName);
    if (!NewNode)
    {
        Transaction.Cancel();
        return FString();
    }

    const bool bIsSceneComponent = ComponentClass->IsChildOf(USceneComponent::StaticClass());
    USCS_Node* DefaultRoot = SCS->GetDefaultSceneRootNode();

    if (bIsSceneComponent && DefaultRoot && DefaultRoot != NewNode)
    {
        DefaultRoot->AddChildNode(NewNode, /*bRegenerateGuid=*/ false);
    }
    else
    {
        SCS->AddNode(NewNode);
    }

    FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(Blueprint);

    return NewNode->GetVariableName().ToString();
}
```

`RemoveComponentFromBlueprint` skeleton:

```cpp
bool UNodeAuthoringLibrary::RemoveComponentFromBlueprint(
    UBlueprint* Blueprint,
    FName VariableName)
{
    if (!Blueprint || !Blueprint->SimpleConstructionScript || VariableName.IsNone())
    {
        return false;
    }

    USimpleConstructionScript* SCS = Blueprint->SimpleConstructionScript;
    USCS_Node* Target = nullptr;
    for (USCS_Node* Node : SCS->GetAllNodes())
    {
        if (Node && Node->GetVariableName() == VariableName)
        {
            Target = Node;
            break;
        }
    }
    if (!Target)
    {
        return false;
    }

    FScopedTransaction Transaction(NSLOCTEXT("NodeAuthoring", "RemoveComponent", "Remove Component"));
    Blueprint->Modify();
    SCS->Modify();
    SCS->RemoveNodeAndPromoteChildren(Target);

    FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(Blueprint);
    return true;
}
```

### 5.3 Module dependencies

`plugin/NodeAuthoring/Source/NodeAuthoring/NodeAuthoring.Build.cs` already lists `Engine`, `UnrealEd`, `Kismet`, `BlueprintGraph`. Verify before adding anything. `FScopedTransaction` lives in `UnrealEd`; SCS types in `Engine`; `FBlueprintEditorUtils` in `UnrealEd`/`Kismet`. No new deps are expected. If the build complains, add `KismetCompiler` to `PrivateDependencyModuleNames`.

### 5.4 Python wiring

In `unreal_mcp.py`, replace the body of the `add_component` branch in `bp_write_node` (current lines 1718–1777) with:

```python
desired = unreal.Name(comp_name) if comp_name else unreal.Name()
var_name = unreal.NodeAuthoringLibrary.add_component_to_blueprint(bp, comp_class, desired)

if not var_name:
    result = {"ok": False, "error": "AddComponentToBlueprint failed", "class": class_path}
else:
    already_existed = (var_name == comp_name) if comp_name else False
    # When idempotency kicked in, the returned name was set by a prior call;
    # detect by comparing class membership before/after via list_components-equivalent walk.
    # (Implementation detail: if pre-call enumeration found a match, set already_existed True.)
    result = {"ok": True, "variable_name": var_name, "already_existed": already_existed}

unreal.BlueprintEditorLibrary.compile_blueprint(bp)
unreal.EditorAssetLibrary.save_loaded_asset(bp)
```

Keep `compile_blueprint` and `save_loaded_asset` — both retain their current roles. The `SubobjectDataSubsystem` import and helper code in this branch are removed. Tool descriptions in `bp_write_node` (~line 3007) and `bp_write_batch` (~line 3041) require no copy changes; the user-facing op is unchanged.

---

## 6. Test plan

The test plan maps each acceptance criterion to a concrete test. Tests live in `tests/test_integration.py` unless noted.

| AC | Test | What it asserts |
| --- | --- | --- |
| 1 | `TestComponents::test_add_static_mesh_component` (un-skip) | After `add_component(StaticMeshComponent)`, `list_components` includes `StaticMeshComponent`; BP compiles cleanly; saving and reloading the asset preserves the component. |
| 1 | `TestComponents::test_add_point_light_component` (un-skip) | Same, for `PointLightComponent`, plus assertion that the new node is attached under `DefaultSceneRoot`. |
| 2 | `TestSuiteStability::test_full_suite_five_runs` (new, opt-in via env flag `UNREAL_MCP_STRESS=1` so CI cost stays bounded) | Driver script that invokes the integration suite five times back-to-back against a single editor instance and asserts the editor PID is unchanged at the end. |
| 3 | `TestComponents::test_create_add_delete_loop_20x` (new) | Tight loop: `create_blueprint_asset_with_parent` → `add_component(StaticMeshComponent)` → `compile` → `save` → `delete_asset` × 20 in one editor session. Asserts editor PID is unchanged and no warnings of class `LogOutputDevice: Error` were emitted. |
| 4 | `TestComponents::test_add_component_idempotent` | Two consecutive `add_component(PointLightComponent, "Light1")` calls return the same `variable_name`; second call reports `already_existed: True`; `list_components` count is exactly 1. |
| 4 | `TestComponents::test_add_component_idempotent_different_desired_name` | First call with `name="Light1"`, second call with `name="Light2"` for the same class returns the original `Light1` and does not create `Light2`. |
| 5 | `TestComponents::test_scene_component_attaches_to_root` | After `add_component(StaticMeshComponent)`, the SCS hierarchy reports the new node as a child of `DefaultSceneRoot` (verified via `list_components` parent field, or a new lightweight inspector op if not present). |
| 5 | `TestComponents::test_non_scene_component_is_top_level` | After `add_component(ActorComponent_subclass)` (non-scene), the node is a top-level SCS node with no parent. |
| 5 | `TestComponents::test_component_default_values_match_editor` | Component class default object's `RelativeLocation`/`RelativeScale3D` (for scene components) match the values a `+ Add Component` action produces. Smoke-level — sentinel against accidental property overrides in `CreateNode`. |
| 6 | Existing 14 passing tests | Run unchanged. Suite must stay green. |

Additional unit-level coverage (not blocking AC but recommended):

- `TestComponents::test_remove_component_returns_true_when_present` — adds a component, removes it by variable name, asserts return value `true` and that `list_components` count drops by one.
- `TestComponents::test_remove_component_returns_false_for_missing_name` — asserts `false` for an unknown variable name with no side effects.
- `TestComponents::test_add_component_rejects_non_actor_blueprint` — creates a `UObject`-derived BP, calls `add_component`, asserts empty result and a warning in the log.

---

## 7. Risks and mitigations

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| `SCS->CreateNode` signature differs across UE 5.7 minor versions. | Low | Build break. | Pin to current 5.7 patch level in CI; if signatures drift, wrap behind a thin `#if ENGINE_MINOR_VERSION` shim. |
| Python's `unreal.Name()` empty-name handling does not map cleanly to `FName(NAME_None)`. | Low | First call may pass a malformed name and fail. | Have Python pass `unreal.Name("")` and have C++ treat both `NAME_None` and `FName(TEXT(""))` as "auto-generate". Add a unit test for both inputs. |
| Idempotency-by-class collides with users who legitimately want two `StaticMeshComponent`s on the same actor. | Medium | Surprise behaviour. | Preserves current Python behaviour; document the limit in the tool description and add a separate `add_component_unique` op in a follow-up if a user requests it. **Out of scope here.** |
| Removing a `DefaultSceneRoot` (it's also an SCS node) via `RemoveComponentFromBlueprint` corrupts the hierarchy. | Low | BP becomes unloadable. | In `RemoveComponentFromBlueprint`, refuse to remove a node that equals `SCS->GetDefaultSceneRootNode()`; return `false` and log. Add a test. |
| Some component classes register child sub-objects of their own (e.g. `USkeletalMeshComponent` in some templates). `MarkBlueprintAsStructurallyModified` is correct but the editor may need a Reinstance pass. | Medium | Live editor windows show stale property panels until reopened. | Acceptable for an MCP-driven workflow where the user is not staring at the BP editor at the moment of authoring. Document and move on. |
| The new function silently swallows failures (returns empty string). | Medium | Hard-to-diagnose user complaints. | Always `UE_LOG(LogNodeAuthoring, Warning, ...)` with the BP name and reason on every empty-string return. The Python side already mirrors that into its JSON `error` field. |
| Save-after-compile in Python becomes unnecessary once the assertion is fixed. | Low | Slightly slower. | Keep it. It is cheap, harmless, and protects against unrelated transient flakiness. Revisit only if benchmarks require it. |

---

## 8. Rollout checklist

**Plugin (`plugin/NodeAuthoring/`)**

- [ ] Add `AddComponentToBlueprint` declaration to `Public/NodeAuthoringLibrary.h`.
- [ ] Add `RemoveComponentFromBlueprint` declaration to `Public/NodeAuthoringLibrary.h`.
- [ ] Add definitions to `Private/NodeAuthoringLibrary.cpp`, with required `#include`s.
- [ ] Verify `NodeAuthoring.Build.cs` deps; add `KismetCompiler` only if the linker requires it.
- [ ] Build the plugin against UE 5.7. Resolve warnings.
- [ ] Confirm the new `UFUNCTION`s appear in the Editor Python bindings via `dir(unreal.NodeAuthoringLibrary)`.

**Python server (`unreal_mcp.py`)**

- [ ] Replace the `add_component` block in `bp_write_node` (lines 1718–1777) with the C++ call + compile + save tail.
- [ ] Preserve the JSON return shape (`ok`, `variable_name`, `already_existed`, `error`).
- [ ] Implement idempotency detection: enumerate components before the call so `already_existed` can be reported truthfully (the C++ returns the same name in either case).
- [ ] Remove now-dead helpers and `SubobjectDataSubsystem` import lines unique to this code path.
- [ ] Leave the `bp_write_node` description (~line 3007) and `bp_write_batch` op list (~line 3041) untouched.

**Tests (`tests/test_integration.py`)**

- [ ] Remove `@unittest.skip` on `TestComponents`.
- [ ] Update the skip's docstring (it currently points at this brief) — replace with a normal class docstring.
- [ ] Add `test_create_add_delete_loop_20x` (AC 3).
- [ ] Add `test_add_component_idempotent` and `test_add_component_idempotent_different_desired_name` (AC 4).
- [ ] Add `test_scene_component_attaches_to_root`, `test_non_scene_component_is_top_level`, `test_component_default_values_match_editor` (AC 5).
- [ ] Add `test_remove_component_*` trio.
- [ ] Add the opt-in `TestSuiteStability::test_full_suite_five_runs` driver behind `UNREAL_MCP_STRESS=1`.

**Verification**

- [ ] Run the full integration suite locally — expect 16 passed / 0 skipped.
- [ ] Run it 5× back-to-back in the same editor session. Editor PID stable, no Object.h assertion in the log.
- [ ] Smoke test from Claude Code: ask for a "lightbulb actor with a PointLight and a StaticMesh", then ask to delete it. Editor survives.
- [ ] Inspect a generated BP in the editor: Components panel shows the new component with the same icon and defaults as a `+ Add Component` action.

**Documentation**

- [ ] Update `plugin/NodeAuthoring/README.md` (or the equivalent surface) with the two new functions and their idempotency contract.
- [ ] Add a changelog entry in the repo root: "Replaced Python-side component authoring with C++ SCS path; fixes Object.h crash on BP delete."
- [ ] Note in the MCP tool description for `bp_write_node` that `add_component` is idempotent by class — only if the description does not already say so.

**Merge gate**

- [ ] All of AC 1–6 demonstrably pass on a clean checkout in one editor session.
- [ ] No new warnings in `NodeAuthoring.cpp` or `unreal_mcp.py`.
- [ ] Commit message references this PRD path so future readers can find the reasoning.

---

## 9. References

- `plugin/NodeAuthoring/Source/NodeAuthoring/Public/NodeAuthoringLibrary.h:34` — `AddNodeToGraph` signature pattern.
- `plugin/NodeAuthoring/Source/NodeAuthoring/Private/NodeAuthoringLibrary.cpp:52` — `AddNodeToGraph` body (transaction + Modify + create + Mark…Modified).
- `unreal_mcp.py:1718–1777` — current `add_component` implementation, to be replaced.
- `tests/test_integration.py::TestComponents` — currently skipped; un-skip target.
- Crash signature: `Assertion failed: Test [File: …\Object.h] [Line: 1888]` during package GC after `EditorAssetLibrary.delete_asset` on a BP previously modified by `SubobjectDataSubsystem.add_new_subobject`.
