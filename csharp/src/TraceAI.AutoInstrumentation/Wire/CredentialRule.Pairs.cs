using System.Text.RegularExpressions;
using SourceEdit=TraceAI.AutoInstrumentation.Wire.PrivacyCatalog.SourceEdit;

namespace TraceAI.AutoInstrumentation.Wire;

/// <summary>name=value, name: value, --name value and the other forms that put a name next to its value.</summary>
internal static partial class CredentialRule
{
    private static readonly HashSet<string> Commands=List("commands"), Schemes=List("schemes"), FlagWords=List("flag_words"), AfterWords=List("after_words");
    private const string SpaceClass=PrivacyText.SpaceClass+"\\ufeff";
    private static readonly Regex
        // Both are tried only where one of their words can start (Precedes).
        UserBefore=Rx(@"\A(?:user|user[ _-]?name|usr|uid|login|e-?mail|user[ _-]?id)[""'`*]{0,3}[ \t]*(?:=>|[:=])[* \t]*[""'`]?[^"+SpaceClass+@",;&""'`(){}=]{1,80}[""'`]?[ \t]*(?:[,;&/]|and|or)?[ \t]*(?:\r?\n)?[ \t]*(?:- )?[""'`*:]{0,2}$",true),
        PassBefore=Rx(@"\A(?:pass|password|passcode|pwd)[""']?[ \t]*(?:=>|[:=])[ \t]*[""']?[^"+SpaceClass+@",;&""'{}()=]{1,80}[""']?[ \t]*[,;&]?[ \t]*[""':]{0,2}$",true),
        PairLine=Whole(@"[ \t]*(?:- )?[""']?[A-Za-z_][A-Za-z0-9_.-]*[""']?[ \t]*:(?:[ \t]+[^ \t].*)?"),
        Standard=Whole("[A-Z]{2,6}[ -]?[0-9.]+|(?:[Oo]?[Aa]uth|SAML|saml|HTTP|http|[Rr]bac|RBAC|[Ll]evel|[Aa]rgon)[0-9](?:[.][0-9])?"),
        CurlHeader=Rx(@"(?:-H|--header)[ \t]*[""']$"),
        ParameterStart=Rx(@"\A[A-Za-z][A-Za-z0-9_-]*="), ParameterValue=Rx(@"=[""']?[^ ""',]{6,}"),
        Wrapper=Rx(@"\A(?:await[ ]+|new[ ]+)?(?:[A-Za-z_][A-Za-z0-9_]*(?:\.|::))*(?:SecretStr|SecretString|SecretBytes|Secret|Some|str|String|bytes|b64decode|new|from)\([ ]*b?([""'])([^""'\r\n]+)\1"),
        Default=Rx(@"(?:[ ](?:or|\|\||\?\?)[ ]+|(?:getenv|get|env|fetch|getOrDefault|getProperty)\([ ]*[""'][^""'\r\n]+[""'][ ]*,[ ]*|\?[ ]*[""'][^""'\r\n]*[""'][ ]*:[ ]*)([""'`])([^""'`\r\n]+)\1"),
        DumpBefore=Rx(@"[A-Za-z_]:[^ \t:""']*[ ]+$"), DumpAfter=Rx(@"\A[ ]+[A-Za-z_][A-Za-z0-9_]*:[^ \t]"),
        BracketString=Rx(@"([""'])([^""'\r\n]*)\1([ \t]*:)?"), Schema=Rx(@"[""']?(?:type|description|minLength|required|valueFrom)[""']?[ \t]*:"),
        StringGroup=Whole(@"\([ \t\r\n]*b?([""'])[^""'\r\n]*\1(?:[ \t\r\n]*,[ \t\r\n]*b?([""'])[^""'\r\n]*\2)*[ \t\r\n,]*\)"),
        ValueTag=Rx(@"\A(?:(?:!![a-z]+|&[A-Za-z_][A-Za-z0-9_]*)[ \t]+(?=[^ \t\r\n])|string\([0-9]+\)[ ]+(?=""))"),
        JoinedString=Rx(@"[ ]*[+.]?[ ]*([""'])([^""'\r\n]{4,})\1"),
        ShellDefault=Rx(@"\A\$\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}\r\n]{4,})\}"),
        CapitalWord=Whole("[A-Z][A-Z_]+"), FourLetters=Rx(@"\A[a-z]{4}(?: [a-z]{4}){3}(?![A-Za-z0-9 ])");

    // ---- What stands around a value --------------------------------------------------------------------------------------------
    private static string QuoteAt(string text,int at)
    {
        if(at>=text.Length) return "";
        char c=text[at];
        if(c=='`') return "`";
        if(c is not ('"' or '\'')) return "";
        bool triple=at+2<text.Length&&text[at+1]==c&&text[at+2]==c;
        return c=='"'?triple?"\"\"\"":"\"":triple?"'''":"'";
    }
    private static char QuoteBefore(string text,int end)=>end>0&&text[end-1] is '"' or '\'' or '`'?text[end-1]:'\0';
    /// <summary>The closing quote after at, or -1. With a plain quote a backslash skips the next character and three line breaks end it.</summary>
    private static int CloseOf(Scan scan,string text,string quote,int at,int limit)
    {
        int first=at,lines=0; bool one=quote.Length==1;
        if(one&&scan.KnownClose(text,quote[0],at,limit,out int known)) return known;
        while(at<limit)
        {
            char c=text[at];
            if(one&&c=='\n'&&++lines>3) break;
            if(c==quote[0]&&(one||StartsAt(text,at,quote))) { scan.Charge(at-first); if(one) scan.RememberClose(text,quote[0],first,limit,at); return at; }
            at+=one&&c=='\\'?2:1;
        }
        scan.Charge(at-first);
        if(one&&at>=limit) scan.RememberClose(text,quote[0],first,limit,-1);
        return -1;
    }
    private static int SeparatorAt(string text,int at)
    {
        if(at>=text.Length) return 0;
        char c=text[at],next=at+1<text.Length?text[at+1]:'\0';
        if(c is '='or '!'&&next=='=') return at+2<text.Length&&text[at+2]=='='?3:2;
        return c switch { '='=>next=='>'?2:1, ':'=>next=='='?2:1, _=>0 };
    }
    /// <summary>A name and a separator start at at; blanks and one quote before the name are allowed.</summary>
    private static bool PairAhead(string text,int at)
    {
        at=Blanks(text,at);
        string quote=QuoteAt(text,at); at+=quote.Length;
        if(at>=text.Length||!(Letter(text[at])||text[at] is '_' or '-')) return false;
        int end=at; while(end<text.Length&&NameChar(text[end])&&end-at<128) end++;
        if(quote.Length>0&&StartsAt(text,end,quote)) end+=quote.Length;
        end=Blanks(text,end,8);
        return SeparatorAt(text,end)>0&&!StartsAt(text,end,"://");
    }
    /// <summary>The end of a value without quotes: blank space, a delimiter before another pair, a closing bracket that was not opened,
    /// an escaped line break or quote.</summary>
    private static int WordEnd(Scan scan,string text,int at,int limit)
    {
        int first=at,depth=0; bool brackets=false;
        while(StartsAt(text,at,Mark)) at+=Mark.Length;
        if(scan.KnownWordEnd(text,at,limit) is var known&&known>=0) at=known;
        else for(;at<limit;at++)
        {
            char c=text[at];
            if(Alnum(c)) continue;
            if(Space(c)) break;
            char next=at+1<text.Length?text[at+1]:'\0'; bool last=at+1>=text.Length;
            if(c is '(' or '[' or '{') { depth++; brackets=true; }
            else if(c is ')' or ']' or '}') { if(depth==0) break; depth--; }
            else if(c is ',' or ';' or '&'&&(at+1>=limit||Space(next)||PairAhead(text,at+1))) break;
            else if(c=='\\'&&next is 'n' or 'r' or 't' or '"' or '\'' or '\\') break;
            else if(c=='&'&&StartsAt(text,at,"&quot;")||c=='<'&&next=='/'||c=='|'&&(last||next==' ')) break;
            else if(c is '"' or '`'||c=='\''&&(at+1>=limit||!Alnum(next))) break;
        }
        if(known<0) { scan.Charge(at-first); if(!brackets) scan.RememberWord(text,first,at,limit); }
        while(at>first&&text[at-1] is ',' or ';') at--;
        return at;
    }
    /// <summary>No sentence goes on after at: the end of the line, punctuation of a list, a comment, a flag or another pair.</summary>
    private static bool Closed(string text,int at)
    {
        int next=AllBlanks(text,at);
        if(next>=text.Length||"\r\n,;)]}(|&<>\"'`#".Contains(text[next])||StartsAt(text,next,"//")||StartsAt(text,next,"\\n")||StartsAt(text,next,"\\r")||StartsAt(text,next,"\\\"")||StartsAt(text,next,"--")) return true;
        if(text[next]=='.'&&(next+1>=text.Length||Space(text[next+1]))) return true;
        return next>at&&(text[next]=='-'||PairAhead(text,next));
    }
    /// <summary>A user name (user: bob) stands directly before at.</summary>
    private static bool UserPrecedes(string text,int at)=>Precedes(UserBefore,text,at,true,static (first,second)=>first is 'u'&&second is 's' or 'i'||first is 'l'&&second is 'o'||first is 'e'&&second is 'm' or '-');
    /// <summary>A password (password: x) stands directly before at.</summary>
    private static bool PasswordPrecedes(string text,int at)=>Precedes(PassBefore,text,at,false,static (first,second)=>first is 'p'&&second is 'a' or 'w');
    private static bool Precedes(Regex rule,string text,int at,bool word,Func<char,char,bool> starts)
    {
        int from=Math.Max(0,at-160);
        for(int k=at-4;k>=from;k--)
            if(starts((char)(text[k]|32),(char)(text[k+1]|32))&&(!word||k==from||!Alnum(text[k-1]))&&rule.Match(text,k,at-k).Success) return true;
        return false;
    }
    /// <summary>The name is first on its line, or stands after export, set, -e, env, "- ", ';' or other X=y words.</summary>
    private static bool SettingsLine(Page page,int name)
    {
        string text=page.Text; int start=page.LineStart(name);
        int k=Blanks(text,start,int.MaxValue); if(k>name) k=name;
        if(k<name&&page.Is(k,"- ")) k+=2;
        if(k<name&&text[k] is '"' or '\'') k++;
        if(k==name||page.Before(name,';')&&name>start) return true;
        int end=text[name-1] is '"' or '\''?name-1:name,left=end;
        while(left>start&&Blank(text[left-1])) left--;
        if(left<end)
            foreach(string word in SettingWords)
                if(EndsAt(text,left,word)&&left-word.Length is var first&&first>=start&&(first==start||Blank(text[first-1])||text[first-1] is '"' or '\'')) return true;
        return page.SettingsBefore(name);
    }
    private static readonly string[] SettingWords=["-e","--env","export","set","ENV","ARG","environment:"];
    /// <summary>The end of name=value at the start of a line or right after ';', where the value may hold blanks: the next pair, a
    /// delimiter before one, a comment or the end of the line. When the rest is a command or a sentence it ends at its first word.</summary>
    private static int SettingEnd(Page page,int start,int word,int line,bool upper)
    {
        string text=page.Text; int at=start;
        for(;at<line;at++)
        {
            char c=text[at];
            if(c is ',' or ';' or '&'&&(at+1>=line||PairAhead(text,at+1))) break;
            if(Blank(c)&&(PairAhead(text,at+1)||page.At(at+1) is '#' or ' ' or '\t')) break;
            if(c is ')' or ']' or '}' or '"' or '\'' or '`' or '<'&&!(upper&&at<word)||page.Is(at,"\\n")||page.Is(at,"\\r")||page.Is(at,"\\\"")||page.Is(at,"&quot;")) break;
        }
        page.Scan.Charge(at-start);
        while(at>start&&Blank(text[at-1])) at--;
        if(at<word) return word;
        string rest=text[word..at];
        foreach(string sign in CommandSigns) if(rest.Contains(sign,StringComparison.Ordinal)) return word;
        var words=Words(rest);
        return words.Count>0&&(Commands.Contains(Lower(words[0]))||words.Any(static w=>Sentence.Contains(Lower(w).Trim('.',',')))||rest[^1] is '.' or '?')?word:at;
    }
    private static readonly string[] CommandSigns=[" -"," /","|","&&",">",", "];
    /// <summary>DB_PASSWORD=ab)c"d : in a settings line only a blank, an escape or a closing tag ends the word.</summary>
    private static int UpperEnd(Page page,int start,int line)
    {
        string text=page.Text; int at=start;
        while(at<line&&!Space(text[at])&&!page.Is(at,"\\n")&&!page.Is(at,"\\r")&&!page.Is(at,"\\\"")&&!page.Is(at,"\\'")&&!page.Is(at,"&quot;")&&!page.Is(at,"</")
            &&!(text[at] is ',' or ';' or '&'&&PairAhead(text,at+1))) at++;
        page.Scan.Charge(at-start);
        while(at>start&&text[at-1] is ',' or ';') at--;
        return at;
    }
    private static bool LowerWords(string text)
    {
        int start=-1;
        for(int i=0;i<=text.Length;i++)
        {
            if(i<text.Length&&!PrivacyText.Space(text[i])) { if(!Low(text[i])) return false; if(start<0) start=i; continue; }
            if(start>=0&&Sentence.Contains(text[start..i])) return false;
            start=-1;
        }
        return true;
    }
    /// <summary>The pair stands alone on its line in a YAML block, or under a [section] line.</summary>
    private static bool SettingsBlock(Page page,int name,int line,char separator)
    {
        string text=page.Text; int start=page.LineStart(name);
        var before=text.AsSpan(start,name-start).Trim(" \t");
        if(before.Length>1||before.Length==1&&before[0]!='-') return false;
        if(separator=='=') return page.InSection(start);
        // The nearest line above and below that holds something.
        bool Pair(int at,int from,int to)
        {
            int first=at; while(first>from&&text[first-1]!='\n') first--;
            int last=text.IndexOf('\n',at,to-at); if(last<0) last=to;
            while(last>first&&text[last-1]=='\r') last--;
            page.Scan.Charge(last-first);
            return PairLine.Match(text,first,last-first).Success;
        }
        int up=start-1; while(up>=0&&PrivacyText.Space(text[up])) up--;
        if(up>=0&&Pair(up,0,start)) return true;
        int down=line; while(down<text.Length&&PrivacyText.Space(text[down])) down++;
        page.Scan.Charge(start-up+down-line);
        return down<text.Length&&Pair(down,line,text.Length);
    }

    // ---- Authorization and Cookie -----------------------------------------------------------------------------------------------
    /// <summary>text[start..end] is the value of an Authorization header, up to the line end or the closing quote.</summary>
    private static List<SourceEdit> Authorization(Scan scan,string text,int start,int end,bool quoted,bool tight,bool header,bool curl=false)
    {
        int word=start;
        if(word<end&&Letter(text[word])) while(word<end&&(Alnum(text[word])||text[word]=='-')) word++;
        if(word==start||word>=end||!Blank(text[word]))
        {
            int stop=quoted?end:WordEnd(scan,text,start,end);
            scan.Charge(32*Math.Max(0,stop-start));
            string bare=stop>start?text[start..stop]:"";
            if(bare.Length==0||Placeholder(bare,Plain)||Reference(bare,text,start,end,"authorization")||FilePlace(bare)) return [];
            bool hide=quoted&&!bare.Contains(' ')||tight||curl&&stop>=end||Token(bare)
                ||header&&Closed(text,stop)&&!(stop<text.Length&&text[stop]==',')&&bare.Length>=8&&Mixed(bare)&&!Standard.IsMatch(bare);
            return hide?[new(start,stop,Mark)]:[];
        }
        string scheme=Lower(text[start..word]);
        int from=AllBlanks(text,word),to=WordEnd(scan,text,from,end); scan.Charge(32*Math.Max(0,to-start));
        string value=to>from?text[from..to]:"";
        if(value.Length==0||value[0] is '<' or '[' or '{' or '('||value.StartsWith("${",StringComparison.Ordinal)||Placeholder(value,Plain)||Reference(value,text,from,Math.Max(from,end),"")) return [];
        bool alone=AllBlanks(text,to)>=end||to<text.Length&&text[to] is ',' or ';';
        List<SourceEdit> credential=[new(start,to,Mark)],whole=[new(start,end,Mark)];
        if(scheme is "bearer" or "basic") return alone||quoted||Mixed(value)?credential:[];
        bool known=Schemes.Contains(scheme);
        bool parameters=(known||header)&&ParameterStart.IsMatch(value);
        if(parameters) scan.Charge(end-from);
        if(parameters&&ParameterValue.Match(text,from,end-from).Success)
            return known&&scheme!="token"||!alone||Mixed(value[(value.IndexOf('=')+1)..].Trim('"','\''))?whole:[];
        if(known) return Mixed(value)&&!Standard.IsMatch(value)||header&&alone&&value.Length>2&&value.IndexOf(':',1,value.Length-2)>=0||(quoted||curl)&&alone&&value[^1] is not ('.' or '?')?credential:[];
        return header&&alone&&(value.Length>=8&&Mixed(value)&&!Standard.IsMatch(value)||Uuid.IsMatch(value))?whole:[];
    }
    private static bool CookieChar(char c)=>Alnum(c)||"!#$%&'*+.^_`|~-".Contains(c);
    /// <summary>A cookie header is hidden when one of its parts holds a credential; Path=/ and theme=dark hold none.</summary>
    private static List<SourceEdit> Cookie(Scan scan,string text,int start,int end)
    {
        if(end<=start||scan.NoCookie(text,start,end)) return [];
        scan.Charge(8*(end-start));
        string value=text[start..end],trimmed=TrimBlank(value);
        List<SourceEdit> whole=[new(start,end,Mark)];
        int name=0; while(name<trimmed.Length&&CookieChar(trimmed[name])) name++;
        bool parts=name>0&&name+1<trimmed.Length&&trimmed[name]=='='&&trimmed[name+1]!=';'&&!Space(trimmed[name+1]);
        if(!parts||Base64End.IsMatch(trimmed)) return !trimmed.Contains(' ')&&(Weak(trimmed)||Token(trimmed))?[new(start,start+trimmed.Length,Mark)]:[];
        int floor=0;
        for(int equals=value.IndexOf('=');equals>=0;equals=floor<value.Length?value.IndexOf('=',floor):-1)
        {
            int first=equals; while(first>floor&&CookieChar(value[first-1])) first--;
            floor=equals+1;
            if(first==equals) continue;
            int stop=equals+1; while(stop<value.Length&&value[stop]!=';'&&!Space(value[stop])) stop++;
            if(stop==equals+1) continue;
            floor=stop;
            string part=value[first..equals],held=value[(equals+1)..stop].Trim('"','\'',','),low=Lower(part);
            if(low is "samesite" or "path" or "domain" or "max-age" or "expires" or "version"||held==Mark||Placeholder(held,Plain)) continue;
            if(Token(held)&&!DateLike(held)||Weak(held,true)||held.Length>3&&low is "sid" or "ssid" or "jsessionid" or "phpsessid" or "connect.sid") return whole;
            if(held.Length>3&&KindOf(part) is { Class: not NameClass.None } kind&&(kind.Last is "session" or "token" or "sid" or "auth"||Mixed(held))) return whole;
        }
        scan.RememberNoCookie(text,start,end,start+value.AsSpan().TrimEnd(" \t").LastIndexOf(' '));
        return [];
    }

    // ---- Values with a default, brackets, the lines below ------------------------------------------------------------------------
    /// <summary>password = os.getenv("X", "secret"), = a or "secret", = SecretStr("secret"). A default is read up to 2,000 characters
    /// after the name.</summary>
    private static List<SourceEdit> Statement(Page page,int start,int line,Kind kind)
    {
        string text=page.Text; List<SourceEdit> result=[];
        void Add(Group group) { if(InQuotes(group.Value,kind)) result.Add(new(group.Index,group.Index+group.Length,Mark)); }
        int at=start,level=0,next=start;
        while(next<line)
        {
            var match=page.NextDefault(next,line);
            if(!match.Success||match.Index+match.Length>start+2000) break;
            page.Scan.Charge(match.Index-at+8*match.Length+128);
            for(;at<match.Index;at++) level+=text[at] is '(' or '[' or '{'?1:text[at] is ')' or ']' or '}'?-1:0;
            if(level==0||match.ValueSpan[0] is not (' ' or '?')) Add(match.Groups[2]);
            next=match.Index+match.Length;
        }
        if(start<line&&(Letter(text[start])||text[start]=='_')&&Wrapper.Match(text,start,line-start) is { Success: true } wrapped) Add(wrapped.Groups[2]);
        return result;
    }
    /// <summary>{Host:db Password:x} or map[a:b password:x]: tight pairs side by side.</summary>
    private static bool TightDump(Page page,int name,int end)
    {
        if(page.OpenBracket(name) is not ('[' or '{')) return false;
        int start=Math.Max(page.LineStart(name),name-512);
        return DumpBefore.Match(page.Text,start,name-start).Success||DumpAfter.Match(page.Text,end,Math.Min(80,page.Text.Length-end)).Success;
    }
    /// <summary>The value begins with a bracket: up to the closing one when a word in it is a credential.</summary>
    private static List<SourceEdit> Bracket(Page page,int start,Kind kind,string quote,bool tight)
    {
        string text=page.Text; int end=MemberEnd(page.Scan,text,start);
        if(text[end-1] is not (')' or ']' or '}')) return [];
        page.Scan.Charge(16*(end-start));
        string value=text[start..end];
        if(Schema.IsMatch(value)||value[0]=='('&&!StringGroup.IsMatch(value)) return [];                          // a JSON schema, an expression
        var strings=BracketString.Matches(value).Where(static m=>!m.Groups[3].Success).Select(static m=>m.Groups[2].Value).ToArray();
        bool bad;
        page.Scan.Charge(128*strings.Length);
        if(strings.Length>0) bad=strings.Any(item=>item.Length>1&&InQuotes(item,kind)&&(kind.Class!=NameClass.Clear||!item.Contains(' ')));
        else
        {
            if(value[0]=='(') return [];
            var words=value.Split(BracketEdges,StringSplitOptions.RemoveEmptyEntries);
            bad=kind.Class==NameClass.Clear?words.Any(static word=>Mixed(word)&&!Reference(word))||tight&&words.Length==1&&!Plain.Contains(words[0])&&words[0].All(Low)&&value[0]=='['
                :words.Any(static word=>Weak(word));
        }
        return bad?[new(start,end,quote+Mark+quote)]:[];
    }
    private static readonly char[] BracketEdges=[']','[','(',')','{','}',',',';',' ','\t','\r','\n'];
    /// <summary>Nothing stands after the name: one word or one quoted value on the next line, or a list of words.</summary>
    private static List<SourceEdit> NextLines(Page page,int line,Kind kind)
    {
        string text=page.Text; var lines=new List<(int Start,int End)>(); int at=line;
        while(at<text.Length&&lines.Count<40)
        {
            at+=page.Is(at,"\r\n")?2:1;
            int stop=text.AsSpan(at).IndexOfAny('\r','\n') is var length&&length<0?text.Length:at+length;
            page.Scan.Charge(stop-at);
            lines.Add((AllBlanks(text,at),stop)); at=stop;
        }
        static bool Empty((int Start,int End) line)=>line.Start>=line.End;
        var full=lines.Where(l=>!Empty(l)&&!page.Is(l.Start,"```")).ToList();
        if(full.Count==0||lines.Count-full.Count>3&&lines.Count>2&&Empty(lines[0])&&Empty(lines[1])&&Empty(lines[2])) return [];
        var (start,end)=full[0]; List<SourceEdit> result=[];
        if(page.Is(start,"- "))
        {
            foreach(var item in full)
            {
                if(!page.Is(item.Start,"- ")) break;
                int from=Math.Min(Blanks(text,item.Start+1),item.End); string word=text[from..item.End].TrimEnd(' ','\t').Trim('"','\'');
                if(word.Contains(' ')||!Mixed(word)) continue;
                int place=text.IndexOf(word,from,StringComparison.Ordinal);
                result.Add(new(place,place+word.Length,Mark));
            }
            return result;
        }
        string quote=QuoteAt(text,start);
        if(quote is "\"" or "'")
        {
            int close=CloseOf(page.Scan,text,quote,start+1,end);
            if(close>0&&Blanks(text,close+1)>=end-1&&InQuotes(text[(start+1)..close],kind)) result.Add(new(start+1,close,Mark));
            return result;
        }
        string value=text[start..end].TrimEnd(' ','\t');
        if(!value.Contains(' ')&&Mixed(value)&&!Placeholder(value,Plain)&&!Reference(value,kind.Name)&&!DateLike(value)) result.Add(new(start,start+value.Length,Mark));
        return result;
    }
    /// <summary>YAML | and >: the deeper lines after the name.</summary>
    private static List<SourceEdit> Block(Page page,int line,int name)
    {
        string text=page.Text; int first=page.LineStart(name),own=Blanks(text,first)-first; List<SourceEdit> result=[]; int at=line;
        while(at<text.Length)
        {
            at+=page.Is(at,"\r\n")?2:1;
            int stop=text.AsSpan(at).IndexOfAny('\r','\n') is var length&&length<0?text.Length:at+length,start=AllBlanks(text,at);
            page.Scan.Charge(stop-at);
            if(start<stop)
            {
                if(start-at<=own) break;
                result.Add(new(start,stop,Mark));
            }
            at=stop;
        }
        string value=string.Join(' ',result.Select(edit=>text[edit.Start..edit.End]));
        return value.Length>0&&!Label(value)&&!Placeholder(value,Plain)?result:[];
    }

    // ---- Pairs ---------------------------------------------------------------------------------------------------------------
    private static (int Start,int End)? Inside(List<(int Start,int End)> spans,int at)
    {
        int low=0,high=spans.Count;
        while(low<high) { int middle=(low+high)/2; if(spans[middle].Start<=at) low=middle+1; else high=middle; }
        return low>0&&at<spans[low-1].End?spans[low-1]:null;
    }
    private static void Pairs(Page page,List<SourceEdit> found)
    {
        string text=page.Text; int done=0;
        for(int at=text.AsSpan().IndexOfAny('=',':','!');at>=0;)
        {
            int size=SeparatorAt(text,at),value=at+Math.Max(size,1);
            if(size>0&&at>=done&&PairAt(page,at,value,found,ref done) is { Count: >0 } hit)
            {
                found.AddRange(hit);
                foreach(var edit in hit) done=Math.Max(done,edit.End);
            }
            if(value>=text.Length) return;
            int step=text.AsSpan(value).IndexOfAny('=',':','!');
            at=step<0?-1:value+step;
        }
    }
    /// <summary>password: String = "x": the name before the ':' whose type stands before the '=' at at, or null. name: where the word
    /// before the '=' starts.</summary>
    private static Kind? TypedName(Page page,int name,int at)
    {
        string text=page.Text;
        int from=Math.Max(page.LineStart(name),name-200),colon=at-1;
        while(colon>=from&&text[colon] is not (':' or '=' or '"' or '\'')) colon--;
        if(colon<=from||text[colon]!=':'||colon==at-1||at-Blanks(text,colon+1,int.MaxValue)>60) return null;
        int end=colon; while(end>from&&Blank(text[end-1])) end--;
        if(end>from&&text[end-1]=='?') end--;
        int start=end; while(start>from&&end-start<128&&(WordChar(text[start-1])||text[start-1] is '.' or '-')) start--;
        while(start<end&&!(Letter(text[start])||text[start]=='_')) start++;
        return start<end?page.Scan.KindOf(text[start..end]):null;
    }
    /// <summary>The pair whose separator is text[at..value]: its edits. done: how far the text needs no second look.</summary>
    private static List<SourceEdit>? PairAt(Page page,int at,int value,List<SourceEdit> found,ref int done)
    {
        string text=page.Text; var scan=page.Scan;
        char first=text[at],previous=at>0?text[at-1]:'\0'; int size=value-at;
        bool colon=first==':'&&size==1,equal=first=='='&&size==1,arrow=first=='='&&size==2&&text[at+1]=='>',compare=first=='!'||first=='='&&size>1&&!arrow;
        if(previous=='`'&&!colon) return null;
        if(colon&&(page.Is(value,"//")||page.At(value)==':'||previous==':')) return null;
        if(equal&&(page.At(value)=='~'&&(value+1>=text.Length||text[value+1] is ' ' or '\t' or '/' or '"' or '\'')||at>0&&"<>~+*/|^:-".Contains(previous))) return null;
        int nameEnd=at; while(nameEnd>0&&at-nameEnd<128&&Blank(text[nameEnd-1])) nameEnd--;
        int gap=at-nameEnd;
        for(int stars=0;stars<3&&nameEnd>0&&text[nameEnd-1]=='*';stars++) nameEnd--;                              // **password**: x
        // "name", x["name"] and [name] =>
        char quote; char bracket='\0';
        if(page.Before(nameEnd,']')&&QuoteBefore(text,nameEnd-1) is '"' or '\'') { quote=text[nameEnd-2]; nameEnd-=2; bracket='"'; }
        else if(page.Before(nameEnd,']')&&arrow) { quote='\0'; nameEnd--; bracket='['; }
        else { quote=QuoteBefore(text,nameEnd); if(quote!='\0') nameEnd--; }
        int name=nameEnd;
        while(name>0&&nameEnd-name<128&&(bracket=='\0'?NameChar(text[name-1]):Alnum(text[name-1])||text[name-1] is '_' or '.' or '-')) name--;
        if(name==nameEnd&&!equal) return null;                                                                   // password: List<str> = "x"
        string word=text[name..nameEnd];
        if(word.LastIndexOf('[') is var open&&open>=0&&word.IndexOf(']',open)<0) { name+=open+1; word=text[name..nameEnd]; }   // map[password:x
        var kind=scan.KindOf(word); int start=name;
        if(name>1&&text[name-1]==' '&&word.Length<=LongestTwoWords+1)
        {
            // API key: x
            int left=name-1; while(left>0&&name-1-left<12&&Letter(text[left-1])) left--;
            if(name-1-left>=2&&(left==0||!WordChar(text[left-1])))
            {
                string earlier=text[left..(name-1)],lower=Lower(earlier),two=PrivacyCatalog.Normalize(earlier+word);
                if(TwoWords.Contains(two)||two[^1]=='s'&&TwoWords.Contains(two[..^1])) { start=left; kind=scan.KindOf(earlier+"_"+word); }
                else if(kind.Class==NameClass.Pin&&PinOwner.Contains(lower)) kind=new(NameClass.Pin,"pin",false,false,true,word);
                else if(kind.Last=="key"&&(NotKey.Contains(lower)||lower=="public")) kind=new(NameClass.Ambiguous,"key",false,false,true,word);
                else if(kind.Class==NameClass.Secret&&NotToken.Contains(lower)) kind=new(NameClass.Ambiguous,kind.Last,false,false,false,word);
            }
        }
        if(quote!='\0'&&!page.Before(start,quote)&&!page.Before(name,quote)) return null;
        bool typed=false;
        if(equal&&quote=='\0'&&kind.Class is NameClass.None or NameClass.Ambiguous&&TypedName(page,name,at) is { Class: NameClass.Clear or NameClass.Pin } declared) { kind=declared; typed=true; }
        if(kind.Class==NameClass.None) return null;
        if(colon&&quote!='\0'&&gap>0)
        {
            int line=page.LineStart(start); scan.Charge((start-line)/16);
            if(text.AsSpan(line,start-line).Contains('?')) return null;                                             // a ? "SECRET_KEY" : "API_KEY"
        }
        if(colon&&quote=='\0'&&start>0&&text[start-1]==':'&&value<text.Length&&!Blank(text[value])) return null;   // user:password:generate
        int quoted=start-(quote=='\0'?0:1);
        if(kind.Last=="pass"&&kind.Class==NameClass.Ambiguous||kind.Class==NameClass.Pin)
            if(UserPrecedes(text,quoted)||kind.Class==NameClass.Pin&&PasswordPrecedes(text,quoted)) kind=kind.WithUser();
        bool dash=colon&&start>1&&text[start-1]=='/'&&Blank(text[start-2]);                                       // /password:x
        if(dash&&kind.Last=="pass") kind=new(NameClass.Clear,"pass",false,false,true,word);
        int v=value; bool joined=false;
        while(v<text.Length&&v-value<3&&text[v] is '*' or '_') v++;                                                // **Password:** x
        v=v>value&&v<text.Length&&Blank(text[v])?Blanks(text,v):Blanks(text,value);
        if(page.At(v)=='\\'&&page.At(v+1) is '\r' or '\n') { joined=v==value; v=Blanks(text,v+(page.Is(v+1,"\r\n")?3:2)); }
        if((colon||arrow)&&page.At(v) is '!' or '&' or 's')
        {
            var tag=ValueTag.Match(text,v,Math.Min(256,text.Length-v));                                           // !!str x, &anchor x, string(9) "x"
            if(tag.Success) v+=tag.Length;
        }
        var url=Inside(page.Urls,value)??Inside(page.Places,value);
        int end=page.LineEnd(v); bool tight=(equal||dash)&&(v==value||joined)&&gap==0;
        if(url is {} address) end=Math.Min(end,address.End);
        char outer=quote!='\0'?'\0':page.OpenQuote(start);
        string valueQuote="";
        if(url==null)
        {
            int k=v;
            if(page.At(k) is 'b' or 'f' or 'r' or 'u' or 'B' or 'F' or 'R' or 'U' or 'L') { k++; if(page.At(k) is 'b' or 'f' or 'r' or 'u' or 'B' or 'F' or 'R' or 'U' or 'L') k++; }
            else if(page.At(k) is '@' or '$') { k++; if(page.At(k) is '@' or '$') k++; }
            if(page.At(k) is '"' or '\'') { v=k; }
            valueQuote=QuoteAt(text,v);
        }
        // It closes the text the name stands in.
        if(valueQuote.Length==1&&valueQuote[0]==outer&&(v+1>=text.Length||" \t\r\n),;]}.:+>|".Contains(text[v+1]))) return null;
        if(page.Is(v,Mark))
        {
            int stop=WordEnd(scan,text,v,end);
            if(stop>v+Mark.Length&&Alnum(text[v+Mark.Length])) found.Add(new(v,stop,Mark));                        // text right after a marker is a rest of the value
            done=Math.Max(done,v+Mark.Length);
            return null;
        }
        if(valueQuote.Length==0&&page.At(v)=='<'&&(Letter(page.At(v+1))||page.At(v+1) is '/' or '!' or '%'))
        {
            int close=v<end?text.IndexOf('>',v,end-v):-1; scan.Charge((end-v)/16);
            if(close<0||kind.Class!=NameClass.Clear) return null;
            string inner=text[(v+1)..close];
            if(inner.Contains(' ')||!Mixed(inner)||scan.KindOf(inner).Class!=NameClass.None) return null;          // a tag or <your key>
        }
        if(valueQuote.Length>0) return Quoted(page,v,valueQuote,kind,ref done);
        if(compare||typed) return typed?Statement(page,v,end,kind):null;
        if(kind.Class==NameClass.Authorization)
        {
            if(url!=null) return null;
            int close=outer=='\0'?-1:CloseOf(scan,text,outer.ToString(),v,end);
            int lineStart=page.LineStart(start); var line=text.AsSpan(lineStart,start-lineStart).Trim(" \t");
            bool header=outer!='\0'||line is "" or ">" or "<" or "-" or "--header" or "-H"||line.Trim("*`\"'- ").Length==0;
            int near=Math.Max(0,start-24);
            var hit=Authorization(scan,text,v,close>=0?close:end,false,tight,header,CurlHeader.Match(text,near,start-near).Success);
            return quote=='\0'?hit:hit.ConvertAll(edit=>edit with { Replacement=quote+edit.Replacement+quote });
        }
        if(kind.Class==NameClass.Cookie)
        {
            if(tight||url!=null)
            {
                int stop=WordEnd(scan,text,v,end);
                if(url!=null&&v<end) { int cut=text.AsSpan(v,end-v).IndexOfAny('&','#',';'); if(cut>=0) stop=Math.Min(stop,v+cut); }
                if(stop<=v) return null;
                scan.Charge(8*(stop-v));
                string held=text[v..stop];
                return held.TrimEnd('=').Contains('=')||Weak(held,true)?Cookie(scan,text,v,stop):null;
            }
            if(v<end)
            {
                int close=outer=='\0'?-1:CloseOf(scan,text,outer.ToString(),v,end);
                return Cookie(scan,text,v,close>=0?close:end);
            }
            int below=end; while(below<text.Length&&Space(text[below])) below++;
            return below<text.Length?Cookie(scan,text,below,page.LineEnd(below)):null;
        }
        var bare=Bare(page,start,nameEnd,kind,word,colon?':':equal?'=':arrow?'>':'\0',v,end,tight,url,outer,quote,dash,bracket);
        return bare.Count>0||url!=null||kind.Class!=NameClass.Clear?bare:Statement(page,v,page.LineEnd(v),kind);
    }
    private static List<SourceEdit>? Quoted(Page page,int v,string quote,Kind kind,ref int done)
    {
        string text=page.Text; var scan=page.Scan;
        int start=v+quote.Length,end=CloseOf(scan,text,quote,start,text.Length);
        if(end<0) end=WordEnd(scan,text,start,page.LineEnd(v));
        if(end<=start) return null;
        string value=text[start..end]; int after=end+quote.Length;
        scan.Charge(8*value.Length);
        if(value==Mark) { done=end; return null; }
        if(value.StartsWith(Mark,StringComparison.Ordinal)&&Alnum(value[Mark.Length])) return [new(start,end,Mark)];
        if(kind.Class==NameClass.Authorization) return Authorization(scan,text,start,end,true,false,true);
        if(kind.Class==NameClass.Cookie) return Cookie(scan,text,start,end);
        if(!InQuotes(value,kind)) return kind.Class is NameClass.Clear or NameClass.Pin?Statement(page,v,page.LineEnd(end),kind):null;
        List<SourceEdit> hit;
        if(kind.Class==NameClass.Clear&&page.Is(end,quote)&&(Alnum(page.At(after))||page.At(after) is '"' or '\'' or '\\'))
        {
            // 'a'b, 'a''b'
            after=Math.Max(after,WordEnd(scan,text,after,page.LineEnd(after)));
            int stop=after; while(stop<text.Length&&!Space(text[stop])&&text[stop] is not (',' or ';' or ')' or ']' or '}')) stop++;
            hit=[new(start,stop,Mark+quote)]; after=stop;
        }
        else hit=[new(start,end,Mark)];
        // "a" + "b"
        int next=after; while(page.At(next) is ' ' or '+' or '.') next++;
        if(page.At(next) is '"' or '\'')
        {
            int close=text.AsSpan(next+1).IndexOfAny("\"'\r\n");
            if(close>=0)
            {
                var more=JoinedString.Match(text,after,next+close+2-after);
                if(more.Success&&more.ValueSpan.Contains('+')&&text.AsSpan(after,more.Index-after).Trim(" +").Length==0) hit.Add(new(more.Groups[2].Index,more.Groups[2].Index+more.Groups[2].Length,Mark));
            }
        }
        return hit;
    }
    /// <summary>The value has no quotes: one word, or in a settings line what belongs to it.</summary>
    private static List<SourceEdit> Bare(Page page,int name,int nameEnd,Kind kind,string word,char separator,int start,int line,bool tight,(int Start,int End)? url,char outer,char quote,bool dash,char bracket)
    {
        string text=page.Text; var scan=page.Scan;
        if(outer!='\0'&&CloseOf(scan,text,outer.ToString(),start,line) is var close&&close>=0) line=close;
        int end;
        if(url is {} address)
        {
            // In the path a value ends at the next '/', after the first '?' or '#' it does not.
            end=start; bool tail=page.PathEnd(address)<start;
            while(end<line&&text[end] is not ('&' or '#' or ';' or '?')&&(tail||text[end]!='/')) end++;
            scan.Charge(end-start);
        }
        else end=WordEnd(scan,text,start,line);
        if(end-start>2048)
        {
            if(page.LongEnd==end&&page.LongClass==kind.Class) return [];
            page.LongEnd=end; page.LongClass=kind.Class;
        }
        // How a value looks is decided on its first 2,048 characters; it is always hidden to its end.
        string value=end>start?text[start..Math.Min(end,start+2048)]:"",mark=quote!='\0'&&separator==':'&&bracket=='\0'?quote+Mark+quote:Mark;
        List<SourceEdit> Hide(int from,int to)=>[new(from,to,mark)];
        bool clear=kind.Class==NameClass.Clear,secret=kind.Class==NameClass.Secret;
        if(value.Length==0) return clear&&separator is ':' or '='&&url==null&&outer=='\0'&&Blanks(text,start)>=page.LineEnd(start)?NextLines(page,page.LineEnd(start),kind):[];
        if(clear&&separator==':'&&value is "|" or ">" or "|-" or ">-" or "|+" or ">+") return Block(page,page.LineEnd(start),name);
        bool listed=page.Before(name,';');
        if(value[0] is '[' or '(' or '{'&&(clear||secret)&&(url==null||listed))
        {
            if(listed&&value[0]=='{'&&tight&&clear&&text.IndexOf('}',start,line-start) is var brace&&brace>=0)      // Pwd={a;b}
            {
                string inner=text[(start+1)..brace];
                return scan.KindOf(inner).Class==NameClass.None&&!Plain.Contains(Lower(inner))?Hide(start,brace+1):[];
            }
            if(value[0]!='{'||!Template(value))
            {
                var hit=Bracket(page,start,kind,separator==':'&&quote!='\0'?quote.ToString():"",tight);
                if(hit.Count>0||!Framed.IsMatch(value.TrimEnd(Punctuation))) return hit;
            }
        }
        string raw=url==null?value:PrivacyText.Unquote(value);
        bool settings=tight&&url==null&&page.At(end)!=','&&(kind.Upper||!SameName(raw,word))&&SettingsLine(page,name);
        bool code(string held)=>Reference(held,text,start,line,word);
        if(kind.Class==NameClass.Pin)
        {
            bool fraction=page.At(end) is '.' or ',' or '/'&&Digit(page.At(end+1));
            return PinValue(raw,kind)&&!fraction||AmbiguousValue(raw,kind)?Hide(start,end-(raw[^1] is '.' or '!' or '?'?1:0)):[];
        }
        int lineStart=page.LineStart(name); var before=text.AsSpan(lineStart,name-lineStart).Trim(" \t");
        if((clear||secret)&&!tight&&(word.StartsWith("X-",StringComparison.Ordinal)||word.StartsWith("x-",StringComparison.Ordinal))&&(outer!='\0'||before is "" or ">" or "<" or "-")&&Blanks(text,end)>=line)
            return Placeholder(raw,Plain)||code(raw)||AllDigits(raw)?[]:Hide(start,end);                             // a header line with one word
        if(secret&&!(settings&&kind.Upper&&(kind.Owner||kind.Last=="secret"||Mixed(raw))))
        {
            if(Placeholder(raw,Plain)||code(raw)||raw.StartsWith('$')) return [];
            if(tight) return Weak(raw,true)?Hide(start,end):[];
            if(kind.Last=="auth"&&!raw.StartsWith(':')&&raw.Count(static c=>c==':')==1) return [];
            return Weak(raw)&&(Closed(text,end)||Token(raw))?Hide(start,end):[];
        }
        if(kind.Class==NameClass.Ambiguous&&!(settings&&kind.Upper&&kind.Last=="credential"))
            return AmbiguousValue(raw,kind)||tight&&kind.Last=="pass"&&Weak(raw,true)
                ||url!=null&&!kind.Owner&&kind.Last is "session" or "key" or "pass" or "signature" or "sessionid" or "cookie"&&!AllDigits(raw)&&Weak(raw,true)?Hide(start,end):[];
        // Clear names, and an upper-case NAME_TOKEN=value in a settings line.
        if(raw.Length==0) return [];
        if(text[start]=='$'&&ShellDefault.Match(text,start,line-start) is { Success: true } shell)
        {
            string given=shell.Groups[1].Value;                                                                      // ${NAME:-value}
            if(!Plain.Contains(Lower(given))&&given[0] is not ('?' or '+' or '$')&&!FilePlace(given)) return Hide(start,start+shell.Length);
        }
        if(kind.Last is "key" or "apikey" or "token"&&KeyDummy.Contains(Lower(raw))) return [];
        string number=raw.TrimEnd(Punctuation);
        if(number.Length<raw.Length&&end-start==value.Length&&AllDigits(number)) { end-=value.Length-number.Length; raw=number; }
        if(kind.Last=="pwd"&&Folder(raw)&&!(listed||UserPrecedes(text,name))) return [];
        bool digits=AllDigits(raw);
        if(!digits&&DateLike(raw)||kind.Last!="pwd"&&FilePlace(raw)) return [];
        if(digits)
        {
            bool closed=Closed(text,end);
            if(kind.Plural||raw.Length<4||kind.Last=="pass"&&PassNumber(raw)||raw.Length==4&&kind.Name.Length>0&&separator==':'&&!closed&&kind.Last!="passcode") return [];
            return tight||closed||kind.Last=="passcode"?Hide(start,end):[];
        }
        if(settings)
        {
            int dotted=DottedEnd(text,start,line,false); char after=page.At(dotted),then=page.At(dotted+1);
            if(dotted>start&&dotted+1<line&&(after=='('&&(Letter(then)||then is '"' or '\'' or ')')||after=='['&&then is '"' or '\'')) return [];
            if(!kind.Upper&&raw.IndexOf('.') is var dot&&dot>0&&Roots.Contains(raw[..dot])&&DottedEnd(raw,0,raw.Length,false)==raw.Length) return [];
        }
        else if(code(raw)||(Letter(raw[0])||raw[0]=='_')&&raw.All(static c=>Letter(c)||c is '_' or '.')&&page.OpenBracket(name)=='('&&!UserPrecedes(text,name)) return [];
        bool semicolon=before.Length>0&&before[^1]==';';
        if(settings&&outer=='\0'&&(semicolon||before is "" or "export" or "set" or "-"))
        {
            // The value of a settings line may hold blanks.
            int far=SettingEnd(page,start,end,line,kind.Upper);
            if(far>end) return semicolon||!Label(text[start..far])?Hide(start,far):[];
            string all=text[start..Math.Max(line,start)]; scan.Charge(4*all.Length);
            if((Sentence.Contains(Lower(raw).Trim('.',','))&&end<line&&text.AsSpan(end,line-end).Trim().Length>0||Label(all))&&!Mixed(raw)) return [];
            if(kind.Upper) { end=Math.Max(UpperEnd(page,start,line),end); raw=text[start..end]; }
        }
        if(raw[0] is '(' or '[' or '{'&&!Framed.IsMatch(raw.TrimEnd(Punctuation))) return [];
        if(tight)
        {
            if(page.Before(name,'-')&&CapitalWord.IsMatch(raw)) return [];                                         // --password=PASS
            if(Placeholder(raw,settings&&kind.Upper?Fixed:Plain)||raw is "0" or "1") return [];
            return !settings&&NamesASecret(raw)?[]:Hide(start,end);
        }
        if(Placeholder(raw,Plain)||raw.StartsWith("http://",StringComparison.Ordinal)||raw.StartsWith("https://",StringComparison.Ordinal)||raw.StartsWith("--",StringComparison.Ordinal)||raw[0]=='!') return [];
        if(raw.Length==4&&kind.Last=="password"&&raw.All(Low)&&FourLetters.Match(text,start,Math.Min(21,text.Length-start)) is { Success: true } four&&LowerWords(four.Value)) return Hide(start,start+four.Length);
        bool follows=!Closed(text,end);
        if(Mixed(raw)&&!NamesASecret(raw)&&!(separator==':'&&Standard.IsMatch(raw)))
        {
            if(!follows) return !kind.Plural||Token(raw)||Blanks(text,end)>=line?Hide(start,end):[];
            return Token(raw)||!kind.Plural&&Low(raw[0])&&(Digit(raw[^1])||Special(raw[^1]))&&raw.Any(Digit)?Hide(start,end):[];
        }
        string bare=raw.TrimEnd(Punctuation);
        if(!LowerWords(bare)) return [];
        if(raw.Length>=24) return Hide(start,end);
        if(bare.Length<=3) return [];
        if(separator is ':' or '='&&outer=='\0')
        {
            int stop=line; while(stop>start&&Blank(text[stop-1])) stop--;
            if(stop-start<=4096&&LowerWords(text[start..stop])&&SettingsBlock(page,name,line,separator)) return Hide(start,stop);
        }
        if((!follows||raw[^1] is '.' or ',' or ';')&&UserPrecedes(text,name)&&page.OpenBracket(name)!='(') return Hide(start,end);
        if(separator==':'&&start==nameEnd+(quote=='\0'?0:1)+1&&TightDump(page,name,end)||bracket=='['||separator=='>'&&page.Before(name,':')||dash) return Hide(start,end);
        return [];
    }

    // ---- Command lines ---------------------------------------------------------------------------------------------------------
    private static readonly Regex CommandLine=Rx(@"\A[ \t]*(?:[$>#%] )?(?:(?:sudo|env|time|nohup)[ \t]+)*(?:[A-Z_][A-Z0-9_]*=[^ \t]*[ \t]+)*[a-z./~][A-Za-z0-9_./~+-]*(?:[ \t]|\z)"), CapitalValue=Whole("[A-Z][A-Z_]*");
    private static bool CommandBefore(Page page,int at)
    {
        string text=page.Text; int start=page.LineStart(at); char quote=page.OpenQuote(at);
        if(quote!='\0'&&at>start) start=Math.Max(start,text.LastIndexOf(quote,at-1,at-start)+1);
        page.Scan.Charge(at-start);
        if(!CommandLine.Match(text,start,at-start).Success) return false;
        foreach(string word in Words(text[start..at]))
            if(FlagWords.Contains(Lower(word).Trim('.',',',':'))&&word is not ("run" or "add" or "pass" or "in" or "a" or "at" or "e")) return false;
        return true;
    }
    /// <summary>--name value and -name value.</summary>
    private static void Flags(Page page,List<SourceEdit> found)
    {
        string text=page.Text; var scan=page.Scan;
        for(int at=text.IndexOf('-');at>=0;)
        {
            int next=at+1;
            if(at==0||text[at-1] is ' ' or '\t' or '\r' or '\n' or '\v' or '\f' or '"' or '\'' or '`' or '(' or '[')
            {
                int name=at+(page.At(at+1)=='-'?2:1),end=name;
                if(Letter(page.At(name))) { while(end<text.Length&&end-name<128&&(WordChar(text[end])||text[end] is '.' or '-')) end++; }
                int value=AllBlanks(text,end);
                if(end>name&&value>end)
                {
                    if(page.At(value)=='\\'&&(page.At(value+1)=='\n'||page.Is(value+1,"\r\n"))) value=AllBlanks(text,value+(text[value+1]=='\n'?2:3));
                    if(value<text.Length&&!LineBreak(text[value]))
                    {
                        next=value;
                        var kind=scan.KindOf(text[name..end]);
                        if(kind.Class is not (NameClass.None or NameClass.Authorization)&&(name-at==2||kind.ClearOrSecret&&end-name>3)) Flag(page,at,value,kind,text[name..end],found);
                    }
                }
            }
            at=next<text.Length?text.IndexOf('-',next):-1;
        }
    }
    private static void Flag(Page page,int at,int start,Kind kind,string name,List<SourceEdit> found)
    {
        string text=page.Text; var scan=page.Scan;
        if(text[start] is '-' or '\\') return;
        string quote=QuoteAt(text,start); int line=page.LineEnd(start),end;
        if(quote.Length>0)
        {
            if(quote.Length==1&&quote[0]==page.OpenQuote(at)) return;
            start+=quote.Length; end=CloseOf(scan,text,quote,start,line); if(end<0) end=line;
        }
        else end=WordEnd(scan,text,start,line);
        if(end<=start||page.At(start) is '-' or '\\') return;
        scan.Charge(8*(end-start));
        string value=text[start..end];
        if(value==Mark) return;
        bool hide;
        if(kind.Class==NameClass.Cookie) { found.AddRange(Cookie(scan,text,start,end)); return; }
        if(kind.Class==NameClass.Pin) hide=PinValue(value,kind)||AmbiguousValue(value,kind);
        else if(kind.Class==NameClass.Ambiguous) hide=AmbiguousValue(value,kind);
        else if(quote.Length>0) hide=InQuotes(value,kind);
        else if(Placeholder(value,Plain,FlagWords)||CapitalValue.IsMatch(value.TrimEnd('.',',',';',']'))||Reference(value,text,start,line,name)||FilePlace(value)||NamesASecret(value)||DateLike(value)) hide=false;
        else if(kind.Class==NameClass.Secret) hide=Weak(value,true);
        else hide=Mixed(value)||value.Length>3&&(AllDigits(value)||LowerWords(value)&&CommandBefore(page,at)&&!AfterWords.Contains(Lower(FirstWord(text,end,line)).Trim('.',',')));
        if(hide) found.Add(new(start,end,Mark));
    }
    private static string FirstWord(string text,int at,int end)
    {
        while(at<end&&PrivacyText.Space(text[at])) at++;
        int stop=at; while(stop<end&&!PrivacyText.Space(text[stop])) stop++;
        return stop>at?text[at..stop]:"";
    }

    // ---- Other forms -----------------------------------------------------------------------------------------------------------
    /// <summary>"text" or 'text' of least to most characters at at: the text, and where it ends (after the quote).</summary>
    private static bool Argument(string text,int at,int least,int most,out int start,out int end)
    {
        start=end=0;
        if(at>=text.Length||text[at] is not ('"' or '\'')) return false;
        char quote=text[at]; start=at+1; end=start;
        while(end<text.Length&&text[end] is not ('"' or '\'' or '\r' or '\n')&&end-start<=most) end++;
        return end<text.Length&&text[end]==quote&&end-start>=least&&end-start<=most;
    }
    private static bool EndsAt(string text,int end,string value)=>StartsAt(text,end-value.Length,value);
    private static readonly string[] SetterWords=["etHeader","etRequestHeader"], AnySetter=["setenv","putenv","define","setdefault","getenv"], MethodSetter=[".header",".Header",".Add",".get",".set",".put",".append",".fetch"];
    private static bool Setter(string text,int open)
    {
        foreach(string word in SetterWords) if(EndsAt(text,open,word)&&open>word.Length&&text[open-word.Length-1] is 's' or 'S') return true;
        if(EndsAt(text,open,"addHeader")||EndsAt(text,open,"AddHeader")) return true;
        foreach(string word in AnySetter) if(EndsAt(text,open,word)) return true;
        foreach(string word in MethodSetter) if(EndsAt(text,open,word)) return true;
        return false;
    }
    /// <summary>["password", "x"] and ("password", "x").</summary>
    private static IEnumerable<(string Name,int Start,int End)> TwoItems(string text)
    {
        for(int at=text.AsSpan().IndexOfAny('[','(');at>=0;at=text.AsSpan(at+1).IndexOfAny('[','(') is var step&&step<0?-1:at+1+step)
        {
            if(at>0&&WordChar(text[at-1])) continue;
            if(!Argument(text,AllBlanks(text,at+1),2,128,out int name,out int nameEnd)) continue;
            int comma=AllBlanks(text,nameEnd+1);
            if(comma>=text.Length||text[comma]!=','||!Argument(text,AllBlanks(text,comma+1),1,int.MaxValue-1,out int start,out int end)) continue;
            int close=AllBlanks(text,end+1);
            if(close<text.Length&&text[close] is ']' or ')') yield return (text[name..nameEnd],start,end);
        }
    }
    /// <summary>"--password", "x" in a list of arguments.</summary>
    private static IEnumerable<(string Name,int Start,int End)> FlagItems(string text)
    {
        for(int at=text.IndexOf('-');at>=0;at=text.IndexOf('-',at+1))
        {
            if(at==0||text[at-1] is not ('"' or '\'')) continue;
            int name=at+1; if(name<text.Length&&text[name]=='-') name++;
            int end=name; while(end<text.Length&&end-name<=128&&(WordChar(text[end])||text[end] is '.' or '-')) end++;
            if(end-name is < 2 or > 128||!Letter(text[name])||end>=text.Length||text[end]!=text[at-1]) continue;
            int comma=AllBlanks(text,end+1);
            if(comma>=text.Length||text[comma]!=',') continue;
            if(Argument(text,JsonBlanks(text,comma+1),1,int.MaxValue-1,out int start,out int stop)&&text[start]!='-') yield return (text[name..end],start,stop);
        }
    }
    /// <summary>name="DB_PASSWORD" value="x" and its spellings in JSON and code.</summary>
    private static IEnumerable<(string Name,int Start,int End)> NamesAndValues(string text)
    {
        if(!text.Contains("value",StringComparison.Ordinal)) yield break;
        foreach(string word in NameOrKey)
            for(int at=text.IndexOf(word,StringComparison.Ordinal);at>=0;at=text.IndexOf(word,at+1,StringComparison.Ordinal))
            {
                if(at>0&&KeyChar(text[at-1])) continue;
                if(Assigned(text,at+word.Length,2,128) is not {} name) continue;
                int next=name.End+1; while(next<text.Length&&text[next] is ' ' or '\t' or '\r' or '\n' or ',' or ';') next++;
                if(next<text.Length&&text[next] is '"' or '\'') next++;
                if(StartsAt(text,next,"value")&&Assigned(text,next+5,1,int.MaxValue-1) is {} value) yield return (text[name.Start..name.End],value.Start,value.End);
            }
    }
    private static readonly string[] NameOrKey=["name","key"];
    /// <summary>What two neighbours in a whole JSON text say together: {"name": "DB_PASSWORD", "value": "x"}, ["--password", "x"] and
    /// ["password", "x"].</summary>
    internal static void MemberPairs(Scan scan,string text,List<SourceEdit> edits)
    {
        foreach(var (name,start,end) in NamesAndValues(text))
        {
            var kind=scan.KindOf(name); string value=text[start..end];
            if(kind.Class switch {
                NameClass.Authorization=>Authorization(scan,value,0,value.Length,true,false,true).Count>0,
                NameClass.Cookie=>Cookie(scan,value,0,value.Length).Count>0,
                NameClass.None or NameClass.Ambiguous=>false,
                _=>value!=Mark&&InQuotes(value,kind) }) edits.Add(new(start,end,Mark));
        }
        foreach(var (name,start,end) in FlagItems(text)) Item(name,start,end,true);
        foreach(var (name,start,end) in TwoItems(text)) Item(name,start,end,false);
        void Item(string name,int start,int end,bool any)
        {
            var kind=scan.KindOf(name);
            if(!kind.ClearOrSecret&&kind.Class!=NameClass.Pin) return;
            string value=text[start..end];
            if((any||Mixed(value))&&InQuotes(value,kind)) edits.Add(new(start,end,Mark));
        }
    }
    private static readonly Regex UserMemberName=Rx("\"(?:user|user_?name|login|e-?mail|uid|usr|user_?id)\"[ \t\r\n]*:[ \t\r\n]*\"[^\" ]+\"",true);
    /// <summary>A user name stands at the start of the same object: a pass next to it is a password.</summary>
    internal static bool UserMember(string text,JsonPart? parent)
    {
        if(parent==null) return false;
        int start=JsonBlanks(text,parent.Start+1);
        return UserMemberName.Match(text,start,Math.Min(400,text.Length-start)).Success;
    }
    /// <summary>text[start..end] opens a private key and never closes it.</summary>
    internal static bool CutPrivateKey(string text,int start,int end)
    {
        for(int at=text.IndexOf("-----BEGIN ",start,end-start,StringComparison.Ordinal);at>=0;at=text.IndexOf("-----BEGIN ",at+1,end-at-1,StringComparison.Ordinal))
        {
            int body=PublishedHeader(text,at,"-----BEGIN ");
            if(body<0||body>end) continue;
            for(int close=text.IndexOf("-----END ",body,end-body,StringComparison.Ordinal);close>=0;close=text.IndexOf("-----END ",close+1,end-close-1,StringComparison.Ordinal))
                if(PublishedHeader(text,close,"-----END ") is var stop&&stop>0&&stop<=end) return false;
            return true;
        }
        return false;
    }
    private static (int Start,int End)? Assigned(string text,int at,int least,int most)
    {
        if(at<text.Length&&text[at] is '"' or '\'') at++;
        at=AllBlanks(text,at);
        if(at>=text.Length||text[at] is not (':' or '=')) return null;
        return Argument(text,AllBlanks(text,at+1),least,most,out int start,out int end)?(start,end):null;
    }
    private static readonly Regex
        YamlValue=Rx(@"\A(?:name|key):[ \t]*[""']?([A-Za-z_][A-Za-z0-9_.-]{1,127})[""']?[ \t]*\r?\n[ \t]*value:[ \t]*[""']?([^""'\r\n]+)"),
        EntryName=Rx(@"\A<[A-Za-z][A-Za-z0-9_:-]*[ \t][^<>]*?(?:name|key)=([""'])([^""'<>\r\n]{2,128})\1"),
        UserTag=Rx(@"<(?:user|username|login)>[^<>]+</[a-z]+>[ \t\r\n]*$",true),
        Netrc=Rx(@"(?:^|\n)[ \t]*(?:machine[ \t]+[^ \t\r\n]+|default)[ \t\r\n]+login[ \t]+[^ \t\r\n]+[ \t\r\n]+(?:account[ \t]+[^ \t\r\n]+[ \t\r\n]+)?password[ \t]+([^ \t\r\n]+)"),
        SqlPassword=Rx(@"(?:IDENTIFIED BY|(?<=[ \n])PASSWORD|(?<=^)PASSWORD)[ \t]+'([^'\r\n]+)'"),
        Define=Rx(@"#define[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]+""([^""\r\n]+)"""),
        PassArgument=Rx(@"-pass(?:in|out)[ \t]+pass:([^ \t\r\n""']+)"),
        CurlUser=Rx(@"\Acurl(?=[ \t])[^\r\n]*?[ \t](?:-u|--user)[ \t]+[""']?[^ \t\r\n:""'$]+:([^ \t\r\n""']+)"),
        QuotedPassword=Rx("(?:password|passwd)[ ]'([^' \r\n]+)'(?=[ ])"), NumberWithUnit=Whole("[0-9]+[a-z]+");
    private static readonly string[] OtherLanguages=["passwort","kennwort","mot de passe","contrase\u00f1a","contrasena","senha","wachtwoord","has\u0142o","heslo","\u043f\u0430\u0440\u043e\u043b\u044c","\u5bc6\u7801","\u30d1\u30b9\u30ef\u30fc\u30c9"],
        SpokenNames=["password","passwd","passphrase","api key","access token","secret key"];

    /// <summary>A field of a form body, its name at at: name="x"; more, header lines, an empty line, the value and a line that begins
    /// with "--".</summary>
    private static bool FormField(Page page,int at,out int nameEnd,out int start,out int end)
    {
        string text=page.Text; start=end=0;
        nameEnd=at; while(nameEnd<text.Length&&nameEnd-at<=128&&text[nameEnd]!='"'&&!LineBreak(text[nameEnd])) nameEnd++;
        if(nameEnd-at is < 2 or > 128||page.At(nameEnd)!='"') return false;
        int Break(int k)=>page.At(k)=='\n'?1:page.Is(k,"\r\n")?2:0;
        int line=nameEnd+1; if(page.At(line)==';') line=page.LineEnd(line);
        while(Break(line) is var one&&one>0)
        {
            int next=line+one,colon=next;
            if(Break(next) is var two&&two>0)
            {
                start=next+two; end=start; while(end<text.Length&&!LineBreak(text[end])) end++;
                return end>start&&Break(end) is var last&&last>0&&page.Is(end+last,"--");
            }
            while(Letter(page.At(colon))||page.At(colon)=='-') colon++;
            if(colon==next||page.At(colon)!=':') return false;
            line=colon; while(line<text.Length&&!LineBreak(text[line])) line++;
            page.Scan.Charge(2*(line-next));
        }
        return false;
    }
    private static void OtherForms(Page page,List<SourceEdit> found)
    {
        string text=page.Text; var scan=page.Scan;
        void Pair(string name,int start,int end)
        {
            if(end<=start) return;
            scan.Charge(8*(end-start));
            var kind=scan.KindOf(name);
            if(kind.Class==NameClass.Authorization) found.AddRange(Authorization(scan,text,start,end,true,false,true));
            else if(kind.Class==NameClass.Cookie) found.AddRange(Cookie(scan,text,start,end));
            else if(kind.Class!=NameClass.None&&!(end-start==Mark.Length&&page.Is(start,Mark))&&InQuotes(text[start..end],kind)) found.Add(new(start,end,Mark));
        }
        void Value(Group group) { if(group.Success&&group.Value!=Mark&&InQuotes(group.Value,Password)) found.Add(new(group.Index,group.Index+group.Length,Mark)); }
        bool quotes=text.AsSpan().IndexOfAny('"','\'')>=0;
        if(quotes)
        {
            for(int at=text.IndexOf('(');at>=0;at=text.IndexOf('(',at+1))
            {
                int first=AllBlanks(text,at+1);
                if(first>=text.Length||text[first] is not ('"' or '\'')) continue;
                if(Setter(text,at))
                {
                    if(Argument(text,first,2,128,out int name,out int nameEnd)&&AllBlanks(text,nameEnd+1) is var comma&&comma<text.Length&&text[comma]==','
                        &&Argument(text,AllBlanks(text,comma+1),1,int.MaxValue-1,out int start,out int end)) Pair(text[name..nameEnd],start,end);
                }
                else if(EndsAt(text,at,"assword")&&at>8&&(EndsAt(text,at,".password")||text[at-8]=='P'&&Low(text[at-9])))
                {
                    if(Argument(text,first,1,int.MaxValue-1,out int start,out int end)&&AllBlanks(text,end+1) is var close&&close<text.Length&&text[close]==')'&&InQuotes(text[start..end],Password)) found.Add(new(start,end,Mark));
                }
                else
                {
                    // auth=("user", "x")
                    int left=at; while(left>0&&Blank(text[left-1])) left--;
                    if(left==0||text[left-1]!='=') continue;
                    left--; while(left>0&&Blank(text[left-1])) left--;
                    if(!EndsAt(text,left,"auth")||left>4&&WordChar(text[left-5])) continue;
                    if(!Argument(text,first,0,int.MaxValue-1,out _,out int user)) continue;
                    int comma=AllBlanks(text,user+1);
                    if(comma<text.Length&&text[comma]==','&&Argument(text,AllBlanks(text,comma+1),1,int.MaxValue-1,out int start,out int end)
                        &&AllBlanks(text,end+1) is var close&&close<text.Length&&text[close]==')'&&InQuotes(text[start..end],Password)) found.Add(new(start,end,Mark));
                }
            }
            foreach(var (name,start,end) in FlagItems(text)) Pair(name,start,end);
            foreach(var (name,start,end) in NamesAndValues(text)) Pair(name,start,end);
            foreach(var (name,start,end) in TwoItems(text)) if(scan.KindOf(name).Class!=NameClass.None&&text[start..end] is var item&&(item.Contains(' ')||Mixed(item))) Pair(name,start,end);
            for(int at=text.IndexOf("name=\"",StringComparison.Ordinal);at>=0;at=text.IndexOf("name=\"",at+1,StringComparison.Ordinal))
                if(FormField(page,at+6,out int nameEnd,out int start,out int end)) Pair(text[(at+6)..nameEnd],start,end);
        }
        if(text.Contains("value:",StringComparison.Ordinal))
            foreach(string word in NameOrKey)
                for(int at=text.IndexOf(word+":",StringComparison.Ordinal);at>=0;at=text.IndexOf(word+":",at+1,StringComparison.Ordinal))
                {
                    int line=at; if(EndsAt(text,line,"- ")) line-=2;
                    while(line>0&&Blank(text[line-1])) line--;
                    if(line>0&&text[line-1]!='\n') continue;
                    var match=YamlValue.Match(text,at,text.Length-at);
                    if(match.Success) Pair(match.Groups[1].Value,match.Groups[2].Index,match.Groups[2].Index+match.Groups[2].Length);
                }
        Tags(page,found,Pair);
        // Passwort: x
        for(int at=text.AsSpan().IndexOfAny(':','=');at>=0;at=text.AsSpan(at+1).IndexOfAny(':','=') is var step&&step<0?-1:at+1+step)
        {
            int end=at; while(end>0&&Blank(text[end-1])) end--;
            if(end<2||text[end-1]<128&&(text[end-1]|32) is not ('t' or 'e' or 'a' or 'd' or 'o')) continue;
            foreach(string word in OtherLanguages)
            {
                int start=end-word.Length;
                if(start<0||start>0&&WordChar(text[start-1])||string.Compare(text,start,word,0,word.Length,StringComparison.OrdinalIgnoreCase)!=0) continue;
                int from=AllBlanks(text,at+1),to=from; while(to<text.Length&&text[to] is >= '!' and <= '~') to++;
                if(to-from<6) break;
                scan.Charge(8*(to-from));
                string value=text[from..to];
                if(Mixed(value)&&Closed(text,to)&&!Standard.IsMatch(value)&&!Reference(value)) found.Add(new(from,to,Mark));
                break;
            }
        }
        if(text.Contains("login",StringComparison.Ordinal)&&text.Contains("password",StringComparison.Ordinal))
            foreach(Match match in Netrc.Matches(text)) found.Add(new(match.Groups[1].Index,match.Groups[1].Index+match.Groups[1].Length,Mark));
        // aws_secret_access_key wJalr..., the token 9f3c...
        for(int at=0,last=0;at<text.Length;)
        {
            if(!(AuthChar(text[at])||text[at]=='.')) { at++; continue; }
            int end=at+1; while(end<text.Length&&(AuthChar(text[end])||text[end]=='.')) end++;
            if(end-at>=16&&at>0&&text[at-1]==' ')
            {
                int name=at-1; while(name>last&&KeyChar(text[name-1])&&at-1-name<=64) name--;
                if(at-1-name is >= 5 and <= 64&&(Letter(text[name])||text[name]=='_')&&(name==0||!(KeyChar(text[name-1])||text[name-1]=='.')))
                {
                    if(scan.KindOf(text[name..(at-1)]).ClearOrSecret)
                    {
                        string value=text[at..end].TrimEnd(Punctuation);
                        if(Token(value)&&!Digest(value)&&!Wordy(value)&&!FilePlace(value)) found.Add(new(at,at+value.Length,Mark));
                    }
                    last=end;
                }
            }
            at=end;
        }
        Spoken(page,found);
        if(text.Contains("PASSWORD",StringComparison.Ordinal)||text.Contains("IDENTIFIED BY",StringComparison.Ordinal)) foreach(Match match in SqlPassword.Matches(text)) Value(match.Groups[1]);
        if(text.Contains("#define",StringComparison.Ordinal)) foreach(Match match in Define.Matches(text)) if(scan.KindOf(match.Groups[1].Value).Class==NameClass.Clear) Value(match.Groups[2]);
        if(text.Contains(" pass:",StringComparison.Ordinal)||text.Contains("\tpass:",StringComparison.Ordinal)) foreach(Match match in PassArgument.Matches(text)) Value(match.Groups[1]);
        if(text.Contains(" '",StringComparison.Ordinal)) foreach(Match match in QuotedPassword.Matches(text)) if(Mixed(match.Groups[1].Value)) Value(match.Groups[1]);
        for(int at=text.IndexOf("curl",StringComparison.Ordinal);at>=0;)
        {
            int next=at+4;
            if((at==0||!WordChar(text[at-1]))&&Blank(page.At(next)))
            {
                int line=page.LineEnd(at); scan.Charge(line-at);
                var match=CurlUser.Match(text,at,line-at);
                if(match.Success) { Value(match.Groups[1]); next=match.Index+match.Length; }
                else next=line;
            }
            at=next<text.Length?text.IndexOf("curl",next,StringComparison.Ordinal):-1;
        }
    }
    /// <summary>password is x, access token -> x.</summary>
    private static void Spoken(Page page,List<SourceEdit> found)
    {
        string text=page.Text;
        foreach(string joint in Joints)
            for(int at=text.IndexOf(joint,StringComparison.OrdinalIgnoreCase);at>=0;at=text.IndexOf(joint,at+1,StringComparison.OrdinalIgnoreCase))
            {
                string? name=null;
                foreach(string spoken in SpokenNames)
                    if(at>=spoken.Length&&string.Compare(text,at-spoken.Length,spoken,0,spoken.Length,StringComparison.OrdinalIgnoreCase)==0&&(at==spoken.Length||!Alnum(text[at-spoken.Length-1]))) { name=spoken; break; }
                if(name==null) continue;
                int start=at+joint.Length;
                if(joint==" is")
                {
                    int colon=page.At(start)==' '&&page.At(start+1)==':'?start+2:page.At(start)==':'?start+1:start;
                    if(page.At(colon)==' ') start=colon;
                }
                if(page.At(start)!=' ') continue;
                while(page.At(start)==' ') start++;
                if(page.At(start) is '"' or '\'' or '`') start++;
                int end=start; while(end<text.Length&&text[end] is not (' ' or '\t' or '\r' or '\n' or '"' or '\'' or '`')) end++;
                page.Scan.Charge(8*(end-start));
                string value=text[start..end].TrimEnd(Punctuation); end=start+value.Length;
                if(value.Length>0&&Mixed(value)&&Closed(text,end)&&!Placeholder(value,Plain)&&!Standard.IsMatch(value)&&!NumberWithUnit.IsMatch(value)) found.Add(new(start,end,Mark));
            }
    }
    private static readonly string[] Joints=[" is"," ->"," : is"];
    /// <summary>&lt;password>x&lt;/password> and &lt;entry key="db.password">x&lt;/entry>.</summary>
    private static void Tags(Page page,List<SourceEdit> found,Action<string,int,int> pair)
    {
        string text=page.Text;
        for(int at=text.IndexOf('<');at>=0;at=text.IndexOf('<',at+1))
        {
            int name=at+1,end=name;
            while(end<text.Length&&(WordChar(text[end])||text[end] is '.' or '-')) end++;
            if(end==name||end>=text.Length) continue;
            if(text[end]==':') { int local=end+1; bool space=!Any(text,name,end,static c=>!WordChar(c)); int stop=local; while(stop<text.Length&&(WordChar(text[stop])||text[stop] is '.' or '-')) stop++; if(space&&stop>local) { name=local; end=stop; } }
            if(end>=text.Length) continue;
            int close=text.AsSpan(end).IndexOfAny('<','>'); if(close<0) return;
            close+=end;
            if(text[close]!='>') continue;
            // An entry: the credential name is in an attribute.
            if(Letter(text[at+1])&&text.AsSpan(end,close-end).Contains('='))
            {
                int stop=text.AsSpan(close+1).IndexOfAny("<>\r\n");
                if(stop>0&&page.Is(close+1+stop,"</")&&EntryName.Match(text,at,close-at) is { Success: true } entry) pair(entry.Groups[2].Value,close+1,close+1+stop);
            }
            if(end-name>128||!(Letter(text[name])||text[name]=='_')||!(end==close||Blank(text[end]))) continue;
            int from=close+1; if(JsonBlanks(text,from) is var data&&page.Is(data,"<![CDATA[")) from=data+9;
            int to=text.AsSpan(Math.Min(from,text.Length)).IndexOfAny('<','>',']'); if(to<=0) continue;
            to+=from;
            if(!page.Is(page.Is(to,"]]>")?JsonBlanks(text,to+3):to,"</")) continue;
            var kind=page.Scan.KindOf(text[name..end]);
            if(kind.Class==NameClass.None) continue;
            if(kind.Last=="pass") { int near=Math.Max(0,at-200); if(UserTag.Match(text,near,at-near).Success) kind=new(NameClass.Clear,"pass",false,false,true,kind.Name); }
            while(from<to&&PrivacyText.Space(text[from])) from++;
            while(to>from&&PrivacyText.Space(text[to-1])) to--;
            string value=text[from..to];
            if(value.Length==0||value[^1]==':'||value.Contains('\n')||kind.Class==NameClass.Clear&&kind.Last=="pass"&&kind.Owner&&value.Contains(' ')) continue;
            if(InQuotes(value,kind)) found.Add(new(from,to,Mark));
        }
    }
}
