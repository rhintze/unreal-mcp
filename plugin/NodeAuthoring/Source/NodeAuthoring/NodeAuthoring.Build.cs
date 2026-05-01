using UnrealBuildTool;

public class NodeAuthoring : ModuleRules
{
	public NodeAuthoring(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = ModuleRules.PCHUsageMode.UseExplicitOrSharedPCHs;
		PublicDependencyModuleNames.AddRange(new string[] {
			"Core", "CoreUObject", "Engine", "Json",
		});
		PrivateDependencyModuleNames.AddRange(new string[] {
			"UnrealEd", "BlueprintGraph", "GraphEditor",
			"KismetCompiler", "Kismet", "InputBlueprintNodes", "EnhancedInput",
		});
	}
}
