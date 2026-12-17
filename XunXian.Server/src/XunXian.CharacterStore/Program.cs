using System.Globalization;

namespace XunXian.CharacterStore;

static class Program
{
    static int Main(string[] args)
    {
        CultureInfo.DefaultThreadCurrentCulture = CultureInfo.InvariantCulture;
        try { return CharacterStoreCommands.Run(args); }
        catch (Exception ex) { Console.Error.WriteLine(ex.Message); return 1; }
    }
}
