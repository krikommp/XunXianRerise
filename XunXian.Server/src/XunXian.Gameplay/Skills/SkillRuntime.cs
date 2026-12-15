namespace XunXian.Gameplay.Skills;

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

public sealed record FlightSpec(
    float Speed,
    int? Interval,
    int Lifetime,
    bool RedirectOnArrival,
    bool Grounded = false,
    int SavedRefresh = 0,
    bool Routed = false,
    bool EndOnTarget = false)
{
    public void Validate()
    {
        if (EndOnTarget && Interval.HasValue)
            throw new ArgumentException("contact termination requires a fixed flight");
        if (Routed && (Grounded || Interval.HasValue || SavedRefresh != 0))
            throw new ArgumentException("a fixed route cannot refresh or use ground projection");
        if (SavedRefresh != 0 && (SavedRefresh < 0 || Grounded || Interval.HasValue))
            throw new ArgumentException("a saved-point refresh needs a fixed straight flight");
        if (Grounded && Interval.HasValue)
            throw new ArgumentException("ground ray cannot refresh its endpoint");
        if (!Interval.HasValue && (Lifetime <= 0 || RedirectOnArrival))
            throw new ArgumentException("fixed flight must have a lifetime and a fixed endpoint");
        if (!float.IsFinite(Speed) || Speed <= 0 || Lifetime == 0 || (Interval.HasValue && Interval.Value <= 0))
            throw new ArgumentException("invalid flight speed, interval or lifetime");
    }

    public SkillFlight Start(Vec3F origin, Vec3F target, double epoch, int frame)
    {
        Validate();
        var flight = new SkillFlight(this, origin, epoch, frame);
        flight.Aim(target);
        return flight;
    }
}

public sealed class SkillFlight
{
    public const int LogicStepMs = 40;

    public FlightSpec Spec { get; }
    public Vec3F Position { get; private set; }
    public double Epoch { get; }
    public int Frame { get; }
    public int Age { get; private set; }
    public Vec3F Destination { get; private set; }
    public Vec3F Velocity { get; private set; }
    public bool Pending { get; private set; }

    public double Due => Epoch + (Frame + Age + 1) * (LogicStepMs / 1000.0);

    public SkillFlight(FlightSpec spec, Vec3F position, double epoch, int frame)
    {
        Spec = spec;
        Position = position;
        Epoch = epoch;
        Frame = frame;
    }

    public float Steps() => Vec3F.Distance3D(Position, Destination) / Spec.Speed;

    public void Aim(Vec3F target)
    {
        Destination = target;
        float steps = Steps();
        if (steps < 2f)
        {
            Pending = true;
        }
        else
        {
            Velocity = new Vec3F(
                (Destination.X - Position.X) / steps,
                (Destination.Y - Position.Y) / steps,
                (Destination.Z - Position.Z) / steps);
        }
    }

    public bool Advance(Vec3F target)
    {
        Age++;
        int refresh = Spec.Interval ?? Spec.SavedRefresh;
        if (refresh > 0 && Age % refresh == 0 && (!Pending || Spec.RedirectOnArrival))
        {
            Aim(Spec.SavedRefresh != 0 ? Destination : target);
        }
        if (Age == Spec.Lifetime)
        {
            return true;
        }
        if (Pending)
        {
            Position = Destination;
            return true;
        }
        Position = new Vec3F(Position.X + Velocity.X, Position.Y + Velocity.Y, Position.Z + Velocity.Z);
        Pending = Steps() < 2f;
        return false;
    }
}

public sealed record PursuitSpec(float Speed, int Interval, bool EndOnArrival = false)
{
    public void Validate()
    {
        if (!float.IsFinite(Speed) || Speed <= 0 || Interval <= 0)
            throw new ArgumentException("invalid pursuit speed or interval");
    }
}

public sealed class SkillPursuit
{
    public const int LogicStepMs = 40;

    public PursuitSpec Spec { get; }
    public Vec3F Position { get; private set; }
    public double Epoch { get; }
    public int Frame { get; }
    public int Age { get; private set; }
    public int Refresh { get; private set; }
    public Vec3F? Destination { get; private set; }
    public bool Arrived { get; private set; }

    public SkillPursuit(PursuitSpec spec, Vec3F position, double epoch, int frame)
    {
        spec.Validate();
        Spec = spec;
        Position = position;
        Epoch = epoch;
        Frame = frame;
    }

    public double Due
    {
        get
        {
            int age = Refresh;
            if (Spec.EndOnArrival && Destination.HasValue)
            {
                float remaining = Vec3F.DistanceXZ(Position, Destination.Value);
                age = Math.Min(age, Age + Math.Max(1, (int)Math.Ceiling(remaining / Spec.Speed)));
            }
            return Epoch + (Frame + age) * (LogicStepMs / 1000.0);
        }
    }

    public Vec3F Advance(double at, Func<Vec3F, Vec3F?> route)
    {
        int age = (int)Math.Round((at - Epoch) / (LogicStepMs / 1000.0)) - Frame;
        if (age < Age || age > Refresh)
        {
            throw new InvalidOperationException("pursuit skipped a route update");
        }
        if (Destination.HasValue && age > Age)
        {
            float length = Vec3F.DistanceXZ(Position, Destination.Value);
            float distance = Spec.Speed * (age - Age);
            if (distance >= length || (Spec.EndOnArrival && length / Spec.Speed <= age - Age))
            {
                Position = Destination.Value;
                Arrived = Spec.EndOnArrival;
            }
            else
            {
                float ratio = distance / length;
                Position = new Vec3F(
                    Position.X + (Destination.Value.X - Position.X) * ratio,
                    Position.Y + (Destination.Value.Y - Position.Y) * ratio,
                    Position.Z + (Destination.Value.Z - Position.Z) * ratio);
            }
        }
        Age = age;
        if (age == Refresh && !Arrived)
        {
            var dest = route(Position);
            if (dest.HasValue) Destination = dest.Value;
            Refresh += Spec.Interval;
        }
        return Position;
    }
}

public static class SkillMotionMath
{
    public const int LogicStepMs = 40;

    public static float MethodJumpDistance(Vec3F origin, Vec3F target, float sourceSize, float targetSize)
    {
        float dx = origin.X - target.X;
        float dz = origin.Z - target.Z;
        float centre = MathF.Sqrt(dx * dx + dz * dz);
        float sizes = sourceSize + targetSize;
        return MathF.Max(0f, centre - sizes);
    }

    public static double TravelDelay(float distance, float travelPerStep) =>
        Math.Max(1, (int)(distance / travelPerStep)) * (LogicStepMs / 1000.0);
}
