#include "NodeAuthoringLibrary.h"

#include "Dom/JsonObject.h"
#include "Dom/JsonValue.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonWriter.h"

#include "K2Node.h"
#include "K2Node_CallFunction.h"
#include "K2Node_VariableGet.h"
#include "K2Node_VariableSet.h"
#include "K2Node_CustomEvent.h"
#include "K2Node_Event.h"
#include "K2Node_ComponentBoundEvent.h"
#include "K2Node_InputKey.h"
#include "K2Node_EnhancedInputAction.h"
#include "InputAction.h"
#include "K2Node_FunctionEntry.h"
#include "K2Node_FunctionResult.h"
#include "EdGraph/EdGraph.h"
#include "EdGraph/EdGraphSchema.h"
#include "EdGraphSchema_K2.h"
#include "Engine/Blueprint.h"
#include "Engine/SCS_Node.h"
#include "Engine/SimpleConstructionScript.h"
#include "Components/ActorComponent.h"
#include "Components/SceneComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "PhysicsEngine/BodyInstance.h"
#include "GameFramework/Actor.h"
#include "Kismet2/BlueprintEditorUtils.h"
#include "ScopedTransaction.h"

DEFINE_LOG_CATEGORY_STATIC(LogNodeAuthoring, Log, All);

// ── Helpers ───────────────────────────────────────────────────────────────────

static UK2Node* FindNode(UEdGraph* Graph, const FString& Name)
{
	if (!Graph) return nullptr;
	for (UEdGraphNode* N : Graph->Nodes)
	{
		if (N && N->GetName() == Name)
		{
			return Cast<UK2Node>(N);
		}
	}
	return nullptr;
}

static UEdGraphPin* FindPin(UK2Node* Node, const FString& PinName, EEdGraphPinDirection Dir)
{
	if (!Node) return nullptr;
	for (UEdGraphPin* P : Node->Pins)
	{
		if (P && P->PinName.ToString() == PinName)
		{
			if (Dir == EGPD_MAX || P->Direction == Dir)
				return P;
		}
	}
	return nullptr;
}

// ── Public API ────────────────────────────────────────────────────────────────

FString UNodeAuthoringLibrary::AddNodeToGraph(UEdGraph* Graph, TSubclassOf<UK2Node> NodeClass, int32 X, int32 Y)
{
	if (!Graph || !NodeClass)
		return FString();

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "AddNode", "Add Node"));
	Graph->Modify();

	UK2Node* NewNode = NewObject<UK2Node>(Graph, NodeClass, NAME_None, RF_Transactional);
	if (!NewNode)
		return FString();

	NewNode->NodePosX = X;
	NewNode->NodePosY = Y;
	Graph->AddNode(NewNode, /*bFromUI=*/false, /*bSelectNewNode=*/false);
	NewNode->CreateNewGuid();
	NewNode->PostPlacedNewNode();
	NewNode->AllocateDefaultPins();
	NewNode->NodeConnectionListChanged();

	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(Graph));

	return NewNode->GetName();
}

bool UNodeAuthoringLibrary::ConnectGraphPins(
	UEdGraph* Graph,
	const FString& FromNodeName, const FString& FromPinName,
	const FString& ToNodeName,   const FString& ToPinName)
{
	if (!Graph) return false;

	UK2Node* FromNode = FindNode(Graph, FromNodeName);
	UK2Node* ToNode   = FindNode(Graph, ToNodeName);
	if (!FromNode || !ToNode) return false;

	UEdGraphPin* FromPin = FindPin(FromNode, FromPinName, EGPD_Output);
	UEdGraphPin* ToPin   = FindPin(ToNode,   ToPinName,   EGPD_Input);
	if (!FromPin || !ToPin) return false;

	const UEdGraphSchema* Schema = Graph->GetSchema();
	if (!Schema) return false;

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "ConnectPins", "Connect Pins"));
	Graph->Modify();
	FromNode->Modify();
	ToNode->Modify();

	const FPinConnectionResponse Resp = Schema->CanCreateConnection(FromPin, ToPin);
	if (Resp.Response == CONNECT_RESPONSE_DISALLOW)
		return false;

	Schema->TryCreateConnection(FromPin, ToPin);
	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(Graph));
	return true;
}

bool UNodeAuthoringLibrary::SetCallFunctionReference(
	UK2Node_CallFunction* Node,
	const FString& MemberName,
	bool bSelfContext,
	const FString& MemberParent)
{
	if (!Node) return false;

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "SetFuncRef", "Set Function Reference"));
	Node->Modify();

	FMemberReference Ref;
	if (bSelfContext)
	{
		// SetSelfMember(bSelfContext=true) produces "no scope supplied" warnings when
		// ResolveMember is called without a SelfScope (asset validation, save pipeline).
		// Using SetExternalMember with the BP's own GeneratedClass is semantically
		// identical for same-BP calls and never warns (bSelfContext stays false).
		UBlueprint* OwnerBP = FBlueprintEditorUtils::FindBlueprintForGraph(Node->GetGraph());
		UClass* BPClass = OwnerBP ? OwnerBP->GeneratedClass : nullptr;
		if (BPClass)
		{
			UFunction* Fn = BPClass->FindFunctionByName(*MemberName);
			if (Fn)
				Ref.SetFromField<UFunction>(Fn, /*bIsConsideredSelfContext=*/false);
			else
				Ref.SetExternalMember(*MemberName, BPClass);
		}
		else
			Ref.SetSelfMember(*MemberName);
	}
	else if (!MemberParent.IsEmpty())
	{
		UClass* ParentClass = LoadClass<UObject>(nullptr, *MemberParent);
		if (ParentClass)
		{
			UFunction* Fn = ParentClass->FindFunctionByName(*MemberName);
			if (Fn)
				Ref.SetFromField<UFunction>(Fn, /*bIsConsideredSelfContext=*/false);
			else
				Ref.SetExternalMember(*MemberName, ParentClass);
		}
	}
	else
	{
		Ref.SetSelfMember(*MemberName);
	}

	Node->FunctionReference = Ref;
	Node->ReconstructNode();

	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(Node->GetGraph()));
	return true;
}

bool UNodeAuthoringLibrary::SetVariableReference(
	UK2Node* Node,
	const FString& VariableName,
	const FString& VarGuidHex,
	bool bSelfContext)
{
	if (!Node) return false;

	FMemberReference Ref;
	if (bSelfContext)
	{
		// SetSelfMember(bSelfContext=true) warns "no scope supplied" whenever
		// ResolveMember is called without a SelfScope — this happens during the
		// asset-validation save pipeline regardless of whether a GUID is present.
		// SetExternalMember with the BP's own GeneratedClass is semantically identical
		// for same-BP variables and never fires the warning (bSelfContext stays false).
		// K2Node_VariableGet/Set: ShouldDrawSelfPin() returns !IsSelfContext().
		// SetExternalMember sets bSelfContext=false → target pin appears and is
		// required → "invalid target" compile error when unconnected.
		// SetSelfMember keeps bSelfContext=true → no target pin, resolves through
		// self. bSelfContext warnings during asset-validation saves are the accepted
		// trade-off — they are normal UE behavior for any self-context variable node.
		UBlueprint* OwnerBP = FBlueprintEditorUtils::FindBlueprintForGraph(Node->GetGraph());
		FGuid VarGuid;
		if (!VarGuidHex.IsEmpty())
		{
			FGuid::Parse(VarGuidHex, VarGuid);
		}
		else if (OwnerBP)
		{
			for (const FBPVariableDescription& Var : OwnerBP->NewVariables)
			{
				if (Var.VarName == *VariableName) { VarGuid = Var.VarGuid; break; }
			}
		}
		VarGuid.IsValid() ? Ref.SetSelfMember(*VariableName, VarGuid)
		                  : Ref.SetSelfMember(*VariableName);
	}
	else
		Ref.SetExternalMember(*VariableName, UObject::StaticClass());

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "SetVarRef", "Set Variable Reference"));
	Node->Modify();

	if (UK2Node_VariableGet* GetNode = Cast<UK2Node_VariableGet>(Node))
		GetNode->VariableReference = Ref;
	else if (UK2Node_VariableSet* SetNode = Cast<UK2Node_VariableSet>(Node))
		SetNode->VariableReference = Ref;
	else
		return false;

	Node->ReconstructNode();
	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(Node->GetGraph()));
	return true;
}

bool UNodeAuthoringLibrary::SetCustomEventName(UK2Node_CustomEvent* Node, const FString& EventName)
{
	if (!Node) return false;
	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "SetEventName", "Set Custom Event Name"));
	Node->Modify();
	Node->CustomFunctionName = *EventName;
	Node->ReconstructNode();
	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(Node->GetGraph()));
	return true;
}

bool UNodeAuthoringLibrary::SetPinDefaultValue(UK2Node* Node, const FString& PinName, const FString& Value)
{
	if (!Node) return false;
	UEdGraphPin* Pin = FindPin(Node, PinName, EGPD_Input);
	if (!Pin) return false;
	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "SetPinDefault", "Set Pin Default"));
	Node->Modify();
	Pin->DefaultValue = Value;
	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(Node->GetGraph()));
	return true;
}

bool UNodeAuthoringLibrary::ConfigureEventNode(UK2Node_Event* Node, FName FunctionName, bool bOverrideParent, const FString& MemberParent)
{
	if (!Node) return false;
	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "ConfigureEvent", "Configure Event Node"));
	Node->Modify();
	UBlueprint* BP = FBlueprintEditorUtils::FindBlueprintForGraph(Node->GetGraph());

	UClass* LookupClass = nullptr;
	if (!MemberParent.IsEmpty())
	{
		LookupClass = LoadObject<UClass>(nullptr, *MemberParent);
	}
	if (!LookupClass)
	{
		LookupClass = BP ? BP->ParentClass : nullptr;
	}

	UFunction* Func = LookupClass ? LookupClass->FindFunctionByName(FunctionName) : nullptr;
	if (Func)
		Node->EventReference.SetFromField<UFunction>(Func, false);
	else
		Node->EventReference.SetExternalMember(FunctionName, LookupClass ? LookupClass : UObject::StaticClass());
	Node->bOverrideFunction = bOverrideParent;
	Node->ReconstructNode();
	if (BP) FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return true;
}

bool UNodeAuthoringLibrary::SetInputKeyNode(UK2Node_InputKey* Node, FName KeyName)
{
	if (!Node) return false;
	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "SetInputKey", "Set Input Key"));
	Node->Modify();
	Node->InputKey = FKey(KeyName);
	Node->ReconstructNode();
	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(Node->GetGraph()));
	return true;
}

void UNodeAuthoringLibrary::ReconstructNode(UK2Node* Node)
{
	if (!Node) return;
	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "Reconstruct", "Reconstruct Node"));
	Node->Modify();
	Node->ReconstructNode();
}

FString UNodeAuthoringLibrary::FindK2NodeClassPath(const FString& ClassName)
{
	for (TObjectIterator<UClass> It; It; ++It)
	{
		if (It->GetName() == ClassName && It->IsChildOf(UK2Node::StaticClass()))
			return It->GetPathName();
	}
	return FString();
}

FString UNodeAuthoringLibrary::AddNodeByClassName(UEdGraph* Graph, const FString& ClassName, int32 X, int32 Y)
{
	if (!Graph) return FString();
	UClass* NodeClass = nullptr;
	for (TObjectIterator<UClass> It; It; ++It)
	{
		if (It->GetName() == ClassName && It->IsChildOf(UK2Node::StaticClass()))
		{
			NodeClass = *It;
			break;
		}
	}
	if (!NodeClass) return FString();
	return AddNodeToGraph(Graph, NodeClass, X, Y);
}

FString UNodeAuthoringLibrary::ListNodePins(UK2Node* Node)
{
	if (!Node) return FString();
	TArray<FString> Parts;
	for (UEdGraphPin* P : Node->Pins)
	{
		if (P)
		{
			FString Dir = (P->Direction == EGPD_Input) ? TEXT("in") : TEXT("out");
			Parts.Add(Dir + TEXT(":") + P->PinName.ToString());
		}
	}
	return FString::Join(Parts, TEXT(" "));
}

UK2Node* UNodeAuthoringLibrary::FindNodeByName(UEdGraph* Graph, const FString& NodeName)
{
	return FindNode(Graph, NodeName);
}

UEdGraph* UNodeAuthoringLibrary::FindGraphByName(UBlueprint* Blueprint, const FString& GraphName)
{
	if (!Blueprint) return nullptr;
	for (UEdGraph* G : Blueprint->UbergraphPages)
		if (G && G->GetName() == GraphName) return G;
	for (UEdGraph* G : Blueprint->FunctionGraphs)
		if (G && G->GetName() == GraphName) return G;
	for (UEdGraph* G : Blueprint->MacroGraphs)
		if (G && G->GetName() == GraphName) return G;
	return nullptr;
}

FString UNodeAuthoringLibrary::ListNodeNames(UEdGraph* Graph)
{
	if (!Graph) return FString();
	TArray<FString> Names;
	for (UEdGraphNode* N : Graph->Nodes)
		if (N) Names.Add(N->GetName());
	return FString::Join(Names, TEXT(" "));
}

static FEdGraphPinType PinTypeFromString(const FString& TypeStr)
{
	FEdGraphPinType T;
	if      (TypeStr == "bool")                    { T.PinCategory = UEdGraphSchema_K2::PC_Boolean; }
	else if (TypeStr == "int")                     { T.PinCategory = UEdGraphSchema_K2::PC_Int; }
	else if (TypeStr == "int64")                   { T.PinCategory = UEdGraphSchema_K2::PC_Int64; }
	else if (TypeStr == "float")                   { T.PinCategory = UEdGraphSchema_K2::PC_Real; T.PinSubCategory = UEdGraphSchema_K2::PC_Float; }
	else if (TypeStr == "double")                  { T.PinCategory = UEdGraphSchema_K2::PC_Real; T.PinSubCategory = UEdGraphSchema_K2::PC_Double; }
	else if (TypeStr == "string")                  { T.PinCategory = UEdGraphSchema_K2::PC_String; }
	else if (TypeStr == "name")                    { T.PinCategory = UEdGraphSchema_K2::PC_Name; }
	else if (TypeStr == "text")                    { T.PinCategory = UEdGraphSchema_K2::PC_Text; }
	else if (TypeStr == "vector")                  { T.PinCategory = UEdGraphSchema_K2::PC_Struct; T.PinSubCategoryObject = TBaseStructure<FVector>::Get(); }
	else if (TypeStr == "rotator")                 { T.PinCategory = UEdGraphSchema_K2::PC_Struct; T.PinSubCategoryObject = TBaseStructure<FRotator>::Get(); }
	else if (TypeStr == "transform")               { T.PinCategory = UEdGraphSchema_K2::PC_Struct; T.PinSubCategoryObject = TBaseStructure<FTransform>::Get(); }
	else if (TypeStr == "object_ref")              { T.PinCategory = UEdGraphSchema_K2::PC_Object; T.PinSubCategoryObject = UObject::StaticClass(); }
	else                                           { T.PinCategory = UEdGraphSchema_K2::PC_Boolean; }
	return T;
}

bool UNodeAuthoringLibrary::AddFunctionPin(UEdGraph* Graph, const FString& PinName, const FString& PinTypeString, bool bIsInput)
{
	if (!Graph) return false;

	FEdGraphPinType PinType = PinTypeFromString(PinTypeString);

	if (bIsInput)
	{
		UK2Node_FunctionEntry* Entry = nullptr;
		for (UEdGraphNode* N : Graph->Nodes)
		{
			Entry = Cast<UK2Node_FunctionEntry>(N);
			if (Entry) break;
		}
		if (!Entry) return false;

		const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "AddFuncInputPin", "Add Function Input Pin"));
		Entry->Modify();

		TSharedPtr<FUserPinInfo> NewPin = MakeShareable(new FUserPinInfo());
		NewPin->PinName = *PinName;
		NewPin->PinType = PinType;
		NewPin->DesiredPinDirection = EGPD_Output; // Entry outputs = function inputs from caller's perspective
		Entry->UserDefinedPins.Add(NewPin);
		Entry->ReconstructNode();
	}
	else
	{
		UK2Node_FunctionResult* Result = nullptr;
		for (UEdGraphNode* N : Graph->Nodes)
		{
			Result = Cast<UK2Node_FunctionResult>(N);
			if (Result) break;
		}
		if (!Result) return false;

		const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "AddFuncOutputPin", "Add Function Output Pin"));
		Result->Modify();

		TSharedPtr<FUserPinInfo> NewPin = MakeShareable(new FUserPinInfo());
		NewPin->PinName = *PinName;
		NewPin->PinType = PinType;
		NewPin->DesiredPinDirection = EGPD_Input; // Result inputs = function outputs from caller's perspective
		Result->UserDefinedPins.Add(NewPin);
		Result->ReconstructNode();
	}

	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(Graph));
	return true;
}

bool UNodeAuthoringLibrary::DisconnectPins(
	UEdGraph* Graph,
	const FString& FromNodeName, const FString& FromPinName,
	const FString& ToNodeName,   const FString& ToPinName)
{
	if (!Graph) return false;

	UK2Node* FromNode = FindNode(Graph, FromNodeName);
	UK2Node* ToNode   = FindNode(Graph, ToNodeName);
	if (!FromNode || !ToNode) return false;

	UEdGraphPin* FromPin = FindPin(FromNode, FromPinName, EGPD_Output);
	UEdGraphPin* ToPin   = FindPin(ToNode,   ToPinName,   EGPD_Input);
	if (!FromPin || !ToPin) return false;

	const UEdGraphSchema* Schema = Graph->GetSchema();
	if (!Schema) return false;

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "DisconnectPins", "Disconnect Pins"));
	Graph->Modify();
	FromNode->Modify();
	ToNode->Modify();

	Schema->BreakSinglePinLink(FromPin, ToPin);
	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(Graph));
	return true;
}

bool UNodeAuthoringLibrary::DeleteNode(UEdGraph* Graph, const FString& NodeName)
{
	if (!Graph) return false;

	UK2Node* Node = FindNode(Graph, NodeName);
	if (!Node) return false;

	UBlueprint* BP = FBlueprintEditorUtils::FindBlueprintForGraph(Graph);
	if (!BP) return false;

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "DeleteNode", "Delete Node"));
	FBlueprintEditorUtils::RemoveNode(BP, Node, /*bDontRecompile=*/true);
	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return true;
}

bool UNodeAuthoringLibrary::ConfigureEnhancedInputActionNode(UK2Node* Node, UInputAction* InputAction)
{
	if (!Node || !InputAction) return false;
	UK2Node_EnhancedInputAction* EIANode = Cast<UK2Node_EnhancedInputAction>(Node);
	if (!EIANode) return false;
	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "ConfigureEIA", "Configure EnhancedInputAction Node"));
	EIANode->Modify();
	EIANode->InputAction = InputAction;
	EIANode->ReconstructNode();
	FBlueprintEditorUtils::MarkBlueprintAsModified(FBlueprintEditorUtils::FindBlueprintForGraph(EIANode->GetGraph()));
	return true;
}

bool UNodeAuthoringLibrary::ImplementInterface(UBlueprint* Blueprint, const FString& InterfaceClassPath)
{
	if (!Blueprint) return false;

	// Load the interface _C class to verify it exists and check for duplicates
	UClass* InterfaceClass = LoadObject<UClass>(nullptr, *InterfaceClassPath);
	if (!InterfaceClass)
		return false;

	for (const FBPInterfaceDescription& Desc : Blueprint->ImplementedInterfaces)
	{
		if (Desc.Interface && Desc.Interface == InterfaceClass)
			return true; // already implemented
	}

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "ImplementIface", "Implement Interface"));
	Blueprint->Modify();
	FBlueprintEditorUtils::ImplementNewInterface(Blueprint, FTopLevelAssetPath(InterfaceClass));
	return true;
}

// ── Component authoring (SCS direct path) ────────────────────────────────────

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
		UE_LOG(LogNodeAuthoring, Warning,
			TEXT("AddComponentToBlueprint: CreateNode returned null for %s on %s"),
			*ComponentClass->GetName(), *Blueprint->GetName());
		Transaction.Cancel();
		return FString();
	}

	const bool bIsSceneComponent = ComponentClass->IsChildOf(USceneComponent::StaticClass());
	USCS_Node* DefaultRoot = SCS->GetDefaultSceneRootNode();

	if (bIsSceneComponent && DefaultRoot && DefaultRoot != NewNode)
	{
		// Second arg is bAddToAllNodes (not bRegenerateGuid) — must be true so
		// SCS->GetAllNodes() returns the new node for later idempotency lookups.
		DefaultRoot->AddChildNode(NewNode, /*bAddToAllNodes=*/ true);
	}
	else
	{
		SCS->AddNode(NewNode);
	}

	FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(Blueprint);

	return NewNode->GetVariableName().ToString();
}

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

	// Refuse to remove the DefaultSceneRoot — removing it corrupts the SCS hierarchy.
	if (Target == SCS->GetDefaultSceneRootNode())
	{
		UE_LOG(LogNodeAuthoring, Warning,
			TEXT("RemoveComponentFromBlueprint: refusing to remove DefaultSceneRoot on %s"),
			*Blueprint->GetName());
		return false;
	}

	const FScopedTransaction Transaction(NSLOCTEXT("NodeAuthoring", "RemoveComponent", "Remove Component"));
	Blueprint->Modify();
	SCS->Modify();
	SCS->RemoveNodeAndPromoteChildren(Target);

	FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(Blueprint);
	return true;
}

bool UNodeAuthoringLibrary::BlueprintHasComponentClass(
	UBlueprint* Blueprint,
	TSubclassOf<UActorComponent> ComponentClass)
{
	if (!Blueprint || !ComponentClass || !Blueprint->SimpleConstructionScript)
	{
		return false;
	}
	for (USCS_Node* Node : Blueprint->SimpleConstructionScript->GetAllNodes())
	{
		if (Node && Node->ComponentClass == ComponentClass.Get())
		{
			return true;
		}
	}
	return false;
}

// ── Inspection ────────────────────────────────────────────────────────────────

FString UNodeAuthoringLibrary::GetGraphNames(UBlueprint* Blueprint)
{
	TArray<TSharedPtr<FJsonValue>> NamesArr;
	if (Blueprint)
	{
		for (UEdGraph* G : Blueprint->UbergraphPages)
			if (G) NamesArr.Add(MakeShared<FJsonValueString>(G->GetName()));
		for (UEdGraph* G : Blueprint->FunctionGraphs)
			if (G) NamesArr.Add(MakeShared<FJsonValueString>(G->GetName()));
		for (UEdGraph* G : Blueprint->MacroGraphs)
			if (G) NamesArr.Add(MakeShared<FJsonValueString>(G->GetName()));
	}
	FString Output;
	TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Output);
	FJsonSerializer::Serialize(NamesArr, Writer);
	return Output;
}

FString UNodeAuthoringLibrary::GetGraphNodes(UBlueprint* Blueprint, FName GraphName)
{
	if (!Blueprint) return TEXT("");

	UEdGraph* TargetGraph = FindGraphByName(Blueprint, GraphName.ToString());
	if (!TargetGraph) return TEXT("");

	TArray<TSharedPtr<FJsonValue>> NodesArr;
	for (UEdGraphNode* Node : TargetGraph->Nodes)
	{
		if (!Node) continue;

		TSharedPtr<FJsonObject> NodeObj = MakeShared<FJsonObject>();
		NodeObj->SetStringField(TEXT("name"), Node->GetName());
		NodeObj->SetStringField(TEXT("type"), Node->GetClass()->GetName());
		NodeObj->SetStringField(TEXT("title"), Node->GetNodeTitle(ENodeTitleType::FullTitle).ToString());
		NodeObj->SetNumberField(TEXT("x"), Node->NodePosX);
		NodeObj->SetNumberField(TEXT("y"), Node->NodePosY);
		if (!Node->NodeComment.IsEmpty())
			NodeObj->SetStringField(TEXT("comment"), Node->NodeComment);

		TArray<TSharedPtr<FJsonValue>> PinsArr;
		for (UEdGraphPin* Pin : Node->Pins)
		{
			if (!Pin || Pin->bHidden) continue;

			TSharedPtr<FJsonObject> PinObj = MakeShared<FJsonObject>();
			PinObj->SetStringField(TEXT("name"), Pin->PinName.ToString());
			PinObj->SetStringField(TEXT("direction"), Pin->Direction == EGPD_Input ? TEXT("input") : TEXT("output"));
			PinObj->SetStringField(TEXT("type"), Pin->PinType.PinCategory.ToString());

			UObject* SubCatObj = Pin->PinType.PinSubCategoryObject.Get();
			if (SubCatObj)
				PinObj->SetStringField(TEXT("sub_type"), SubCatObj->GetName());

			if (!Pin->DefaultValue.IsEmpty())
				PinObj->SetStringField(TEXT("default_value"), Pin->DefaultValue);

			TArray<TSharedPtr<FJsonValue>> ConnArr;
			for (UEdGraphPin* LinkedPin : Pin->LinkedTo)
			{
				if (!LinkedPin || !LinkedPin->GetOwningNode()) continue;
				TSharedPtr<FJsonObject> ConnObj = MakeShared<FJsonObject>();
				ConnObj->SetStringField(TEXT("node"), LinkedPin->GetOwningNode()->GetName());
				ConnObj->SetStringField(TEXT("pin"), LinkedPin->PinName.ToString());
				ConnArr.Add(MakeShared<FJsonValueObject>(ConnObj));
			}
			if (!ConnArr.IsEmpty())
				PinObj->SetArrayField(TEXT("connected_to"), ConnArr);

			PinsArr.Add(MakeShared<FJsonValueObject>(PinObj));
		}
		NodeObj->SetArrayField(TEXT("pins"), PinsArr);
		NodesArr.Add(MakeShared<FJsonValueObject>(NodeObj));
	}

	TSharedPtr<FJsonObject> Result = MakeShared<FJsonObject>();
	Result->SetStringField(TEXT("graph"), GraphName.ToString());
	Result->SetArrayField(TEXT("nodes"), NodesArr);

	FString Output;
	TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Output);
	FJsonSerializer::Serialize(Result.ToSharedRef(), Writer);
	return Output;
}

FString UNodeAuthoringLibrary::GetComponentTree(UBlueprint* Blueprint)
{
	TArray<TSharedPtr<FJsonValue>> ComponentsArr;
	if (!Blueprint || !Blueprint->SimpleConstructionScript)
	{
		FString Output;
		TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Output);
		FJsonSerializer::Serialize(ComponentsArr, Writer);
		return Output;
	}

	for (USCS_Node* SCSNode : Blueprint->SimpleConstructionScript->GetAllNodes())
	{
		if (!SCSNode) continue;

		TSharedPtr<FJsonObject> CompObj = MakeShared<FJsonObject>();
		CompObj->SetStringField(TEXT("name"), SCSNode->GetVariableName().ToString());
		CompObj->SetStringField(TEXT("class"), SCSNode->ComponentClass ? SCSNode->ComponentClass->GetName() : TEXT("Unknown"));

		FName ParentName = SCSNode->ParentComponentOrVariableName;
		CompObj->SetStringField(TEXT("parent"), ParentName.IsNone() ? TEXT("") : ParentName.ToString());

		TSharedPtr<FJsonObject> PropsObj = MakeShared<FJsonObject>();
		if (USceneComponent* SceneComp = Cast<USceneComponent>(SCSNode->ComponentTemplate))
		{
			FVector Loc = SceneComp->GetRelativeLocation();
			TSharedPtr<FJsonObject> LocObj = MakeShared<FJsonObject>();
			LocObj->SetNumberField(TEXT("x"), Loc.X);
			LocObj->SetNumberField(TEXT("y"), Loc.Y);
			LocObj->SetNumberField(TEXT("z"), Loc.Z);
			PropsObj->SetObjectField(TEXT("relative_location"), LocObj);

			FRotator Rot = SceneComp->GetRelativeRotation();
			TSharedPtr<FJsonObject> RotObj = MakeShared<FJsonObject>();
			RotObj->SetNumberField(TEXT("pitch"), Rot.Pitch);
			RotObj->SetNumberField(TEXT("yaw"), Rot.Yaw);
			RotObj->SetNumberField(TEXT("roll"), Rot.Roll);
			PropsObj->SetObjectField(TEXT("relative_rotation"), RotObj);

			FVector Scale = SceneComp->GetRelativeScale3D();
			TSharedPtr<FJsonObject> ScaleObj = MakeShared<FJsonObject>();
			ScaleObj->SetNumberField(TEXT("x"), Scale.X);
			ScaleObj->SetNumberField(TEXT("y"), Scale.Y);
			ScaleObj->SetNumberField(TEXT("z"), Scale.Z);
			PropsObj->SetObjectField(TEXT("relative_scale3d"), ScaleObj);

			PropsObj->SetBoolField(TEXT("visible"), SceneComp->IsVisible());
		}
		CompObj->SetObjectField(TEXT("properties"), PropsObj);
		ComponentsArr.Add(MakeShared<FJsonValueObject>(CompObj));
	}

	FString Output;
	TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Output);
	FJsonSerializer::Serialize(ComponentsArr, Writer);
	return Output;
}

// ── Component template authoring (added 2026-04-29) ──────────────────────────

static USCS_Node* FindSCSNodeByVar(USimpleConstructionScript* SCS, FName VarName)
{
	if (!SCS || VarName.IsNone()) return nullptr;
	for (USCS_Node* Node : SCS->GetAllNodes())
	{
		if (Node && Node->GetVariableName() == VarName)
		{
			return Node;
		}
	}
	return nullptr;
}

bool UNodeAuthoringLibrary::PromoteComponentToRoot(UBlueprint* Blueprint, FName VariableName)
{
	if (!Blueprint || !Blueprint->SimpleConstructionScript || VariableName.IsNone())
	{
		return false;
	}

	USimpleConstructionScript* SCS = Blueprint->SimpleConstructionScript;
	USCS_Node* Target = FindSCSNodeByVar(SCS, VariableName);
	if (!Target) return false;

	// Already root? No-op success.
	if (SCS->GetDefaultSceneRootNode() == Target)
	{
		// If GetRootNodes already contains Target as a top-level, we're fine.
		const TArray<USCS_Node*>& Roots = SCS->GetRootNodes();
		if (Roots.Contains(Target)) return true;
	}

	if (!Target->ComponentTemplate || !Target->ComponentTemplate->IsA(USceneComponent::StaticClass()))
	{
		// Only scene components can be roots.
		return false;
	}

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "PromoteRoot", "Promote Component To Root"));
	Blueprint->Modify();
	SCS->Modify();
	Target->Modify();

	// 1. Detach Target from any LOCAL parent in this SCS (sibling-of-root case).
	//    bRemoveFromAllNodes=false keeps the node alive in SCS->AllNodes.
	for (USCS_Node* Parent : SCS->GetAllNodes())
	{
		if (Parent && Parent != Target && Parent->GetChildNodes().Contains(Target))
		{
			Parent->RemoveChildNode(Target, /*bRemoveFromAllNodes=*/false);
			break;
		}
	}

	// 2. Clear inherited-parent linkage. ParentComponentOrVariableName is the
	//    field that says "I'm parented to an inherited component on a parent BP
	//    class" (e.g. inherited DefaultSceneRoot from BP_InteractableBase).
	//    Clearing it makes Target a true local scene root that overrides the
	//    inherited chain at instantiation. This is the editor's drag-to-top
	//    behavior when the existing root is inherited.
	Target->ParentComponentOrVariableName = NAME_None;
	Target->bIsParentComponentNative = false;
	Target->ParentComponentOwnerClassName = NAME_None;

	// 3. Move children off any LOCAL DefaultSceneRoot to Target (only relevant
	//    when DefaultRoot is in THIS SCS, not inherited).
	USCS_Node* DefaultRoot = SCS->GetDefaultSceneRootNode();
	const bool bDefaultRootIsLocal = DefaultRoot && SCS->GetAllNodes().Contains(DefaultRoot);
	if (bDefaultRootIsLocal && DefaultRoot != Target)
	{
		TArray<USCS_Node*> Children = DefaultRoot->GetChildNodes();
		for (USCS_Node* Child : Children)
		{
			if (Child && Child != Target)
			{
				DefaultRoot->RemoveChildNode(Child, /*bRemoveFromAllNodes=*/false);
				Target->AddChildNode(Child, /*bAddToAllNodes=*/true);
			}
		}
	}

	// 4. Make sure Target is in SCS->RootNodes.
	{
		const TArray<USCS_Node*>& Roots = SCS->GetRootNodes();
		if (!Roots.Contains(Target))
		{
			SCS->AddNode(Target);
		}
	}

	// 5. Only remove DefaultRoot if it's local to this SCS. Inherited roots
	//    can't be removed (they live in a parent class's SCS).
	if (bDefaultRootIsLocal && DefaultRoot != Target)
	{
		SCS->RemoveNode(DefaultRoot, /*bValidateSceneRootNodes=*/false);
	}

	FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(Blueprint);
	return true;
}

bool UNodeAuthoringLibrary::SetStaticMeshComponentDefaults(
	UBlueprint* Blueprint,
	FName VariableName,
	UStaticMesh* Mesh,
	bool bSimulatePhysics,
	bool bNotifyRigidBodyCollision,
	float MassKg,
	FName CollisionProfile,
	bool bGenerateOverlapEvents)
{
	if (!Blueprint || !Blueprint->SimpleConstructionScript || VariableName.IsNone())
	{
		return false;
	}

	USimpleConstructionScript* SCS = Blueprint->SimpleConstructionScript;
	USCS_Node* Target = FindSCSNodeByVar(SCS, VariableName);
	if (!Target) return false;

	UStaticMeshComponent* SMC = Cast<UStaticMeshComponent>(Target->ComponentTemplate);
	if (!SMC) return false;

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "SetSMCDefaults", "Set Static Mesh Component Defaults"));
	SMC->Modify();

	if (Mesh)
	{
		SMC->SetStaticMesh(Mesh);
	}

	// BodyInstance handles physics flags and mass overrides
	FBodyInstance& Body = SMC->BodyInstance;
	Body.bSimulatePhysics = bSimulatePhysics;
	Body.bNotifyRigidBodyCollision = bNotifyRigidBodyCollision;
	if (MassKg > 0.0f)
	{
		Body.SetMassOverride(MassKg, /*bNewOverrideMass=*/true);
	}
	if (!CollisionProfile.IsNone())
	{
		Body.SetCollisionProfileName(CollisionProfile);
	}

	SMC->SetGenerateOverlapEvents(bGenerateOverlapEvents);

	FBlueprintEditorUtils::MarkBlueprintAsModified(Blueprint);
	return true;
}

FString UNodeAuthoringLibrary::BindComponentEvent(
	UEdGraph* Graph,
	FName ComponentVarName,
	FName DelegateName,
	int32 X,
	int32 Y)
{
	if (!Graph || ComponentVarName.IsNone() || DelegateName.IsNone()) return FString();

	UBlueprint* BP = FBlueprintEditorUtils::FindBlueprintForGraph(Graph);
	if (!BP || !BP->GeneratedClass) return FString();

	// Find the component property on the BP's generated class hierarchy
	FObjectProperty* CompProp = nullptr;
	for (UClass* Cls = BP->GeneratedClass; Cls; Cls = Cls->GetSuperClass())
	{
		FObjectProperty* P = FindFProperty<FObjectProperty>(Cls, ComponentVarName);
		if (P && P->PropertyClass && P->PropertyClass->IsChildOf(UActorComponent::StaticClass()))
		{
			CompProp = P;
			break;
		}
	}
	if (!CompProp) return FString();

	UClass* ComponentClass = CompProp->PropertyClass;

	// Find the multicast delegate property on the component class
	FMulticastDelegateProperty* DelegateProp =
		FindFProperty<FMulticastDelegateProperty>(ComponentClass, DelegateName);
	if (!DelegateProp) return FString();

	const FScopedTransaction Tx(NSLOCTEXT("NodeAuthoring", "BindCompEvent", "Bind Component Event"));
	Graph->Modify();

	UK2Node_ComponentBoundEvent* NewNode = NewObject<UK2Node_ComponentBoundEvent>(
		Graph, UK2Node_ComponentBoundEvent::StaticClass(), NAME_None, RF_Transactional);
	if (!NewNode) return FString();

	NewNode->NodePosX = X;
	NewNode->NodePosY = Y;
	NewNode->InitializeComponentBoundEventParams(CompProp, DelegateProp);

	Graph->AddNode(NewNode, /*bFromUI=*/false, /*bSelectNewNode=*/false);
	NewNode->CreateNewGuid();
	NewNode->PostPlacedNewNode();
	NewNode->AllocateDefaultPins();
	NewNode->NodeConnectionListChanged();

	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);

	return NewNode->GetName();
}
