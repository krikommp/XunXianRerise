using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;

namespace Server;

public sealed record SiteList(SiteList.Site[] Sites, int? Trailer,
    Dictionary<string, List<string>> DoorPrefixes, string[] LinesRaw)
{
    public sealed record Site(string Id, string? Name = null, int[]? Xz = null);

    public static SiteList Decode(byte[] data)
    {
        if (!Ascii.IsValid(data)) throw new InvalidDataException("non-ASCII sitelist");
        var lines = Regex.Split(Encoding.ASCII.GetString(data), @"\r\n|[\r\n\v\f\x1c-\x1e]");
        if (lines[^1].Length == 0) lines = lines[..^1];

        var sites = new List<Site>();
        var prefixes = new Dictionary<string, List<string>>();
        int? trailer = null;
        foreach (string line in lines)
        {
            if (trailer.HasValue) throw new InvalidDataException("unexpected site record after trailer");
            int space = line.IndexOf(' ');
            if (space < 0 || space == line.Length - 1) throw new InvalidDataException("invalid site record");
            string id = line[..space], value = line[(space + 1)..];
            if (id == "-1")
            {
                if (!value.All(char.IsAsciiDigit) || !int.TryParse(value, NumberStyles.None, CultureInfo.InvariantCulture, out int number))
                    throw new InvalidDataException("invalid site trailer");
                trailer = number;
                continue;
            }
            if (id.Length == 0 || !id.All(char.IsAsciiHexDigit)) throw new InvalidDataException("invalid site identifier");

            var words = value.Split(new[] { ' ', '\t', '\x1f' }, 2, StringSplitOptions.RemoveEmptyEntries);
            if (words.Length > 0)
            {
                if (!prefixes.TryGetValue(id, out var list)) prefixes[id] = list = [];
                list.Add(words[0]);
            }
            if (!value.StartsWith("pos[", StringComparison.Ordinal))
            {
                sites.Add(new(id, value));
                continue;
            }
            var match = Regex.Match(value, @"\Apos\[(-?\d+),(-?\d+)\]\z");
            if (!match.Success || !int.TryParse(match.Groups[1].Value, CultureInfo.InvariantCulture, out int x) ||
                !int.TryParse(match.Groups[2].Value, CultureInfo.InvariantCulture, out int z))
                throw new InvalidDataException("invalid site position");
            sites.Add(new(id, Xz: [x, z]));
        }
        if (trailer is null) throw new InvalidDataException("missing sitelist trailer");
        return new(sites.ToArray(), trailer, prefixes, lines);
    }
}
