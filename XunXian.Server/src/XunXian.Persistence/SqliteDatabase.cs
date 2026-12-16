using System.Reflection;
using System.Runtime.InteropServices;

namespace XunXian.Persistence;

internal sealed class SqliteDatabase : IDisposable
{
    private const string Library = "xunxian-sqlite";
    private const CallingConvention C = CallingConvention.Cdecl;
    private IntPtr handle;

    static SqliteDatabase() => NativeLibrary.SetDllImportResolver(typeof(SqliteDatabase).Assembly, Resolve);

    private static IntPtr Resolve(string name, Assembly assembly, DllImportSearchPath? path)
    {
        if (name != Library) return IntPtr.Zero;
        return NativeLibrary.Load(OperatingSystem.IsWindows() ? "winsqlite3.dll" :
            OperatingSystem.IsMacOS() ? "libsqlite3.dylib" : "libsqlite3.so.0", assembly, path);
    }

    public SqliteDatabase(string path)
    {
        const int readWrite = 2, create = 4;
        try
        {
            Check(sqlite3_open_v2(path, out handle, readWrite | create, IntPtr.Zero));
            Check(sqlite3_busy_timeout(handle, 5000));
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    public void Execute(string sql)
    {
        Check(sqlite3_exec(handle, sql, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero));
    }

    public Statement Prepare(string sql)
    {
        Check(sqlite3_prepare_v2(handle, sql, -1, out IntPtr statement, IntPtr.Zero));
        return new Statement(this, statement);
    }

    public int Changes => sqlite3_changes(handle);

    public void BackupTo(SqliteDatabase target)
    {
        IntPtr backup = sqlite3_backup_init(target.handle, "main", handle, "main");
        if (backup == IntPtr.Zero) throw target.Failure("initialize backup");
        int result = sqlite3_backup_step(backup, -1);
        int finished = sqlite3_backup_finish(backup);
        if (result != 101) throw target.Failure($"backup step {result}");
        target.Check(finished);
    }

    internal void Check(int result)
    {
        if (result != 0) throw Failure($"SQLite result {result}");
    }

    private IOException Failure(string action) =>
        new($"{action}: {(handle == IntPtr.Zero ? "no database handle" : Marshal.PtrToStringUTF8(sqlite3_errmsg(handle)))}");

    public void Dispose()
    {
        if (handle == IntPtr.Zero) return;
        Check(sqlite3_close_v2(handle));
        handle = IntPtr.Zero;
    }

    public sealed class Statement(SqliteDatabase database, IntPtr handle) : IDisposable
    {
        private static readonly IntPtr Transient = new(-1);
        public void Bind(int index, long value) => database.Check(sqlite3_bind_int64(handle, index, value));
        public void Bind(int index, string value) => database.Check(sqlite3_bind_text(handle, index, value, -1, Transient));
        public void Bind(int index, byte[] value) => database.Check(sqlite3_bind_blob(handle, index, value, value.Length, Transient));
        public void Null(int index) => database.Check(sqlite3_bind_null(handle, index));
        public long Integer(int column) => sqlite3_column_int64(handle, column);
        public bool IsNull(int column) => sqlite3_column_type(handle, column) == 5;
        public string Text(int column) => Marshal.PtrToStringUTF8(sqlite3_column_text(handle, column)) ?? "";
        public byte[] Blob(int column)
        {
            var bytes = new byte[sqlite3_column_bytes(handle, column)];
            if (bytes.Length != 0) Marshal.Copy(sqlite3_column_blob(handle, column), bytes, 0, bytes.Length);
            return bytes;
        }
        public bool Step() => sqlite3_step(handle) switch
        {
            100 => true,
            101 => false,
            int result => throw database.Failure($"SQLite step result {result}")
        };
        public void Dispose()
        {
            if (handle == IntPtr.Zero) return;
            sqlite3_finalize(handle);
            handle = IntPtr.Zero;
        }
    }

    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_open_v2([MarshalAs(UnmanagedType.LPUTF8Str)] string file, out IntPtr db, int flags, IntPtr vfs);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_busy_timeout(IntPtr db, int milliseconds);
    [DllImport(Library, CallingConvention = C)]
    private static extern IntPtr sqlite3_errmsg(IntPtr db);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_close_v2(IntPtr db);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_exec(IntPtr db, [MarshalAs(UnmanagedType.LPUTF8Str)] string sql, IntPtr callback, IntPtr context, IntPtr error);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_prepare_v2(IntPtr db, [MarshalAs(UnmanagedType.LPUTF8Str)] string sql, int n, out IntPtr stmt, IntPtr tail);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_bind_int64(IntPtr stmt, int index, long value);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_bind_text(IntPtr stmt, int index, [MarshalAs(UnmanagedType.LPUTF8Str)] string value, int bytes, IntPtr destructor);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_bind_blob(IntPtr stmt, int index, byte[] value, int bytes, IntPtr destructor);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_bind_null(IntPtr stmt, int index);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_step(IntPtr stmt);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_finalize(IntPtr stmt);
    [DllImport(Library, CallingConvention = C)]
    private static extern long sqlite3_column_int64(IntPtr stmt, int column);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_column_type(IntPtr stmt, int column);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_column_bytes(IntPtr stmt, int column);
    [DllImport(Library, CallingConvention = C)]
    private static extern IntPtr sqlite3_column_text(IntPtr stmt, int column);
    [DllImport(Library, CallingConvention = C)]
    private static extern IntPtr sqlite3_column_blob(IntPtr stmt, int column);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_changes(IntPtr db);
    [DllImport(Library, CallingConvention = C)]
    private static extern IntPtr sqlite3_backup_init(IntPtr target, [MarshalAs(UnmanagedType.LPUTF8Str)] string targetName,
        IntPtr source, [MarshalAs(UnmanagedType.LPUTF8Str)] string sourceName);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_backup_step(IntPtr backup, int pages);
    [DllImport(Library, CallingConvention = C)]
    private static extern int sqlite3_backup_finish(IntPtr backup);
}
