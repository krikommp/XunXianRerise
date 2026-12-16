namespace Server;

public readonly record struct LootItem(int Template,int Count)
{
    public const int Money=0xff01;
}
