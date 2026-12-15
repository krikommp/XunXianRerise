using XunXian.Resources.Tables;
using XunXian.Scripting.Compiler;
using XunXian.Scripting.Vm;

namespace XunXian.Gateway.Session;

public sealed class GatewaySceneScript
{
    private readonly TableManager manager;

    public GatewaySceneScript(TableManager manager) => this.manager = manager;

    public object? ExecuteEntry(PixelProgram program, string functionName, int sceneId, int playerId)
    {
        var host = new WorldScriptHost(tables: manager, currentScriptKey: functionName);
        host.EnsureScene(sceneId);
        host.EnsurePlayer(playerId);
        return PixelScriptVm.Execute(program, functionName, [sceneId, playerId], host);
    }
}
