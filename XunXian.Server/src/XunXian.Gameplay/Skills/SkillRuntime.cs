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

    public static int MethodRandom(int seed)
    {
        int state = seed ^ 123459876;
        int value = 16807 * (state % 127773) - 2836 * (state / 127773);
        if (value < 0) value += 2147483647;
        return value ^ 123459876;
    }

    public static int[] TriggerFrames(int phase, int step, int lifetime)
    {
        if (phase == 0 && step >= 0 && step <= lifetime) return [step];
        if (phase == 1 && step > 0 && lifetime >= 0)
        {
            var list = new List<int>();
            for (int f = 0; f <= lifetime; f += step) list.Add(f);
            return list.ToArray();
        }
        throw new ArgumentException($"invalid frame trigger: {phase}, {step}, {lifetime}");
    }

    public static int WorldHeading(Vec3F origin, Vec3F destination) =>
        (270 + (int)(Math.Atan2(origin.Z - destination.Z, destination.X - origin.X) * (180.0 / Math.PI))) % 360;

    public static bool InArc(Vec3F origin, Vec3F destination, int yaw, int halfAngle)
    {
        if (halfAngle >= 180) return true;
        int heading = WorldHeading(origin, destination);
        int diff = ((heading - yaw + 180) % 360 + 360) % 360 - 180;
        return Math.Abs(diff) <= halfAngle;
    }

    public static bool InScope3D(
        Vec3F origin,
        Vec3F destination,
        double yawDeg,
        double pitchDeg,
        float radius,
        int halfAngle,
        float halfHeight,
        float casterSize = 0f,
        float targetSize = 0f,
        float innerRadius = 0f,
        Vec3F? segmentEnd = null,
        bool centresCoincide = false)
    {
        if (innerRadius == 0f && centresCoincide) return true;
        float dx = destination.X - origin.X;
        float dy = destination.Y - origin.Y;
        float dz = destination.Z - origin.Z;
        float cx = dx, cy = dy, cz = dz;
        if (segmentEnd.HasValue)
        {
            float ax = segmentEnd.Value.X - origin.X;
            float ay = segmentEnd.Value.Y - origin.Y;
            float az = segmentEnd.Value.Z - origin.Z;
            double sq = ax * ax + ay * ay + az * az;
            if (sq > 0)
            {
                double t = Math.Clamp((dx * ax + dy * ay + dz * az) / sq, 0.0, 1.0);
                cx = (float)(dx - t * ax);
                cy = (float)(dy - t * ay);
                cz = (float)(dz - t * az);
            }
        }
        float clearance = MathF.Sqrt(cx * cx + cy * cy + cz * cz) - casterSize - targetSize;
        if (clearance > radius || (innerRadius > 0f && clearance < innerRadius)) return false;

        double p = pitchDeg * (Math.PI / 180.0);
        double y = yawDeg * (Math.PI / 180.0);
        double cp = Math.Cos(p), sp = Math.Sin(p), cyaw = Math.Cos(y), syaw = Math.Sin(y);
        float localY = (float)(cp * dy + sp * dz);
        if (Math.Abs(localY) > halfHeight) return false;
        double levelZ = cp * dz - sp * dy;
        float localX = (float)(cyaw * dx - syaw * levelZ);
        float localZ = (float)(syaw * dx + cyaw * levelZ);
        double length = double.Hypot(localX, localZ);
        double cosine = length > 0 ? -localZ / length : 0.0;
        float angle = (float)(Math.Acos(Math.Clamp(cosine, -1.0, 1.0)) * (180.0 / Math.PI));
        return (int)angle <= halfAngle;
    }

    public static int[] SelectComboSlots(int kind, IReadOnlyList<int> weights, Func<int, int> draw)
    {
        int Roll()
        {
            int value = draw(100);
            if (value is < 0 or >= 100) throw new ArgumentException("invalid combo roll");
            return value;
        }

        if (kind == 1)
        {
            int val = Roll();
            int total = 0;
            for (int i = 0; i < weights.Count; i++)
            {
                total += weights[i];
                if (total >= val) return [i];
            }
            return [];
        }
        if (kind is 2 or 4)
        {
            var result = new List<int>();
            for (int i = 0; i < weights.Count; i++)
            {
                int val = Roll();
                if (kind == 4 && weights[i] < 0)
                {
                    if (val >= -weights[i]) break;
                    result.Add(i);
                }
                else if (val < weights[i])
                {
                    result.Add(i);
                }
            }
            return result.ToArray();
        }
        throw new ArgumentException($"unknown combo selector {kind}");
    }
}

public class GroundMotion
{
    public const int LogicStepMs = 40;
    public Vec3F Origin { get; }
    public Vec3F Destination { get; }
    public float Speed { get; }
    public long LastUpdate { get; protected set; }
    public float Travelled { get; protected set; }
    public bool SkillMovement { get; }

    public GroundMotion(Vec3F origin, Vec3F destination, float speed, long lastUpdate, bool skillMovement = false)
    {
        Origin = origin;
        Destination = destination;
        Speed = speed;
        LastUpdate = lastUpdate;
        SkillMovement = skillMovement;
    }

    public static long UpdateCount(double now, int actor)
    {
        long tick = (long)Math.Round(now * 1_000_000_000.0) / (LogicStepMs * 1_000_000L);
        return (tick + actor) / 5;
    }

    public virtual Vec3F? Advance(double now, int actor)
    {
        long due = UpdateCount(now, actor);
        if (due <= LastUpdate) return null;
        Travelled += (due - LastUpdate) * Speed * 5f;
        LastUpdate = due;
        return PointAt(Travelled);
    }

    public Vec3F Predict(double now, int actor)
    {
        long steps = Math.Max(0, UpdateCount(now, actor) - LastUpdate);
        return PointAt(Travelled + steps * Speed * 5f);
    }

    private Vec3F PointAt(float travelled)
    {
        double length = double.Hypot(Destination.X - Origin.X, Destination.Z - Origin.Z);
        if (travelled >= length || length == 0) return Destination;
        float r = (float)(travelled / length);
        return new Vec3F(
            Origin.X + (Destination.X - Origin.X) * r,
            Origin.Y + (Destination.Y - Origin.Y) * r,
            Origin.Z + (Destination.Z - Origin.Z) * r);
    }
}

public sealed class NpcGroundMotion : GroundMotion
{
    public int Mode { get; }

    public NpcGroundMotion(Vec3F origin, Vec3F destination, float speed, long lastUpdate, bool skillMovement = false, int mode = 1)
        : base(origin, destination, speed, lastUpdate, skillMovement) => Mode = mode;

    public static NpcGroundMotion Start(Vec3F origin, Vec3F destination, float speed, double now, int actor, bool skillMovement = false, int mode = 1) =>
        new(origin, destination, speed, UpdateCount(now, -actor), skillMovement, mode);
}

public sealed record TargetShift(string Mode, int Yards = 0, int? DownFrames = null)
{
    public Vec3F Endpoint(Vec3F source, Vec3F target, int yaw, float metresPerYard)
    {
        if (Mode == "source") return source;
        float dx = target.X - source.X;
        float dz = target.Z - source.Z;
        float distance = Yards * metresPerYard;
        if (Mode == "area")
        {
            float gap = MathF.Sqrt(dx * dx + dz * dz);
            if (gap <= distance || gap == 0f) return target;
            return new Vec3F(source.X + dx * distance / gap, target.Y, source.Z + dz * distance / gap);
        }
        double rad = (yaw - 270) * (Math.PI / 180.0);
        return new Vec3F(
            target.X + (float)(distance * Math.Cos(rad)),
            target.Y,
            target.Z - (float)(distance * Math.Sin(rad)));
    }
}

public sealed record DamagePart(int Power, int Base, int Percent, int Defense, int LevelFactor, int CriticalChance, int Scaling = 100);

public sealed record SkillHit(
    int Level,
    int Luck,
    DamagePart? Physical = null,
    DamagePart? Spell = null,
    int Flat = 0,
    int OutputBonus = 0)
{
    public int AdjustReduction(int amount, DamagePart part, int bonus, bool physical)
    {
        int numerator = physical ? 11000 : 10000;
        int offset = physical ? 100 : 20;
        int rate = part.Defense * numerator / (part.Defense + Level * part.LevelFactor + offset);
        int adjusted = (int)(rate * (1f + bonus / 10000f));
        return amount * Math.Max(0, 10000 - adjusted) / 10000;
    }

    public int ResolveTotal(int reductionBonus = 0)
    {
        int total = Flat;
        if (Physical != null)
        {
            int raw = (Physical.Power + Physical.Base) * Physical.Percent / 100;
            total += Math.Max(1, AdjustReduction(raw, Physical, reductionBonus, true));
        }
        if (Spell != null)
        {
            int raw = (Spell.Power + Spell.Base) * Spell.Percent / 100;
            total += Math.Max(1, AdjustReduction(raw, Spell, reductionBonus, false));
        }
        return Math.Max(0, total * (10000 + OutputBonus) / 10000);
    }
}
