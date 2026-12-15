namespace XunXian.Scripting.Startup;

public interface IStartupScriptContext
{
    int Prepare(int functionId);
    int SetDword(int index, int value);
    int Execute(int mode);
}

public static class StartupScriptDispatcher
{
    public static bool DispatchCallback(int? functionId, IStartupScriptContext? context, ReadOnlySpan<int> arguments)
    {
        if (!functionId.HasValue || functionId.Value < 0 || context == null)
        {
            return false;
        }
        if (context.Prepare(functionId.Value) != 0)
        {
            return true;
        }
        for (int index = 0; index < arguments.Length; index++)
        {
            if (context.SetDword(index, arguments[index]) != 0)
            {
                return false;
            }
        }
        return context.Execute(4) == 0;
    }
}
