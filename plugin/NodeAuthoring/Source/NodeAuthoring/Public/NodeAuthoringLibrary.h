#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "NodeAuthoringLibrary.generated.h"

class UEdGraph;
class UK2Node;
class UK2Node_CallFunction;
class UK2Node_VariableGet;
class UK2Node_VariableSet;
class UK2Node_CustomEvent;
class UK2Node_Event;
class UK2Node_InputKey;
class UK2Node_EnhancedInputAction;
class UInputAction;
class UActorComponent;
class UBlueprint;

/**
 * Blueprint-callable graph authoring utilities exposed to Python via MCP.
 * All methods operate on source graph objects (not compiled class graphs).
 */
UCLASS()
class NODEAUTHORING_API UNodeAuthoringLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/**
	 * Add a new node of the given K2Node subclass to a graph.
	 * Returns the node's UObject name (e.g. "K2Node_IfThenElse_3") on success, empty string on failure.
	 * Call CompileBlueprint after all edits are done.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static FString AddNodeToGraph(UEdGraph* Graph, TSubclassOf<UK2Node> NodeClass, int32 X, int32 Y);

	/**
	 * Connect two pins by node name + pin name within the same graph.
	 * Triggers schema connection validation — returns true if the connection was made.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool ConnectGraphPins(
		UEdGraph* Graph,
		const FString& FromNodeName, const FString& FromPinName,
		const FString& ToNodeName,   const FString& ToPinName);

	/**
	 * Set FunctionReference on a K2Node_CallFunction by member name.
	 * bSelfContext=true means "call on self"; MemberParent is the class path for non-self calls,
	 * e.g. "/Script/Engine.Actor".  Pass empty MemberParent with bSelfContext=true for self calls.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool SetCallFunctionReference(
		UK2Node_CallFunction* Node,
		const FString& MemberName,
		bool bSelfContext,
		const FString& MemberParent);

	/**
	 * Set VariableReference on a K2Node_VariableGet or K2Node_VariableSet node.
	 * VarGuidHex is the 32-hex GUID string from bp_inspect output; pass empty to use name-only lookup.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool SetVariableReference(
		UK2Node* Node,
		const FString& VariableName,
		const FString& VarGuidHex,
		bool bSelfContext);

	/**
	 * Set the name and default pin values on a K2Node_CustomEvent node.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool SetCustomEventName(UK2Node_CustomEvent* Node, const FString& EventName);

	/**
	 * Reconstruct a node (rebuilds its pins) after changing its reference.
	 * Must be called after SetCallFunctionReference / SetVariableReference.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static void ReconstructNode(UK2Node* Node);

	/**
	 * Find a node by name within a graph (returns nullptr if not found).
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static UK2Node* FindNodeByName(UEdGraph* Graph, const FString& NodeName);

	/**
	 * Find a graph by name within a Blueprint (handles EventGraph + function graphs).
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static UEdGraph* FindGraphByName(UBlueprint* Blueprint, const FString& GraphName);

	/**
	 * Return all node names in a graph, space-separated, for Python enumeration.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static FString ListNodeNames(UEdGraph* Graph);

	/**
	 * Set the DefaultValue string on an input pin by name.
	 * Use this to configure key names (e.g. "E"), numeric defaults, enum values, etc.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool SetPinDefaultValue(UK2Node* Node, const FString& PinName, const FString& Value);

	/**
	 * Configure a K2Node_Event to override a parent-class or interface function.
	 * MemberParent: optional full _C class path — if set, looks up FunctionName there instead of BP's parent class.
	 * Use for interface event overrides, e.g. '/Game/BPI_Interactable.BPI_Interactable_C'.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool ConfigureEventNode(UK2Node_Event* Node, FName FunctionName, bool bOverrideParent, const FString& MemberParent = TEXT(""));

	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool SetInputKeyNode(UK2Node_InputKey* Node, FName KeyName);

	/** Add a node by short C++ class name (e.g. "K2Node_FlipFlop") — no need to know the module path. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static FString AddNodeByClassName(UEdGraph* Graph, const FString& ClassName, int32 X, int32 Y);

	/** Return the full /Script/Module.Class path of a K2Node subclass by short name, for diagnostics. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static FString FindK2NodeClassPath(const FString& ClassName);

	/** List all pins on a node as "dir:name" space-separated, e.g. "in:execute out:then". */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static FString ListNodePins(UK2Node* Node);

	/**
	 * Add an input or output parameter pin to a user-defined function graph.
	 * PinTypeString: bool|int|int64|float|double|string|name|text|vector|rotator|transform
	 * bIsInput=true adds to the FunctionEntry (function inputs), false adds to FunctionResult (outputs).
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool AddFunctionPin(UEdGraph* Graph, const FString& PinName, const FString& PinTypeString, bool bIsInput);

	/**
	 * Implement an interface on a Blueprint.
	 * InterfaceClassPath: full _C class path, e.g. '/Game/Interactable/BPI_Interactable.BPI_Interactable_C'
	 * No-ops (returns true) if already implemented.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool ImplementInterface(UBlueprint* Blueprint, const FString& InterfaceClassPath);

	/** Break the connection between two specific pins. Returns false if the pins aren't connected. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool DisconnectPins(
		UEdGraph* Graph,
		const FString& FromNodeName, const FString& FromPinName,
		const FString& ToNodeName,   const FString& ToPinName);

	/** Remove a node from a graph, breaking all its connections first. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool DeleteNode(UEdGraph* Graph, const FString& NodeName);

	/** Set the InputAction reference on a K2Node_EnhancedInputAction node and reconstruct it. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool ConfigureEnhancedInputActionNode(UK2Node* Node, UInputAction* InputAction);

	/**
	 * Add a component template to a Blueprint via direct SCS manipulation —
	 * bypasses SubobjectDataSubsystem to avoid the UE 5.7 Object.h assertion
	 * that fires when a BP modified via that subsystem is later deleted.
	 *
	 * Returns the variable name of the added component on success ("Mesh",
	 * "PointLight1", ...), or an empty string on failure. Marks the BP as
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
	 * Refuses to remove the DefaultSceneRoot. Marks the BP structurally modified.
	 *
	 * Useful for tests and for Python-side teardown helpers that clear
	 * components before deleting an asset.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool RemoveComponentFromBlueprint(
		UBlueprint* Blueprint,
		FName VariableName);

	/**
	 * Returns true if the Blueprint's SCS already contains a node whose
	 * ComponentClass matches the given class. Used by Python callers to
	 * report idempotency truthfully — UE 5.7's Python SubobjectDataSubsystem
	 * bindings return unreliable handle data, so this C++-side check is the
	 * only dependable way to inspect SCS contents from outside.
	 */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool BlueprintHasComponentClass(
		UBlueprint* Blueprint,
		TSubclassOf<UActorComponent> ComponentClass);

	// ── Inspection ───────────────────────────────────────────────────────────

	/** Returns all graph names in a Blueprint as a JSON array of strings.
	 *  Covers UbergraphPages (EventGraph), FunctionGraphs, and MacroGraphs.
	 *  Returns "[]" if Blueprint is null. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring|Inspection")
	static FString GetGraphNames(UBlueprint* Blueprint);

	/** Returns all nodes in the named graph as a JSON object.
	 *  Each node includes: name, type, title, x, y, comment, and a pins array
	 *  where each pin has name, direction, type, optional default_value, and
	 *  connected_to (array of {node, pin} pairs).
	 *  GraphName: "EventGraph" for the main graph, function name for others.
	 *  Returns empty string if Blueprint or graph is not found. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring|Inspection")
	static FString GetGraphNodes(UBlueprint* Blueprint, FName GraphName);

	/** Returns the SCS component tree as a JSON array.
	 *  Each entry: name, class, parent, and transform properties from the
	 *  component template (relative_location, relative_rotation, relative_scale3d,
	 *  visible for scene components).
	 *  Returns "[]" if Blueprint has no SCS (non-Actor Blueprints). */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring|Inspection")
	static FString GetComponentTree(UBlueprint* Blueprint);

	// ── Component template authoring (added 2026-04-29) ──────────────────────

	/** Promote an SCS component to root, replacing the existing root.
	 *  Handles inherited DefaultSceneRoot correctly without going through
	 *  SubobjectDataSubsystem (which corrupts BPs in UE 5.7 — see
	 *  AddComponentToBlueprint comment).
	 *  Returns true on success. False if Blueprint/SCS missing or VarName not found. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool PromoteComponentToRoot(UBlueprint* Blueprint, FName VariableName);

	/** Configure a StaticMeshComponent template's common physics/mesh/collision properties
	 *  in one call. Operates on the SCS template (not a CDO instance), so changes
	 *  propagate to all instances and persist across compiles.
	 *  Returns true on success. False if Blueprint/SCS missing, VarName not found,
	 *  or the named component isn't a StaticMeshComponent.
	 *  Pass MassKg <= 0 to skip mass override. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static bool SetStaticMeshComponentDefaults(
		UBlueprint* Blueprint,
		FName VariableName,
		UStaticMesh* Mesh,
		bool bSimulatePhysics,
		bool bNotifyRigidBodyCollision,
		float MassKg,
		FName CollisionProfile,
		bool bGenerateOverlapEvents);

	/** Spawn and configure a K2Node_ComponentBoundEvent for ComponentVarName.DelegateName.
	 *  E.g. BindComponentEvent(EventGraph, "Mesh", "OnComponentHit", 0, 0)
	 *  spawns the bound-event node, sets DelegatePropertyName / ComponentPropertyName /
	 *  EventReference / DelegateOwnerClass, and reconstructs.
	 *  Returns the node's UObject name on success ("K2Node_ComponentBoundEvent_3"),
	 *  empty string on failure (component not found, delegate not found, etc.).
	 *  Call CompileBlueprint after wiring the resulting node. */
	UFUNCTION(BlueprintCallable, Category="NodeAuthoring")
	static FString BindComponentEvent(
		UEdGraph* Graph,
		FName ComponentVarName,
		FName DelegateName,
		int32 X,
		int32 Y);
};
