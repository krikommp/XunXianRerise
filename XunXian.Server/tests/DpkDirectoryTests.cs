namespace Server;

static class DpkDirectoryTests
{
    [Test] static void nested_directory_preserves_names_and_sibling_order()
    {
        byte[] names=[0xd6,0xd0,0,97,0];
        byte[] index=[2,0,0,0,0, 1,3,0,0,0,4,0,0,0, 3, 1,3,0,0,0,3,0,0,0, 3];
        var entries=DpkDirectory.Parse(index,names,5);
        Check.Equal(4,entries["中/a"]);
        Check.Equal(3,entries["a"]);
    }

    [Test] static void invalid_directory_is_rejected()
    {
        byte[] item=[1,0,0,0,0,3,0,0,0];
        void Reject(byte[] index,string name="ab\0")
        {
            try { DpkDirectory.Parse(index,System.Text.Encoding.ASCII.GetBytes(name),4); }
            catch(InvalidDataException) { return; }
            throw new Exception("invalid directory accepted");
        }
        Reject([..item,..item]);
        Reject([2,0,0,0,0]);
        Reject([3,..item]);
        Reject([1,1,0,0,0,3,0,0,0]);
        Reject([1,0,0,0,0,4,0,0,0]);
        Reject(item,"..\0");
        Reject(item,"a/b\0");
        Reject(item,"ab");
    }
}
