using System.Text;

namespace Server;

internal sealed class DpkDirectory
{
    private readonly string file;
    private readonly Dictionary<string,int> entries;
    private static readonly Encoding Names = CodePagesEncodingProvider.Instance.GetEncoding(54936,
        EncoderFallback.ExceptionFallback,DecoderFallback.ExceptionFallback)!;

    internal DpkDirectory(string file)
    {
        this.file=file;
        using var reader=new BinaryReader(File.OpenRead(file));
        reader.BaseStream.Position=28;
        int count=reader.ReadInt32();
        if (count<=2 || reader.BaseStream.Length!=1024L*count) throw new InvalidDataException("invalid DPK block count");
        entries=Parse(DpkPackage.Read(file,1),DpkPackage.Read(file,2),count);
    }

    internal static Dictionary<string,int> Parse(byte[] index,byte[] names,int count)
    {
        using var reader=new BinaryReader(new MemoryStream(index,false));
        var result=new Dictionary<string,int>(StringComparer.Ordinal);
        var parents=new List<string>();
        while (reader.BaseStream.Position<index.Length)
        {
            int tag=reader.ReadByte();
            if (tag==3)
            {
                if (parents.Count>0) parents.RemoveAt(parents.Count-1);
                else if (reader.BaseStream.Position!=index.Length) throw new InvalidDataException("unexpected root end");
                continue;
            }
            if (tag is not (1 or 2)) throw new InvalidDataException("invalid DPK directory tag");
            int offset=reader.ReadInt32();
            if (offset<0 || offset>=names.Length || (offset>0 && names[offset-1]!=0)) throw new InvalidDataException("invalid DPK name offset");
            int end=Array.IndexOf(names,(byte)0,offset);
            if (end<=offset) throw new InvalidDataException("invalid DPK name length");
            string name=Names.GetString(names,offset,end-offset);
            if (name is "." or ".." || name.IndexOfAny(['/', '\\', ':'])>=0) throw new InvalidDataException("invalid DPK component");
            if (tag==2) { parents.Add(name); continue; }
            int block=reader.ReadInt32();
            string path=parents.Count==0 ? name : string.Join('/',parents)+"/"+name;
            if (block<=2 || block>=count || !result.TryAdd(path,block)) throw new InvalidDataException($"invalid or duplicate DPK entry {path}");
        }
        if (parents.Count!=0) throw new InvalidDataException("unclosed DPK directory");
        return result;
    }

    internal IReadOnlyDictionary<string, int> Entries => entries;
    internal bool Contains(string member) => entries.ContainsKey(member.Replace('\\','/'));
    internal byte[] ReadBlock(int block) => DpkPackage.Read(file, block);
    internal byte[] Read(string member) => entries.TryGetValue(member.Replace('\\','/'),out int block)
        ? DpkPackage.Read(file,block) : throw new FileNotFoundException("missing DPK entry",member);
}
