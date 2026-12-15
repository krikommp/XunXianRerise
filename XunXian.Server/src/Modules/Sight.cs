namespace Server;

public static class Sight
{
    private static int Stride(int count) => (int)((count + 7L) / 8);

    public static bool TryVisibility(ReadOnlySpan<(double X, double Z)> eyes,
        ReadOnlySpan<(double X, double Z)> targets, double radius, Span<byte> rows)
    {
        if (!double.IsFinite(radius) || radius <= 0 || rows.Length != (long)eyes.Length * Stride(targets.Length))
            return false;
        Visibility(eyes, targets, radius, rows);
        return true;
    }

    // Each eye starts on a byte boundary. Target zero occupies the low bit.
    public static void Visibility(ReadOnlySpan<(double X, double Z)> eyes,
        ReadOnlySpan<(double X, double Z)> targets, double radius, Span<byte> rows)
    {
        int stride = Stride(targets.Length);
        if (rows.Length != (long)eyes.Length * stride)
            throw new ArgumentException("Incorrect visibility buffer length", nameof(rows));
        double limit = radius * radius;
        rows.Clear();
        for (int i = 0; i < eyes.Length; i++)
        {
            var (x, z) = eyes[i];
            for (int j = 0; j < targets.Length; j++)
            {
                double dx = targets[j].X - x, dz = targets[j].Z - z;
                if (dx * dx + dz * dz <= limit)
                    rows[i * stride + j / 8] |= (byte)(1 << (j % 8));
            }
        }
    }
}
