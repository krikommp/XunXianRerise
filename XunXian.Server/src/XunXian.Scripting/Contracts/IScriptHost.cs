namespace XunXian.Scripting;

public readonly record struct ScriptCallResult(bool Handled, long ReturnValue);

public interface IScriptHost
{
    ScriptCallResult Invoke(string functionName, ReadOnlySpan<long> arguments);
}

public interface IScriptEngine
{
    long ExecuteEntry(int scriptId, string entryFunction, IScriptHost host);
}
