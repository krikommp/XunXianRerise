namespace XunXian.Core.Text;

/// <summary>
/// Masks C/C++ style comments without altering line numbers or character positions.
/// </summary>
public static class SourceLexer
{
    public static string MaskComments(string source)
    {
        ArgumentNullException.ThrowIfNull(source);
        var result = source.ToCharArray();
        char quote = '\0';
        bool inLineComment = false;
        bool inBlockComment = false;

        for (int i = 0; i < source.Length; i++)
        {
            char ch = source[i];
            char next = i + 1 < source.Length ? source[i + 1] : '\0';

            if (inLineComment)
            {
                if (ch == '\n')
                {
                    inLineComment = false;
                }
                else
                {
                    result[i] = ' ';
                }
                continue;
            }

            if (inBlockComment)
            {
                if (ch == '*' && next == '/')
                {
                    result[i] = ' ';
                    result[i + 1] = ' ';
                    inBlockComment = false;
                    i++;
                    continue;
                }
                if (ch is not ('\r' or '\n'))
                {
                    result[i] = ' ';
                }
                continue;
            }

            if (quote != '\0')
            {
                if (ch == '\\')
                {
                    i++;
                    continue;
                }
                if (ch == quote)
                {
                    quote = '\0';
                }
                continue;
            }

            if (ch == '/' && next == '/')
            {
                result[i] = ' ';
                result[i + 1] = ' ';
                inLineComment = true;
                i++;
                continue;
            }

            if (ch == '/' && next == '*')
            {
                result[i] = ' ';
                result[i + 1] = ' ';
                inBlockComment = true;
                i++;
                continue;
            }

            if (ch is '"' or '\'')
            {
                quote = ch;
            }
        }

        return new string(result);
    }
}
