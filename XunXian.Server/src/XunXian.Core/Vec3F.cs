namespace XunXian.Core;

public readonly record struct Vec3F(float X, float Y, float Z)
{
    public static float Distance3D(Vec3F a, Vec3F b)
    {
        float dx = a.X - b.X;
        float dy = a.Y - b.Y;
        float dz = a.Z - b.Z;
        return MathF.Sqrt(dx * dx + dy * dy + dz * dz);
    }

    public static float DistanceXZ(Vec3F a, Vec3F b)
    {
        float dx = a.X - b.X;
        float dz = a.Z - b.Z;
        return MathF.Sqrt(dx * dx + dz * dz);
    }
}
