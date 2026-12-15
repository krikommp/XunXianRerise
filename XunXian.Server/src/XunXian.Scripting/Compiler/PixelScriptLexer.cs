using System.Text;

namespace XunXian.Scripting.Compiler;

public enum PixelTokenKind
{
    Ident,
    Number,
    String,
    Char,
    Op,
    Punct,
    Eof
}

public readonly record struct PixelToken(PixelTokenKind Kind, string Text, int Line);

public sealed class PixelScriptException(string message) : InvalidOperationException(message);

public static class PixelScriptLexer
{
    private static readonly HashSet<string> MultiOps = new(StringComparer.Ordinal)
    {
        "::", "->", "++", "--", "<=", ">=", "==", "!=", "&&", "||", "<<", ">>",
        "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=",
    };

    private static bool IsSingleOp(char ch) => "+-*/%<>=!&|^~?:".Contains(ch);
    private static bool IsPunct(char ch) => "(){}[];,.".Contains(ch);

    public static PixelToken[] Tokenize(string source)
    {
        ArgumentNullException.ThrowIfNull(source);
        var tokens = new List<PixelToken>();
        int i = 0;
        int n = source.Length;
        int line = 1;

        while (i < n)
        {
            char ch = source[i];
            if (ch == '\n')
            {
                line++;
                i++;
                continue;
            }
            if (char.IsWhiteSpace(ch))
            {
                i++;
                continue;
            }

            if (ch is '"' or '\'')
            {
                char quote = ch;
                int startLine = line;
                var sb = new StringBuilder();
                i++;
                while (i < n && source[i] != quote)
                {
                    if (source[i] == '\\' && i + 1 < n)
                    {
                        char esc = source[i + 1];
                        sb.Append(esc switch
                        {
                            'n' => '\n',
                            'r' => '\r',
                            't' => '\t',
                            '\\' => '\\',
                            '"' => '"',
                            '\'' => '\'',
                            '0' => '\0',
                            _ => esc,
                        });
                        i += 2;
                    }
                    else
                    {
                        if (source[i] == '\n') line++;
                        sb.Append(source[i]);
                        i++;
                    }
                }
                if (i >= n || source[i] != quote)
                {
                    throw new PixelScriptException($"unterminated string/char literal at line {startLine}");
                }
                i++;
                tokens.Add(new PixelToken(quote == '"' ? PixelTokenKind.String : PixelTokenKind.Char, sb.ToString(), startLine));
                continue;
            }

            if (char.IsAsciiDigit(ch))
            {
                int start = i;
                if (ch == '0' && i + 1 < n && source[i + 1] is 'x' or 'X')
                {
                    i += 2;
                    while (i < n && char.IsAsciiHexDigit(source[i])) i++;
                }
                else
                {
                    while (i < n && char.IsAsciiDigit(source[i])) i++;
                    if (i < n && source[i] == '.')
                    {
                        i++;
                        while (i < n && char.IsAsciiDigit(source[i])) i++;
                    }
                    if (i < n && source[i] is 'f' or 'F') i++;
                }
                tokens.Add(new PixelToken(PixelTokenKind.Number, source[start..i], line));
                continue;
            }

            if (char.IsAsciiLetter(ch) || ch == '_')
            {
                int start = i;
                i++;
                while (i < n && (char.IsAsciiLetterOrDigit(source[i]) || source[i] == '_')) i++;
                tokens.Add(new PixelToken(PixelTokenKind.Ident, source[start..i], line));
                continue;
            }

            if (i + 1 < n && MultiOps.Contains(source.Substring(i, 2)))
            {
                tokens.Add(new PixelToken(PixelTokenKind.Op, source.Substring(i, 2), line));
                i += 2;
                continue;
            }

            if (IsSingleOp(ch))
            {
                tokens.Add(new PixelToken(PixelTokenKind.Op, ch.ToString(), line));
                i++;
                continue;
            }

            if (IsPunct(ch))
            {
                tokens.Add(new PixelToken(PixelTokenKind.Punct, ch.ToString(), line));
                i++;
                continue;
            }

            throw new PixelScriptException($"unexpected character '{ch}' at line {line}");
        }

        tokens.Add(new PixelToken(PixelTokenKind.Eof, "", line));
        return tokens.ToArray();
    }
}
