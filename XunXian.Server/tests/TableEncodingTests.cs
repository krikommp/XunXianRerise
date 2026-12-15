namespace Server;

static class TableEncodingTests
{
    [Test] static void legacy_member_uses_one_encoding_and_preserves_raw_fields()
    {
        // C2 A1 is valid UTF-8 too. D6 D0 establishes the encoding of the entire member.
        byte[] data=[49,9,0xc2,0xa1,9,0xd6,0xd0,10];
        string[]? fields=null;
        byte[]? raw=null;
        KeyIndex.Scan(data,0,0,1,(_,value)=>raw=value,readRow:(_,_,cells)=>fields=cells);
        Check.Equal("隆",fields![1]);
        Check.Equal("中",fields[2]);
        Check.Equal("C2A1",Convert.ToHexString(raw!));
    }
}
