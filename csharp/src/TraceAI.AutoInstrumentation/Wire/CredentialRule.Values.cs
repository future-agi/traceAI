using System.Text.RegularExpressions;

namespace TraceAI.AutoInstrumentation.Wire;

/// <summary>The second half of the decision: does this value look like a credential, or does it only name, describe or stand for one.</summary>
internal static partial class CredentialRule
{
    private static readonly HashSet<string> Algorithms=List("algorithms"), PasswordWords=List("password_words"), Plain=List("plain"), Nouns=List("nouns"),
        KeyDummy=List("key_dummy"), Sentence=List("sentence"), Roots=List("roots"),
        Fixed=List("states").Union(List("types")).ToHashSet(StringComparer.Ordinal), FixedOrPassword=Fixed.Union(PasswordWords).ToHashSet(StringComparer.Ordinal);
    private const string Identifier="[A-Za-z_$][A-Za-z0-9_$]*";
    private static readonly char[] Punctuation=['.',',',';',':','!','?'];
    private static readonly Regex Uuid=Rx("[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"),
        WholeUuid=Whole("[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"),
        Mail=Whole(@"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
        HashName=Rx(@"\Asha(?:1|256|384|512)[:-]"), AlgorithmName=Rx(@"\A(?:SHA|MD)[0-9]+with"),
        Hexadecimal=Whole("[0-9a-f-]+|[0-9A-F-]+"), Base64End=Whole("[A-Za-z0-9+/]{8,}={1,2}"),
        WordId=Whole("[A-Za-z][a-z]{2,}(?:[A-Z][a-z]{2,})+[0-9]{0,4}|[A-Z][a-z]{3,}[0-9]{1,4}"),
        DateStart=Rx(@"\A(?:[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?(?![0-9A-Za-z-])|[0-9]{4}-[0-9]{2}-[0-9]{2}T)"),
        Measure=Whole("[0-9]+(?:[.,][0-9]+)*(?:%|ms|s|m|h|d|x|px|kb|mb|gb|min|sec|chars)?"),
        DateEnd=Rx("[-/_.][0-9]{4}-[0-9]{2}-[0-9]{2}$"),
        Variables=Rx(@"\$\{([^{}]*)\}|\$\([^()]*\)?|\$\{?[A-Za-z_][A-Za-z0-9_]*(?:(?:->|::)[A-Za-z0-9_]+|\[[^\]]*\]?|:[A-Za-z_][A-Za-z0-9_]*)*\}?|\$[0-9]|\{\{[^{}]*\}\}|\{[A-Za-z_][A-Za-z0-9_.]*(?:\[[^\]]*\]|\([^()]*\))?(?:![rsa])?(?::[^{}]{0,12})?\}|\#\{[^{}]*\}|\\\([^()]*\)|%\([^()]*\)s?|%[A-Za-z_][A-Za-z0-9_.:()]*%|%[a-z](?![A-Za-z0-9])|%[0-9](?![A-Za-z0-9])|@[A-Za-z_][A-Za-z0-9_.]*@|<%[^%]*%>"),
        DefaultWord=Rx(@"\$\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}]+)\}"),
        Framed=Whole(@"<[^<>]*>|\{[^{}]*\}|\[[^\[\]]*\]|\([^()]*\)"),
        ToolWord=Whole(@"\^[A-Z]+\^?|(?:FILE|PASS|FUZZ|USER|KEY|VALUE|STRING)[0-9]?"),
        NotTyped=Rx(@"\A(?:[@&*]|[A-Z]&[A-Z])"),
        VaultAddress=Rx(@"\A(?:file|vault|op|env|arn|ref\+[a-z0-9]+|awssm|gcpsm|keyvault|doppler|secretsmanager|ssm):[A-Za-z/_]"),
        PathStart=Rx(@"\A(?:(?:~|\.\.?)[/\\]|[A-Za-z]:[/\\][A-Za-z_]|\$[A-Za-z_{][A-Za-z0-9_}]*[/\\])"),
        RootedPath=Whole("/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?"),
        FilePath=Whole(@"[a-z_][a-z0-9_-]*(?:/[a-z_][a-z0-9_.-]*){2,}|[A-Za-z0-9_./-]+\.(?:pem|key|crt|cer|p12|pfx|jks|pub|ppk|txt|json|gpg)"),
        AliasStart=Rx(@"\A[&*]'?[A-Za-z_]"),
        GenericType=Rx(@"\A[A-Za-z_][A-Za-z0-9_.]*(?:\[[A-Za-z_(\[]|<[A-Z a-z])"),
        ValueType=Whole("(?:Uint|Int|Float|BigInt|Utf)[0-9]+(?:Array|String)?"),
        NameJoint=Rx(@"\?\.|!\.|\?->|->|::|\."),
        IndexStart=Rx(@"\A(?:[""':$A-Za-z_-]|[0-9]{1,3}\])"),
        OrNothing=Rx(@"\A[ ]*[|][ ]*(?:undefined|null|None|string|str)(?![A-Za-z0-9_])"),
        Unit=Whole("[0-9]+[a-z]{1,5}"),
        RuleList=Whole("[a-z_]+(?::[^|]*)?(?:[|][a-z_]+(?::[^|]*)?)+"),
        Fraction=Whole("[0-9]+[.,/][0-9]+");

    /// <summary>Neighbours letter-digit, digit-letter and lower-upper.</summary>
    private static int Changes(ReadOnlySpan<char> text)
    {
        int count=0;
        for(int i=0;i+1<text.Length;i++)
        {
            char a=text[i],b=text[i+1];
            if(Letter(a)&&Digit(b)||Digit(a)&&Letter(b)||Low(a)&&Up(b)) count++;
        }
        return count;
    }
    private static bool Special(char c)=>c is '!' or '@' or '#' or '$' or '%' or '^' or '&' or '*';
    private static bool SpecialInside(string text)
    {
        for(int i=1;i<text.Length-1;i++) if(Special(text[i])) return true;
        return false;
    }
    private static bool Visible(string text)
    {
        foreach(char c in text) if(c is < '!' or > '~') return false;
        return text.Length>0;
    }
    private static bool FileEnd(string text)
    {
        int slash=text.LastIndexOf('/'); if(slash<0) return false;
        int dot=text.IndexOf('.',slash); if(dot<0) return false;
        dot=text.LastIndexOf('.');
        int length=text.Length-dot-1;
        if(length is < 1 or > 5||!Letter(text[dot+1])) return false;
        for(int i=dot+2;i<text.Length;i++) if(!Alnum(text[i])) return false;
        return true;
    }
    private static bool HasRun(string text,int least,Func<string,int,int,bool>? test=null)
    {
        for(int i=0;i<text.Length;)
        {
            if(!Alnum(text[i])) { i++; continue; }
            int end=AlnumRun(text,i);
            if(end-i>=least&&(test==null||test(text,i,end))) return true;
            i=end;
        }
        return false;
    }
    /// <summary>One run of characters that is a credential by its look alone.</summary>
    internal static bool Token(string value)
    {
        value=value.TrimEnd(Punctuation);
        if(value.Length<8||!Visible(value)) return false;
        if(WholeShape(value)) return true;
        if(value.StartsWith("./",StringComparison.Ordinal)||value.StartsWith("~/",StringComparison.Ordinal)||value.StartsWith("http://",StringComparison.Ordinal)
            ||value.StartsWith("https://",StringComparison.Ordinal)||FileEnd(value)||value.Contains('@')&&Mail.IsMatch(value)) return false;
        if(HasRun(value,16,static (text,start,end)=>Any(text,start,end,Digit)&&Any(text,start,end,Letter)&&Changes(text.AsSpan(start,end-start))*5>=end-start)) return true;
        if(!value.Any(Low)||!value.Any(Up)||!value.Any(Digit)) return false;
        int changes=Changes(value);
        if(value.Length>=20&&changes*4>=value.Length&&value.All(AuthChar)) return true;
        return value.Length<=64&&changes>=3&&SpecialInside(value);
    }
    private static bool Known(string value)=>WholeShape(value.TrimEnd(Punctuation));
    /// <summary>A hash with a word, a path or a prefix in front, or a 0x number: it names a thing.</summary>
    private static bool Digest(string value)
    {
        if(value.StartsWith("0x",StringComparison.Ordinal)||value.StartsWith("0X",StringComparison.Ordinal)||value.StartsWith("sha",StringComparison.Ordinal)&&HashName.IsMatch(value)) return true;
        int start=0,length=0; bool word=false;
        for(int i=0;i<value.Length;)
        {
            if(!Alnum(value[i])) { i++; continue; }
            int end=AlnumRun(value,i);
            if(end-i>length) { start=i; length=end-i; }
            i=end;
        }
        var run=value.AsSpan(start,length);
        if(length<16||!HexCase(run,'a')&&!HexCase(run,'A')) return false;
        for(int i=0;i<value.Length;)
        {
            if(!Alnum(value[i])) { i++; continue; }
            int end=AlnumRun(value,i);
            if(end-i>1&&!Any(value,i,end,Digit)&&!value.AsSpan(i,end-i).SequenceEqual(run)) word=true;
            i=end;
        }
        return word;
    }
    private static bool HexCase(ReadOnlySpan<char> text,char first)
    {
        foreach(char c in text) if(!(Digit(c)||c>=first&&c<first+6)) return false;
        return true;
    }
    /// <summary>A name built of words (iPhone15ProMax256GB): half of its characters stand in words with a vowel.</summary>
    private static bool Wordy(string value)
    {
        int inWords=0,all=0;
        foreach(char c in value) if(Alnum(c)) all++;
        for(int i=0;i<value.Length;)
        {
            int end=i+1;
            if(Letter(value[i])) while(end<value.Length&&Low(value[end])) end++;
            if(end-i<3) { i++; continue; }
            for(int k=i;k<end;k++) if((value[k]|32) is 'a' or 'e' or 'i' or 'o' or 'u' or 'y') { inWords+=end-i; break; }
            i=end;
        }
        return inWords*2>=all||value[0] is 'S' or 'M'&&AlgorithmName.IsMatch(value);
    }
    private static bool DateLike(string value)
    {
        if(value.Length<2) return false;
        if(Digit(value[0])) return value.Length>=7&&value[4]=='-'&&DateStart.IsMatch(value)||!AllDigits(value)&&Measure.IsMatch(Lower(value))||value.Contains('-')&&DateEnd.IsMatch(value);
        return value.Length>=11&&Digit(value[^2])&&value.Contains('-')&&DateEnd.IsMatch(value);
    }
    /// <summary>For an ambiguous name: a known shape, or a token that is no hash with a word, no name made of words and no time. A session
    /// and a key with a kind (cache key, RSA key) may be a plain hexadecimal id.</summary>
    private static bool AmbiguousValue(string value,Kind kind)
    {
        value=value.TrimEnd(Punctuation);
        if(Known(value)) return true;
        if(!Token(value)||Digest(value)||Wordy(value)||DateLike(value)) return false;
        if((kind.Owner||kind.Last=="session"||SessionId(kind.Name))&&Hexadecimal.IsMatch(value)) return false;
        return kind.Last is "pass" or "pin"||HasRun(value,16)||value.Length>=20&&!value.Any(Special);
    }
    private static bool SessionId(string name)
    {
        name=Lower(name);
        return name.EndsWith("sessionid",StringComparison.Ordinal)||name.EndsWith("session_id",StringComparison.Ordinal)||name.EndsWith("session-id",StringComparison.Ordinal);
    }
    /// <summary>Words joined by - _ . / or ':' after a word of letters: prod-2, users/42.</summary>
    private static bool JoinedWords(string value)
    {
        int i=0; while(i<value.Length&&Letter(value[i])) i++;
        if(i==0||value.Length-i<2) return false;
        for(int k=i;k<value.Length;k++)
        {
            char c=value[k]; bool joint=c is '-' or '_' or '/' or ':';
            if(!joint&&c!='.'&&(k==i||!Alnum(c))) return false;
            if((joint||k==i)&&(k+1==value.Length||!(Alnum(value[k+1])||value[k+1]=='.'))) return false;
        }
        return true;
    }
    /// <summary>For a secret-like name: a UUID, or 8 or more letters and digits mixed. Other symbols count only when the value is tight
    /// (name=value) or stands in quotes.</summary>
    private static bool Weak(string value,bool tight=false)
    {
        if(value.EndsWith("...",StringComparison.Ordinal)) return false;                                          // shown cut already
        value=value.TrimEnd(Punctuation);
        if(value.Length==36&&WholeUuid.IsMatch(value)||Token(value)&&!Digest(value)&&!Wordy(value)) return true;
        if(value.Length<8||!Visible(value)||DateLike(value)||value.Contains('@')&&Mail.IsMatch(value)||value.StartsWith("0x",StringComparison.Ordinal)
            ||value.AsSpan().IndexOfAny("()[]{}<>\"'`$")>=0) return false;
        if(value.Length>=20&&value.All(Low)||value.Length>=24&&AllDigits(value)) return true;
        bool mix=false;
        for(int i=0;i+1<value.Length&&!mix;i++) mix=Letter(value[i])&&Digit(value[i+1])||Digit(value[i])&&Letter(value[i+1]);
        return mix&&!(WordId.IsMatch(value)&&Wordy(value))&&(value.All(Alnum)||Base64End.IsMatch(value)||tight&&!JoinedWords(value));
    }
    /// <summary>Only a template: nothing but its frame is left when the variables are taken out. ${NAME:-word} holds a value.</summary>
    private static bool Template(string value)
    {
        if(value.Length>1&&value[0]=='`') return true;
        if(value.AsSpan().IndexOfAny("${#\\%@<")<0||!Variables.IsMatch(value)) return false;
        var given=DefaultWord.Match(value);
        if(given.Success&&given.Groups[1].Value is { Length: >3 } word&&!Plain.Contains(Lower(word))&&word[0] is not ('?' or '+')) return false;
        return Variables.Replace(value,"").Count(Alnum)<4;
    }
    private static string TrimBlank(string value)=>value.Trim(' ','\t');
    /// <summary>Nothing secret can be read here: empty, a state or type word, a template, a mask, the name of an algorithm.</summary>
    private static bool Placeholder(string value,HashSet<string> words,HashSet<string>? more=null)
    {
        string text=TrimBlank(value);
        if(text.Length<12&&text.EndsWith("...",StringComparison.Ordinal)) return true;
        text=text.TrimEnd(Punctuation);
        if(text.Length<2) return true;
        string lower=Lower(text);
        if(words.Contains(lower)||more!=null&&more.Contains(lower)||Algorithms.Contains(lower)) return true;
        foreach(string start in SealedStarts) if(lower.StartsWith(start,StringComparison.Ordinal)) return true;
        if(Template(text)) return true;
        if(text[0] is '<' or '{' or '[' or '('&&Framed.IsMatch(text))
        {
            string inner=text[1..^1];
            return !Mixed(inner)||KindOf(inner).Class!=NameClass.None||Template(inner);
        }
        if(text.Length<=3&&text.All(static c=>c is '|' or '>' or '-' or '+' or '?' or '!' or '/' or '.' or '\\' or '*')) return true;    // YAML block marks and dashes
        if(text[0] is '*' or 'x' or 'X' or '.' or '-' or '_' or '#'&&text.All(c=>c==text[0])||text.All(static c=>c is '\u2022' or '\u2026' or '*' or '.')) return true;
        if(text.StartsWith("/^",StringComparison.Ordinal)||(text[0]=='^'||Up(text[0]))&&ToolWord.IsMatch(text)) return true;                    // the words of tools, a regular expression
        foreach(string start in YourStarts) if(lower.StartsWith(start,StringComparison.Ordinal)) return true;
        return false;
    }
    private static readonly string[] SealedStarts=["enc[","!vault","!secret","!ref","!env","!sub"], YourStarts=["your-","your_","your ","my-api-key","enter ","insert "];
    /// <summary>A weaker look, for clear names only: hunter2, p@ssword. Letters are ASCII, Latin and Cyrillic.</summary>
    private static bool Mixed(string value)
    {
        value=value.TrimEnd(Punctuation);
        if(value.Length<5) return false;
        bool letter=false;
        foreach(char c in value) { if(c is not (>= '!' and <= '~' or >= '\u00c0' and <= '\u04ff')) return false; letter|=Letter(c); }
        if(!letter||Algorithms.Contains(Lower(value))||DateLike(value)) return false;
        if(Token(value)||value.Length==36&&WholeUuid.IsMatch(value)) return true;
        for(int i=0;i+1<value.Length;i++)
        {
            bool first=Letter(value[i])||value[i]>'~',second=Letter(value[i+1])||value[i+1]>'~';
            if(first&&Digit(value[i+1])||Digit(value[i])&&second) return value.Length>=6;
        }
        return value.Length>=6&&SpecialInside(value)&&!Mail.IsMatch(value)&&!NotTyped.IsMatch(value);
    }
    /// <summary>db-password, access-key-id, RESET_PASSWORD, auth/resetPassword: the name of a secret, not the secret.</summary>
    private static bool NamesASecret(string value)
    {
        value=value.TrimEnd(',',';',')','!','.');
        foreach(char c in value) if(!(Letter(c)||c is '_' or '.' or '/' or ':' or '@' or ' ' or '-')) return false;
        var words=Segments(value);
        return words.Count>1&&words.Any(static word=>word is "password" or "passwd" or "secret" or "token" or "key" or "credentials" or "apikey" or "pwd");
    }
    /// <summary>A file or folder, or the address of a secret in a vault.</summary>
    private static bool FilePlace(string value)
    {
        if(value.Contains(':')&&VaultAddress.IsMatch(value)) return true;
        if(value.AsSpan().IndexOfAny('/','\\','.')<0) return false;
        foreach(char c in value) if(!(Alnum(c)||c is '_' or '.' or ',' or ':' or '$' or '~' or '@' or '%' or '+' or '\\' or '/' or '{' or '}' or '-')) return false;
        if(Token(value[(value.LastIndexOf('/')+1)..])||Token(value)) return false;
        return PathStart.IsMatch(value)||RootedPath.IsMatch(value)||FilePath.IsMatch(value);
    }
    private static bool Folder(string value)=>value.Length==0||value[0] is '/' or '~' or '.'||value.Contains('/')||value.Contains('\\')||FilePlace(value);
    private static bool SameName(string value,string name)=>PrivacyCatalog.Normalize(value)==PrivacyCatalog.Normalize(name);
    /// <summary>The end of the dotted name (a, a.b, with calls true also a?.b, a->b, a::b, a!.b) that starts at at.</summary>
    private static int DottedEnd(string text,int at,int end,bool calls)
    {
        int stop=at;
        while(at<end&&(Letter(text[at])||text[at] is '_' or '$'))
        {
            while(at<end&&(WordChar(text[at])||text[at]=='$')) at++;
            stop=at;
            if(at>=end) break;
            if(text[at]=='.') at++;
            else if(!calls) break;
            else if(PrivacyText.StartsAt(text,at,"?->")) at+=3;
            else if(PrivacyText.StartsAt(text,at,"?.")||PrivacyText.StartsAt(text,at,"!.")||PrivacyText.StartsAt(text,at,"->")||PrivacyText.StartsAt(text,at,"::")) at+=2;
            else break;
        }
        return stop;
    }
    /// <summary>Code that names a value instead of holding it: a call, an index, a dotted name, a type. value is the word itself, and
    /// text[at..end] runs from it to the end of its line.</summary>
    private static bool Reference(string value,string text,int at,int end,string name)
    {
        value=value.TrimEnd(',',';',')','!','?');
        int left=end-at;
        if(value.Length==0) return false;
        if(value[0] is '&' or '*'&&AliasStart.IsMatch(value)) return true;                                         // &str, *string, a YAML alias
        if(!(Letter(value[0])||value[0] is '_' or '$')) return false;
        int stop=at; while(stop<end&&(WordChar(text[stop])||text[stop]=='.')) stop++;
        if(stop<end&&text[stop] is '[' or '<'&&GenericType.Match(text,at,left).Success) return true;                // Optional[str], Vec<String>
        if(value[0] is 'U' or 'I' or 'F' or 'B'&&ValueType.IsMatch(value)) return true;
        int length=DottedEnd(value,0,value.Length,true);
        int next=at+length; char after=next<end?text[next]:'\0';
        if(after is '('or '`') return true;
        if(after=='['&&IndexStart.Match(text,next+1,end-next-1).Success) return true;
        if(length!=value.Length) return false;
        if(next<=end&&after is ' ' or '|'&&OrNothing.Match(text,next,end-next).Success) return true;               // a type or nothing
        if(SameName(value,Components(name).LastOrDefault()??"")) return true;
        var parts=value.All(static c=>WordChar(c)||c=='$')?[value]:NameJoint.Split(value).Where(static part=>part.Length>0).ToArray();
        if(parts.Length>1&&(!value.Any(Digit)||Roots.Contains(parts[0])||KindOf(parts[^1]).ClearOrSecret)) return true;
        return SameName(value,name)||NamesASecret(value);
    }
    private static bool Reference(string value,string name="")=>Reference(value,value,0,value.Length,name);
    /// <summary>The words of a text, between blanks of any kind.</summary>
    private static List<string> Words(string text)
    {
        var result=new List<string>(); int start=-1;
        for(int i=0;i<=text.Length;i++)
        {
            if(i<text.Length&&!PrivacyText.Space(text[i])) { if(start<0) start=i; continue; }
            if(start>=0) { result.Add(text[start..i]); start=-1; }
        }
        return result;
    }
    private static readonly char[] WordEdges=['.',',',';',':','!','?','\u00bf','\u00a1','"','\'','(',')'];
    /// <summary>Text for a person: more than one word, and it ends like a sentence, has a small word of a sentence or names the
    /// password; or a word in another script.</summary>
    private static bool Label(string value)
    {
        foreach(char c in value) if(c>'\u04ff'&&!Space(c)) return true;
        var words=Words(value);
        if(words.Count<2) return false;
        foreach(string word in words) if(Mixed(word)&&!Unit.IsMatch(word)) return false;
        if(words[^1][^1] is '.' or '?') return true;
        bool plain=true;
        foreach(string word in words)
        {
            string bare=Lower(word).Trim(WordEdges);
            if(Sentence.Contains(bare)||PasswordWords.Contains(bare)) return true;
            plain&=Plain.Contains(bare);
        }
        return plain;
    }
    /// <summary>required|min:8 : a validation rule.</summary>
    private static bool Rules(string value)=>value.Contains('|')&&RuleList.IsMatch(value)&&Lower(value[..value.AsSpan().IndexOfAny('|',':')]) is var first&&(Fixed.Contains(first)||first is "bail" or "confirmed" or "min" or "max");
    private static bool PinValue(string value,Kind kind)
    {
        value=TrimBlank(value).TrimEnd(Punctuation);
        return kind.Owner&&value.Length is >= 4 and <= 8&&AllDigits(value);
    }
    private static bool PassNumber(string value)=>value.Length>0&&Digit(value[0])&&(value.Length<6&&AllDigits(value)||Fraction.IsMatch(value));
    /// <summary>A value in quotes, a string in JSON or an attribute: hidden or not.</summary>
    internal static bool InQuotes(string value,Kind kind)
    {
        if(kind.Class==NameClass.Pin) return PinValue(value,kind)||AmbiguousValue(value,kind);
        if(kind.Class==NameClass.Secret) return Weak(value,true);
        if(kind.Class!=NameClass.Clear) return AmbiguousValue(value,kind);
        if(kind.Last is "key" or "apikey" or "token"&&KeyDummy.Contains(Lower(value))) return false;
        bool digits=AllDigits(value);
        if(Placeholder(value,FixedOrPassword)||Label(value)||Rules(value)||FilePlace(value)||NamesASecret(value)||!digits&&DateLike(value)) return false;
        if(kind.Last=="pwd"&&Folder(value)) return false;
        if(kind.Last=="pass"&&(PassNumber(value)||!kind.Upper&&Words(value).Count>1)) return false;
        return !digits||value.Length>=3&&(!kind.Plural||kind.Last=="passcode");
    }
    /// <summary>A string under one of the newer names (a JSON member, an attribute, a form field): hidden or not. user: a user name stands
    /// next to it.</summary>
    internal static bool Leaf(string value,string name,bool user=false)
    {
        if(value.Length==0||name.Length==0||!NewName(name)) return false;
        return Leaf(value,KindOf(name),user);
    }
    internal static bool Leaf(string value,Kind kind,bool user)
    {
        if(kind.Class==NameClass.None) return false;
        return InQuotes(value,user?kind.WithUser():kind);
    }
    /// <summary>A number under one of the newer names, as its digits. true and false are never hidden by such a name.</summary>
    internal static bool LeafNumber(string digits,string name,bool user=false)=>NewName(name)&&LeafNumber(digits,KindOf(name),user);
    internal static bool LeafNumber(string digits,Kind kind,bool user)
    {
        if(kind.Class==NameClass.None||!AllDigits(digits)) return false;
        if(user) kind=kind.WithUser();
        return kind.Class==NameClass.Pin?PinValue(digits,kind):kind.Class==NameClass.Clear&&!kind.Plural&&digits.Length>=(kind.Last=="pass"?6:4);
    }
    internal static bool IsUserName(string name)=>UserNames.Contains(PrivacyCatalog.Normalize(name));
}
