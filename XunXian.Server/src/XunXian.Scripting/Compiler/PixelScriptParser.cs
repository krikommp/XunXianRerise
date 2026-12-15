using System.Globalization;

namespace XunXian.Scripting.Compiler;

public sealed class PixelScriptParser
{
    private static readonly HashSet<string> BaseTypes = new(StringComparer.Ordinal)
    {
        "void", "bool", "char", "short", "int", "long", "float", "double",
        "uint8", "uint16", "uint32", "int64", "uint64", "DWORD", "WORD", "BYTE",
        "string", "variant", "UtilityData", "SAreaPos",
        "CScnUnitS", "CScnObjMngS", "CChaDataMngBase", "CPlayerDataMngS",
        "CNpcDataMngS", "CServerCha", "CServerChaPlayer", "CServerChaNPC",
        "CServerStill", "CPlayerUnit", "CStateMngBase", "CItemMngS",
        "SExcelLine", "SStateGroup",
    };

    private static readonly HashSet<string> TypeQualifiers = new(StringComparer.Ordinal)
    {
        "const", "static", "unsigned", "signed",
    };

    private static readonly HashSet<string> ControlKeywords = new(StringComparer.Ordinal)
    {
        "return", "if", "else", "switch", "case", "default", "for", "while", "break", "continue",
    };

    private readonly PixelToken[] tokens;
    private int pos;

    public PixelScriptParser(PixelToken[] tokens)
    {
        this.tokens = tokens ?? throw new ArgumentNullException(nameof(tokens));
    }

    public static PixelProgram Parse(string source) =>
        new PixelScriptParser(PixelScriptLexer.Tokenize(source)).ParseProgram();

    private PixelToken Peek(int offset = 0)
    {
        int idx = pos + offset;
        return idx < tokens.Length ? tokens[idx] : tokens[^1];
    }

    private PixelToken Advance()
    {
        var tok = Peek();
        pos++;
        return tok;
    }

    private bool Match(PixelTokenKind kind, string? text = null)
    {
        var tok = Peek();
        if (tok.Kind == kind && (text == null || tok.Text == text))
        {
            pos++;
            return true;
        }
        return false;
    }

    private PixelToken Expect(PixelTokenKind kind, string? text = null)
    {
        var tok = Peek();
        if (tok.Kind != kind || (text != null && tok.Text != text))
        {
            throw new PixelScriptException($"expected {kind} '{text}' got {tok.Kind} '{tok.Text}' at line {tok.Line}");
        }
        pos++;
        return tok;
    }

    public PixelProgram ParseProgram()
    {
        var prog = new PixelProgram();
        while (Peek().Kind != PixelTokenKind.Eof)
        {
            while (Match(PixelTokenKind.Punct, ";")) { }
            if (Peek().Kind == PixelTokenKind.Eof) break;

            if (Peek().Kind == PixelTokenKind.Ident && Peek().Text == "enum")
            {
                prog.Enums.Add(ParseEnum());
                continue;
            }

            var (typeName, isPtr, isRef) = ParseTypeSpec();
            string ident = Expect(PixelTokenKind.Ident).Text;
            if (Match(PixelTokenKind.Punct, "("))
            {
                var parms = ParseParamList();
                Expect(PixelTokenKind.Punct, ")");
                if (Match(PixelTokenKind.Punct, ";"))
                {
                    continue; // forward declaration
                }
                Expect(PixelTokenKind.Punct, "{");
                var body = ParseBlockStmts();
                prog.Functions[ident] = new FunctionDef(typeName, ident, parms, body, isRef);
            }
            else
            {
                prog.Globals.Add(ParseVarDeclRest(typeName, ident, isRef, isPtr));
            }
        }
        return prog;
    }

    private EnumDef ParseEnum()
    {
        Expect(PixelTokenKind.Ident, "enum");
        string? enumName = Peek().Kind == PixelTokenKind.Ident ? Advance().Text : null;
        Expect(PixelTokenKind.Punct, "{");
        var entries = new List<(string Name, ScriptExpr? ValueExpr)>();
        while (!(Peek().Kind == PixelTokenKind.Punct && Peek().Text == "}"))
        {
            string name = Expect(PixelTokenKind.Ident).Text;
            ScriptExpr? valExpr = Match(PixelTokenKind.Op, "=") ? ParseExpr() : null;
            entries.Add((name, valExpr));
            if (!Match(PixelTokenKind.Punct, ",")) break;
        }
        Expect(PixelTokenKind.Punct, "}");
        Match(PixelTokenKind.Punct, ";");
        return new EnumDef(enumName, entries.ToArray());
    }

    private (string TypeName, bool IsPtr, bool IsRef) ParseTypeSpec()
    {
        while (Peek().Kind == PixelTokenKind.Ident && TypeQualifiers.Contains(Peek().Text))
        {
            Advance();
        }
        string typeName = Expect(PixelTokenKind.Ident).Text;
        bool isPtr = false, isRef = false;
        while (Peek().Kind == PixelTokenKind.Op && Peek().Text is "*" or "&")
        {
            if (Advance().Text == "*") isPtr = true;
            else isRef = true;
        }
        return (typeName, isPtr, isRef);
    }

    private ScriptParam[] ParseParamList()
    {
        var parms = new List<ScriptParam>();
        if (Peek().Kind == PixelTokenKind.Punct && Peek().Text == ")") return [];
        if (Peek().Kind == PixelTokenKind.Ident && Peek().Text == "void" && Peek(1).Text == ")")
        {
            Advance();
            return [];
        }
        while (true)
        {
            var (tname, isPtr, isRef) = ParseTypeSpec();
            string pname = Peek().Kind == PixelTokenKind.Ident ? Advance().Text : "";
            if (Match(PixelTokenKind.Op, "="))
            {
                _ = ParseAssign();
            }
            parms.Add(new ScriptParam(tname, pname, isRef, isPtr));
            if (!Match(PixelTokenKind.Punct, ",")) break;
        }
        return parms.ToArray();
    }

    private ScriptExpr ParseInitializer()
    {
        if (Match(PixelTokenKind.Punct, "{"))
        {
            var items = new List<ScriptExpr>();
            while (!(Peek().Kind == PixelTokenKind.Punct && Peek().Text == "}"))
            {
                items.Add(ParseInitializer());
                if (!Match(PixelTokenKind.Punct, ",")) break;
            }
            Expect(PixelTokenKind.Punct, "}");
            return new InitListExpr(items.ToArray());
        }
        return ParseAssign();
    }

    private VarDeclStmt ParseVarDeclRest(string typeName, string firstName, bool isRef, bool isPtr)
    {
        var items = new List<VarDeclItem>();
        string name = firstName;
        bool curRef = isRef, curPtr = isPtr;

        while (true)
        {
            var dims = new List<ScriptExpr?>();
            while (Match(PixelTokenKind.Punct, "["))
            {
                if (Match(PixelTokenKind.Punct, "]"))
                {
                    dims.Add(null);
                }
                else
                {
                    dims.Add(ParseExpr());
                    Expect(PixelTokenKind.Punct, "]");
                }
            }

            ScriptExpr? init = null;
            if (Match(PixelTokenKind.Op, "="))
            {
                init = ParseInitializer();
            }
            else if (dims.Count == 0 && Match(PixelTokenKind.Punct, "("))
            {
                var ctorArgs = new List<ScriptExpr>();
                if (!(Peek().Kind == PixelTokenKind.Punct && Peek().Text == ")"))
                {
                    while (true)
                    {
                        ctorArgs.Add(ParseAssign());
                        if (!Match(PixelTokenKind.Punct, ",")) break;
                    }
                }
                Expect(PixelTokenKind.Punct, ")");
                if (ctorArgs.Count == 1) init = ctorArgs[0];
                else if (ctorArgs.Count > 1) init = new InitListExpr(ctorArgs.ToArray());
            }

            items.Add(new VarDeclItem(name, init, curRef, curPtr, dims.ToArray()));
            if (!Match(PixelTokenKind.Punct, ",")) break;

            curRef = false;
            curPtr = false;
            while (Peek().Kind == PixelTokenKind.Op && Peek().Text is "*" or "&")
            {
                if (Advance().Text == "*") curPtr = true;
                else curRef = true;
            }
            name = Expect(PixelTokenKind.Ident).Text;
        }

        Expect(PixelTokenKind.Punct, ";");
        return new VarDeclStmt(typeName, items.ToArray());
    }

    private bool LooksLikeVarDecl()
    {
        int idx = pos;
        if (tokens[idx].Kind != PixelTokenKind.Ident || ControlKeywords.Contains(tokens[idx].Text))
        {
            return false;
        }
        while (idx < tokens.Length && tokens[idx].Kind == PixelTokenKind.Ident && TypeQualifiers.Contains(tokens[idx].Text))
        {
            idx++;
        }
        if (idx >= tokens.Length || tokens[idx].Kind != PixelTokenKind.Ident) return false;
        string first = tokens[idx].Text;
        idx++;
        bool sawPtrOrRef = false;
        while (idx < tokens.Length && tokens[idx].Kind == PixelTokenKind.Op && tokens[idx].Text is "*" or "&")
        {
            sawPtrOrRef = true;
            idx++;
        }
        if (idx < tokens.Length && tokens[idx].Kind == PixelTokenKind.Ident)
        {
            if (BaseTypes.Contains(first) || !sawPtrOrRef) return true;
            var after = idx + 1 < tokens.Length ? tokens[idx + 1] : new PixelToken(PixelTokenKind.Eof, "", 0);
            return after.Text is "=" or ";" or "," or "[" or "(";
        }
        return false;
    }

    private ScriptStmt[] ParseBlockStmts()
    {
        var stmts = new List<ScriptStmt>();
        while (!(Peek().Kind == PixelTokenKind.Punct && Peek().Text == "}"))
        {
            if (Peek().Kind == PixelTokenKind.Eof)
            {
                throw new PixelScriptException("unexpected EOF inside block");
            }
            stmts.Add(ParseStmt());
        }
        Expect(PixelTokenKind.Punct, "}");
        return stmts.ToArray();
    }

    private ScriptStmt ParseStmt()
    {
        if (Match(PixelTokenKind.Punct, ";")) return new BlockStmt([]);
        if (Match(PixelTokenKind.Punct, "{")) return new BlockStmt(ParseBlockStmts());

        var tok = Peek();
        if (tok.Kind == PixelTokenKind.Ident)
        {
            switch (tok.Text)
            {
                case "if":
                    Advance();
                    Expect(PixelTokenKind.Punct, "(");
                    var cond = ParseExpr();
                    Expect(PixelTokenKind.Punct, ")");
                    var thenB = ParseStmt();
                    var elseB = Match(PixelTokenKind.Ident, "else") ? ParseStmt() : null;
                    return new IfStmt(cond, thenB, elseB);
                case "switch":
                    return ParseSwitch();
                case "while":
                    Advance();
                    Expect(PixelTokenKind.Punct, "(");
                    var wCond = ParseExpr();
                    Expect(PixelTokenKind.Punct, ")");
                    return new WhileStmt(wCond, ParseStmt());
                case "for":
                    return ParseFor();
                case "return":
                    Advance();
                    if (Match(PixelTokenKind.Punct, ";")) return new ReturnStmt(null);
                    var rExpr = ParseExpr();
                    Expect(PixelTokenKind.Punct, ";");
                    return new ReturnStmt(rExpr);
                case "break":
                    Advance();
                    Expect(PixelTokenKind.Punct, ";");
                    return new BreakStmt();
                case "continue":
                    Advance();
                    Expect(PixelTokenKind.Punct, ";");
                    return new ContinueStmt();
                case "enum":
                    return new ExprStmt(new LiteralExpr(ParseEnum()));
            }

            if (LooksLikeVarDecl())
            {
                var (tname, isPtr, isRef) = ParseTypeSpec();
                string ident = Expect(PixelTokenKind.Ident).Text;
                return ParseVarDeclRest(tname, ident, isRef, isPtr);
            }
        }

        var expr = ParseExpr();
        Expect(PixelTokenKind.Punct, ";");
        return new ExprStmt(expr);
    }

    private SwitchStmt ParseSwitch()
    {
        Expect(PixelTokenKind.Ident, "switch");
        Expect(PixelTokenKind.Punct, "(");
        var expr = ParseExpr();
        Expect(PixelTokenKind.Punct, ")");
        Expect(PixelTokenKind.Punct, "{");

        var cases = new List<SwitchCase>();
        while (!(Peek().Kind == PixelTokenKind.Punct && Peek().Text == "}"))
        {
            ScriptExpr? caseVal;
            if (Match(PixelTokenKind.Ident, "case"))
            {
                caseVal = ParseExpr();
                Expect(PixelTokenKind.Op, ":");
            }
            else if (Match(PixelTokenKind.Ident, "default"))
            {
                caseVal = null;
                Expect(PixelTokenKind.Op, ":");
            }
            else
            {
                throw new PixelScriptException($"expected case/default inside switch, got {Peek().Text}");
            }

            var body = new List<ScriptStmt>();
            while (!(Peek().Kind == PixelTokenKind.Punct && Peek().Text == "}") &&
                   !(Peek().Kind == PixelTokenKind.Ident && Peek().Text is "case" or "default"))
            {
                body.Add(ParseStmt());
            }
            cases.Add(new SwitchCase(caseVal, body.ToArray()));
        }
        Expect(PixelTokenKind.Punct, "}");
        return new SwitchStmt(expr, cases.ToArray());
    }

    private ForStmt ParseFor()
    {
        Expect(PixelTokenKind.Ident, "for");
        Expect(PixelTokenKind.Punct, "(");
        ScriptStmt? init;
        if (Match(PixelTokenKind.Punct, ";"))
        {
            init = null;
        }
        else if (LooksLikeVarDecl())
        {
            var (tname, isPtr, isRef) = ParseTypeSpec();
            string ident = Expect(PixelTokenKind.Ident).Text;
            init = ParseVarDeclRest(tname, ident, isRef, isPtr);
        }
        else
        {
            init = new ExprStmt(ParseExpr());
            Expect(PixelTokenKind.Punct, ";");
        }

        var cond = Peek().Kind == PixelTokenKind.Punct && Peek().Text == ";" ? null : ParseExpr();
        Expect(PixelTokenKind.Punct, ";");
        var post = Peek().Kind == PixelTokenKind.Punct && Peek().Text == ")" ? null : ParseExpr();
        Expect(PixelTokenKind.Punct, ")");
        return new ForStmt(init, cond, post, ParseStmt());
    }

    private ScriptExpr ParseExpr() => ParseAssign();

    private ScriptExpr ParseAssign()
    {
        var left = ParseTernary();
        if (Peek().Kind == PixelTokenKind.Op &&
            Peek().Text is "=" or "+=" or "-=" or "*=" or "/=" or "%=" or "&=" or "|=" or "^=")
        {
            string op = Advance().Text;
            return new AssignExpr(op, left, ParseAssign());
        }
        return left;
    }

    private ScriptExpr ParseTernary()
    {
        var cond = ParseLogicalOr();
        if (Match(PixelTokenKind.Op, "?"))
        {
            var tExpr = ParseExpr();
            Expect(PixelTokenKind.Op, ":");
            var fExpr = ParseTernary();
            return new TernaryExpr(cond, tExpr, fExpr);
        }
        return cond;
    }

    private ScriptExpr ParseLogicalOr()
    {
        var expr = ParseLogicalAnd();
        while (Match(PixelTokenKind.Op, "||")) expr = new BinaryExpr("||", expr, ParseLogicalAnd());
        return expr;
    }

    private ScriptExpr ParseLogicalAnd()
    {
        var expr = ParseBitOr();
        while (Match(PixelTokenKind.Op, "&&")) expr = new BinaryExpr("&&", expr, ParseBitOr());
        return expr;
    }

    private ScriptExpr ParseBitOr()
    {
        var expr = ParseBitXor();
        while (Match(PixelTokenKind.Op, "|")) expr = new BinaryExpr("|", expr, ParseBitXor());
        return expr;
    }

    private ScriptExpr ParseBitXor()
    {
        var expr = ParseBitAnd();
        while (Match(PixelTokenKind.Op, "^")) expr = new BinaryExpr("^", expr, ParseBitAnd());
        return expr;
    }

    private ScriptExpr ParseBitAnd()
    {
        var expr = ParseEquality();
        while (Match(PixelTokenKind.Op, "&")) expr = new BinaryExpr("&", expr, ParseEquality());
        return expr;
    }

    private ScriptExpr ParseEquality()
    {
        var expr = ParseRelational();
        while (Peek().Kind == PixelTokenKind.Op && Peek().Text is "==" or "!=")
        {
            string op = Advance().Text;
            expr = new BinaryExpr(op, expr, ParseRelational());
        }
        return expr;
    }

    private ScriptExpr ParseRelational()
    {
        var expr = ParseShift();
        while (Peek().Kind == PixelTokenKind.Op && Peek().Text is "<" or "<=" or ">" or ">=")
        {
            string op = Advance().Text;
            expr = new BinaryExpr(op, expr, ParseShift());
        }
        return expr;
    }

    private ScriptExpr ParseShift()
    {
        var expr = ParseAdditive();
        while (Peek().Kind == PixelTokenKind.Op && Peek().Text is "<<" or ">>")
        {
            string op = Advance().Text;
            expr = new BinaryExpr(op, expr, ParseAdditive());
        }
        return expr;
    }

    private ScriptExpr ParseAdditive()
    {
        var expr = ParseMultiplicative();
        while (Peek().Kind == PixelTokenKind.Op && Peek().Text is "+" or "-")
        {
            string op = Advance().Text;
            expr = new BinaryExpr(op, expr, ParseMultiplicative());
        }
        return expr;
    }

    private ScriptExpr ParseMultiplicative()
    {
        var expr = ParseUnary();
        while (Peek().Kind == PixelTokenKind.Op && Peek().Text is "*" or "/" or "%")
        {
            string op = Advance().Text;
            expr = new BinaryExpr(op, expr, ParseUnary());
        }
        return expr;
    }

    private bool LooksLikeAngleCast()
    {
        if (!(Peek().Kind == PixelTokenKind.Op && Peek().Text == "<")) return false;
        int idx = pos + 1;
        while (idx < tokens.Length && tokens[idx].Kind == PixelTokenKind.Ident && TypeQualifiers.Contains(tokens[idx].Text))
        {
            idx++;
        }
        if (idx >= tokens.Length || tokens[idx].Kind != PixelTokenKind.Ident) return false;
        idx++;
        while (idx < tokens.Length && tokens[idx].Kind == PixelTokenKind.Op && tokens[idx].Text is "*" or "&")
        {
            idx++;
        }
        return idx + 1 < tokens.Length &&
               tokens[idx].Kind == PixelTokenKind.Op && tokens[idx].Text == ">" &&
               tokens[idx + 1].Kind == PixelTokenKind.Punct && tokens[idx + 1].Text == "(";
    }

    private ScriptExpr ParseUnary()
    {
        if (Peek().Kind == PixelTokenKind.Op && Peek().Text is "!" or "~" or "+" or "-" or "++" or "--" or "*" or "&")
        {
            string op = Advance().Text;
            return new UnaryExpr(op, ParseUnary(), Postfix: false);
        }
        return ParsePostfix();
    }

    private ScriptExpr ParsePostfix()
    {
        var expr = ParsePrimary();
        while (true)
        {
            if (Match(PixelTokenKind.Punct, "("))
            {
                var args = new List<ScriptExpr>();
                if (!(Peek().Kind == PixelTokenKind.Punct && Peek().Text == ")"))
                {
                    while (true)
                    {
                        args.Add(ParseExpr());
                        if (!Match(PixelTokenKind.Punct, ",")) break;
                    }
                }
                Expect(PixelTokenKind.Punct, ")");
                expr = new CallExpr(expr, args.ToArray());
            }
            else if (Match(PixelTokenKind.Punct, "."))
            {
                expr = new MemberExpr(expr, Expect(PixelTokenKind.Ident).Text, IsArrow: false);
            }
            else if (Match(PixelTokenKind.Op, "->"))
            {
                expr = new MemberExpr(expr, Expect(PixelTokenKind.Ident).Text, IsArrow: true);
            }
            else if (Match(PixelTokenKind.Punct, "["))
            {
                var idx = ParseExpr();
                Expect(PixelTokenKind.Punct, "]");
                expr = new IndexExpr(expr, idx);
            }
            else if (Peek().Kind == PixelTokenKind.Op && Peek().Text is "++" or "--")
            {
                expr = new UnaryExpr(Advance().Text, expr, Postfix: true);
            }
            else
            {
                break;
            }
        }
        return expr;
    }

    private ScriptExpr ParsePrimary()
    {
        if (LooksLikeAngleCast())
        {
            Advance();
            var (tname, _, _) = ParseTypeSpec();
            Expect(PixelTokenKind.Op, ">");
            Expect(PixelTokenKind.Punct, "(");
            var inner = ParseExpr();
            Expect(PixelTokenKind.Punct, ")");
            return new CastExpr(tname, inner);
        }

        var tok = Peek();
        if (tok.Kind == PixelTokenKind.Number)
        {
            Advance();
            return new LiteralExpr(ParseNumberLiteral(tok.Text));
        }
        if (tok.Kind == PixelTokenKind.String)
        {
            Advance();
            return new LiteralExpr(tok.Text);
        }
        if (tok.Kind == PixelTokenKind.Char)
        {
            Advance();
            return new LiteralExpr(tok.Text.Length > 0 ? (int)tok.Text[0] : 0);
        }
        if (tok.Kind == PixelTokenKind.Ident)
        {
            string ident = Advance().Text;
            if (Match(PixelTokenKind.Op, "::"))
            {
                string member = Expect(PixelTokenKind.Ident).Text;
                return new ScopedIdentExpr(ident, member);
            }
            return new IdentExpr(ident);
        }
        if (Match(PixelTokenKind.Punct, "("))
        {
            var expr = ParseExpr();
            Expect(PixelTokenKind.Punct, ")");
            return expr;
        }
        throw new PixelScriptException($"unexpected token {tok.Kind} '{tok.Text}' at line {tok.Line}");
    }

    private static object ParseNumberLiteral(string text)
    {
        if (text.StartsWith("0x", StringComparison.OrdinalIgnoreCase))
        {
            return Convert.ToInt64(text[2..], 16);
        }
        if (text.Contains('.') || text.EndsWith('f') || text.EndsWith('F'))
        {
            var clean = text.TrimEnd('f', 'F');
            return double.Parse(clean, CultureInfo.InvariantCulture);
        }
        return long.Parse(text, CultureInfo.InvariantCulture);
    }
}
