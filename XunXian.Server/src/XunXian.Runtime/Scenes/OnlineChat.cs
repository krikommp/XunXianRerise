using Server;

namespace XunXian.Runtime.Scenes;

public sealed record PrivateMessage(OnlinePlayer Recipient, string SenderName, string Text, int Vip);

public sealed partial class OnlineGame
{
    public PrivateMessage? SendPrivateMessage(OnlinePlayer sender, string recipientName, string text,
        IEnumerable<OnlinePlayer> reachablePlayers)
    {
        if (!CanChat(sender)) return null;
        var recipient = reachablePlayers.FirstOrDefault(player => CanChat(player) &&
            string.Equals(player.CharacterName, recipientName, StringComparison.Ordinal));
        return recipient == null ? null : new(recipient, sender.CharacterName, text, Vip: 0);
    }

    private bool CanChat(OnlinePlayer player) => Registered(player) && !disconnectDeadlines.ContainsKey(player);
}
