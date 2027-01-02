using System.Text;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace TraceAI.AutoInstrumentation.Wire;

/// <summary>What a name says about its value. Clear: password, api_key, DB_PASS. Secret: token, secret, auth, STRIPE_KEY.
/// Ambiguous: key, session, pass, signature and every other name of the catalog. None: no credential name.</summary>
internal enum NameClass : byte { None, Clear, Secret, Ambiguous, Pin, Authorization, Cookie }

/// <summary>The shared credential rule: which part of a text is a credential, as edits on the unchanged text. The word lists are
/// spec/auto-instrumentation/credential-rule.json and the examples spec/auto-instrumentation/credential-rule-fixtures.jsonl; every
/// language reads the same two files. A name alone hides a value only when the catalog's patterns match it; the newer words (pass, pin,
/// pwd, passphrase, passcode) and every name in free text are decided together with the value, so {"pass": true} and "Key: C major"
/// stay. Character classes are ASCII and written out; no culture is read.
///
/// Names are in this file, values in CredentialRule.Values.cs, text in CredentialRule.Text.cs and CredentialRule.Pairs.cs, JSON in
/// PrivacyEdits.cs.</summary>
internal static partial class CredentialRule
{
    internal const string Mark="<redacted>";
    // A class of its own: the static fields of a partial class have no order across its files.
    private static class Resource
    {
        internal static readonly JsonNode Lists=Load();
        private static JsonNode Load()
        {
            using var stream=typeof(CredentialRule).Assembly.GetManifestResourceStream("TraceAI.AutoInstrumentation.Wire.credential-rule.json")
                ??throw new InvalidDataException("Credential word lists unavailable");
            return JsonNode.Parse(stream)!;
        }
    }
    private static HashSet<string> List(string name)=>Resource.Lists[name]!.AsArray().Select(word=>word!.GetValue<string>()).ToHashSet(StringComparer.Ordinal);
    private static readonly HashSet<string> NewWords=List("new_words"), GluedPass=List("glued_pass"), ClearSet=List("clear_set"), Variant=List("variant"),
        Verbs=List("verbs"), Labels=List("labels"), PassOwner=List("pass_owner"), Stores=List("stores"), PinOwner=List("pin_owner"),
        NotKey=List("not_key"), NotToken=List("not_token"), AuthNames=List("auth_names"), CookieNames=List("cookie_names"), UserNames=List("user_names");
    private static readonly string[] Glued=List("glued").ToArray();
    // API key, client secret, access token: two words that are one clear name.
    private static readonly HashSet<string> TwoWords=ClearSet.Except(["pwd","password","passwd","passphrase","passcode"]).ToHashSet(StringComparer.Ordinal);
    private static readonly int LongestTwoWords=TwoWords.Max(word=>word.Length);

    private static bool Low(char c)=>c is >= 'a' and <= 'z';
    private static bool Up(char c)=>c is >= 'A' and <= 'Z';
    private static bool Letter(char c)=>Low(c)||Up(c);
    private static bool Digit(char c)=>c is >= '0' and <= '9';
    private static bool Alnum(char c)=>Letter(c)||Digit(c);
    private static bool WordChar(char c)=>Alnum(c)||c=='_';
    private static bool KeyChar(char c)=>Alnum(c)||c is '_' or '-';
    private static bool NameChar(char c)=>Alnum(c)||c is '_' or '.' or '-' or '[' or ']';
    private static bool Blank(char c)=>c is ' ' or '\t';
    private static bool LineBreak(char c)=>c is '\r' or '\n';
    /// <summary>Blank space of every kind: Unicode blanks, line breaks and the byte order mark.</summary>
    internal static bool Space(char c)=>c=='\ufeff'||PrivacyText.Space(c);
    private static bool AllDigits(ReadOnlySpan<char> text)
    {
        foreach(char c in text) if(!Digit(c)) return false;
        return text.Length>0;
    }
    private static string Lower(string text)
    {
        int first=0; while(first<text.Length&&!Up(text[first])) first++;
        if(first==text.Length) return text;
        return string.Create(text.Length,text,static (target,source)=>{ for(int i=0;i<target.Length;i++) target[i]=Up(source[i])?(char)(source[i]+32):source[i]; });
    }
    private static Regex Rx(string pattern,bool ignoreCase=false)=>new(pattern,RegexOptions.CultureInvariant|(ignoreCase?RegexOptions.IgnoreCase:RegexOptions.None),TimeSpan.FromSeconds(5));
    /// <summary>A pattern that must match a whole string.</summary>
    private static Regex Whole(string pattern)=>Rx(@"\A(?:"+pattern+@")\z");

    // ---- Names ---------------------------------------------------------------------------------------------------------------
    /// <summary>The words of a name. A word ends at every character that is no letter or digit and before a capital after a small letter.</summary>
    private static List<string> Segments(string name)
    {
        var result=new List<string>(); var word=new StringBuilder(); char previous='\0';
        foreach(char c in name)
        {
            if((!Alnum(c)||Up(c)&&Low(previous))&&word.Length>0) { result.Add(word.ToString()); word.Clear(); }
            if(Alnum(c)) word.Append(Up(c)?(char)(c+32):c);
            previous=c;
        }
        if(word.Length>0) result.Add(word.ToString());
        return result;
    }
    /// <summary>The parts of a path between '.', '[' and ']', without array indexes.</summary>
    private static List<string> Components(string path)
    {
        var result=new List<string>(); int start=0;
        for(int i=0;i<=path.Length;i++)
        {
            if(i<path.Length&&path[i] is not ('.' or '[' or ']')) continue;
            if(i>start&&!AllDigits(path.AsSpan(start,i-start))) result.Add(path[start..i]);
            start=i+1;
        }
        return result;
    }
    /// <summary>A name that holds one of the newer words (pass, pin, pwd, passphrase, passcode) as a word of its own.</summary>
    internal static bool NewName(string name)
    {
        if(!name.Contains('p',StringComparison.OrdinalIgnoreCase)) return false;
        foreach(string part in Components(name))
        {
            if(PrivacyCatalog.Excluded(PrivacyCatalog.Normalize(part))) continue;
            foreach(string word in Segments(part)) if(NewWords.Contains(word)||GluedPass.Contains(word)||NewWords.Contains(word[..^1])) return true;
        }
        return false;
    }
    internal sealed record Kind(NameClass Class,string Last="",bool Plural=false,bool Upper=false,bool Owner=false,string Name="")
    {
        internal bool ClearOrSecret=>Class is NameClass.Clear or NameClass.Secret;
        /// <summary>The same name next to a user name: a pass is then a password, and a pin has an owner.</summary>
        internal Kind WithUser()=>Last=="pass"&&Class==NameClass.Ambiguous?new(NameClass.Clear,Last,false,Upper,true,Name)
            :Class==NameClass.Pin?new(NameClass.Pin,Last,false,Upper,true,Name):this;
    }
    private static readonly Kind NoName=new(NameClass.None), Password=new(NameClass.Clear,"password"), BarePin=new(NameClass.Pin);

    /// <summary>The class of a name. The last component decides; an ending such as _PROD or 2 is dropped.</summary>
    internal static Kind KindOf(string name)
    {
        name=name.TrimStart('-');
        if(name.StartsWith('D')&&name.Contains('.')) name=name[1..];
        name=name.Trim('.','[',']','-','_');
        if(name.Length<2||!(PrivacyCatalog.PatternName(name)||NewName(name))) return NoName;
        string folded=PrivacyCatalog.Normalize(name);
        if(AuthNames.Contains(folded)) return new(NameClass.Authorization,Name:name);
        if(CookieNames.Contains(folded)) return new(NameClass.Cookie,Name:name);
        var parts=Components(name); string part=parts.Count>0?parts[^1]:name;
        var words=Segments(part);
        if(parts.Count>1&&words.Count>0&&words.All(Variant.Contains)) words=[..Segments(parts[^2]),..words];     // pwd.old
        bool upper=!part.Any(Low)&&part.Any(Up);
        if(words.Count==0) return NoName;
        if(Verbs.Contains(words[0])||parts.Any(p=>Segments(p).Any(Labels.Contains))) return new(NameClass.Ambiguous,words[^1],false,upper,false,name);
        while(words.Count>1&&(AllDigits(words[^1])||Variant.Contains(words[^1])||words[^1].Length is 2 or 3&&words[^1][0]=='v'&&AllDigits(words[^1].AsSpan(1)))) words.RemoveAt(words.Count-1);
        int purpose=words.IndexOf("for",1);
        if(purpose>0) words.RemoveRange(purpose,words.Count-purpose);
        bool plural=words[^1].Length>3&&words[^1][^1]=='s'&&words[^1][^2]!='s';                                  // api_keys, passwords
        if(plural) words[^1]=words[^1][..^1];
        string last=words[^1].TrimEnd('0','1','2','3','4','5','6','7','8','9');
        if(last.Length==0) last=words[^1];
        words[^1]=last;
        string before=words.Count>1?words[^2]:"";
        if(before=="public"&&last=="key"||last=="publickey"||words.Contains("sha")&&words[0] is "pin" or "ping") return NoName;  // certificate pins
        string joined="";
        for(int n=1;n<=3&&n<=words.Count;n++) if(ClearSet.Contains(joined=words[^n]+joined)) return new(NameClass.Clear,last,plural,upper,false,name);
        if(Glued.Any(end=>last.EndsWith(end,StringComparison.Ordinal)&&!Verbs.Contains(last[..^end.Length]))) return new(NameClass.Clear,last,plural,upper,false,name);
        if(GluedPass.Contains(last)) return new(NameClass.Clear,"pass",false,upper,true,name);
        if(last=="pass")
        {
            bool owner=before.Length>0&&(PassOwner.Contains(before)||upper)||parts.SkipLast(1).Any(p=>Stores.Contains(PrivacyCatalog.Normalize(p)));
            return new(owner?NameClass.Clear:NameClass.Ambiguous,"pass",plural,upper,owner,name);
        }
        if(last=="pin") return new(NameClass.Pin,"pin",plural,upper,PinOwner.Contains(before)||parts.Count>1&&PinOwner.Contains(Segments(parts[^2]).LastOrDefault()??""),name);
        if(last is "token" or "secret" or "auth"&&!plural&&!NotToken.Contains(before)&&!NotToken.Contains(words[0])) return new(NameClass.Secret,last,plural,upper,before.Length>0,name);
        if(last=="key"&&before.Length>0&&!NotKey.Contains(before)&&!plural&&(upper||part.Contains('-'))) return new(NameClass.Secret,last,plural,upper,true,name);
        if(last is "session" or "signature"&&part.Contains('-')&&before.Length>0) return new(NameClass.Secret,last,plural,upper,true,name);
        if(last is "credential" or "sid" or "jsessionid" or "phpsessid"&&before.Length==0) return new(NameClass.Secret,last,plural,upper,false,name);
        return new(NameClass.Ambiguous,last,plural,upper,NotKey.Contains(before),name);
    }

    /// <summary>One value's read: the names it has already classified, and how much work is left. Every part of the rule that can read a
    /// long stretch of text more than once is charged here, so a hostile text costs a fixed multiple of its length; one that costs
    /// more ends the read with an exception, and the value is withheld like any other value over a limit.</summary>
    internal sealed class Scan(int length)
    {
        private long work=64L*length+32_000_000;
        private readonly Dictionary<string,Kind> kinds=new(StringComparer.Ordinal);
        private readonly Dictionary<string,bool> patterns=new(StringComparer.Ordinal);
        internal void Charge(int steps) { if((work-=steps)<0) throw new InvalidDataException("Credential rule work budget"); }
        // The last value that was read to its end. A later name inside the same value (key=key=key=...) ends where that one ended.
        private string wordText=""; private int wordStart,wordEnd,wordLimit=-1;
        internal int KnownWordEnd(string text,int at,int limit)=>limit==wordLimit&&at>=wordStart&&at<=wordEnd&&ReferenceEquals(text,wordText)?wordEnd:-1;
        internal void RememberWord(string text,int start,int end,int limit) { wordText=text; wordStart=start; wordEnd=end; wordLimit=limit; }
        // Where the last look for each closing quote started and what it found. A look that starts inside it, not after a backslash, ends
        // at the same place.
        private readonly (string Text,int Start,int Limit,int Close)[] closes=new (string,int,int,int)[3];
        private static int QuoteIndex(char quote)=>quote switch { '"'=>0,'\''=>1,_=>2 };
        internal bool KnownClose(string text,char quote,int at,int limit,out int close)
        {
            var last=closes[QuoteIndex(quote)]; close=last.Close;
            return ReferenceEquals(text,last.Text)&&limit==last.Limit&&at>=last.Start&&(close<0||at<=close)&&(at==last.Start||text[at-1]!='\\')&&quote is '"' or '\'' or '`';
        }
        internal void RememberClose(string text,char quote,int start,int limit,int close) { if(quote is '"' or '\'' or '`') closes[QuoteIndex(quote)]=(text,start,limit,close); }
        // The last cookie header without a credential, and its last blank. One that starts after a blank inside it has the same parts.
        private string cookieText=""; private int cookieStart,cookieEnd=-1,cookieBlank;
        internal bool NoCookie(string text,int at,int end)=>end==cookieEnd&&at>cookieStart&&at<cookieBlank&&Blank(text[at-1])&&ReferenceEquals(text,cookieText);
        internal void RememberNoCookie(string text,int start,int end,int blank) { cookieText=text; cookieStart=start; cookieEnd=end; cookieBlank=blank; }
        internal Kind KindOf(string name)
        {
            if(name.Length<2) return NoName;
            if(kinds.TryGetValue(name,out var known)) return known;
            Charge(16*name.Length);
            if(kinds.Count>=65536) kinds.Clear();
            return kinds[name]=CredentialRule.KindOf(name);
        }
        internal bool PatternName(string name)
        {
            if(patterns.TryGetValue(name,out bool known)) return known;
            Charge(16*name.Length);
            if(patterns.Count>=65536) patterns.Clear();
            return patterns[name]=PrivacyCatalog.PatternName(name);
        }
    }

    // ---- Known shapes --------------------------------------------------------------------------------------------------------
    // Hidden wherever they stand and under any name. Each starts after no letter, digit or '_'.
    private static bool StartsAt(string text,int at,string value)=>PrivacyText.StartsAt(text,at,value);
    /// <summary>What the search for shapes remembers from the last one: where the last run of key characters started and ended (a run is
    /// read once, also when many keys seem to start in it) and where the last value of each scheme shape ended (the next one starts
    /// after it).</summary>
    private struct Runs { internal int Start,End,DashEnd,SchemeEnd,BearerEnd; }
    private static int KeyRun(string text,int at,ref Runs runs)
    {
        if(at>=runs.Start&&at<runs.End) return runs.End;
        runs.Start=at; return runs.End=KeyRun(text,at);
    }
    private static int KeyRun(string text,int at) { while(at<text.Length&&KeyChar(text[at])) at++; return at; }
    private static int AlnumRun(string text,int at) { while(at<text.Length&&Alnum(text[at])) at++; return at; }
    /// <summary>prefix and at least least key characters: the end, or -1.</summary>
    private static int Keyed(string text,int at,string prefix,int least,ref Runs runs)
    {
        if(!StartsAt(text,at,prefix)) return -1;
        int end=KeyRun(text,at+prefix.Length,ref runs);
        return end-at-prefix.Length>=least?end:-1;
    }
    /// <summary>A model provider key: prefix and a run of key characters of a fixed length that is mixed as its provider writes it.</summary>
    private static int Provider(string text,int at,string prefix,int least,int most,bool alnum,Func<string,int,int,bool> mix)
    {
        if(!StartsAt(text,at,prefix)) return -1;
        int start=at+prefix.Length,end=start;
        while(end<text.Length&&end-start<=most&&KeyChar(text[end])) { if(alnum&&!Alnum(text[end])) return -1; end++; }
        return end-start>=least&&end-start<=most&&mix(text,start,end)?end:-1;
    }
    private static bool Any(string text,int start,int end,Func<char,bool> test) { for(int i=start;i<end;i++) if(test(text[i])) return true; return false; }
    private static bool Pair(string text,int start,int end,Func<char,bool> first,Func<char,bool> second) { for(int i=start;i+1<end;i++) if(first(text[i])&&second(text[i+1])) return true; return false; }
    private static bool Mixture(string text,int start,int end)
    {
        if(!Any(text,start,end,Up)||!Any(text,start,end,Low)) return false;
        for(int i=start;i+2<end;i++) if(Letter(text[i])&&Digit(text[i+1])&&Letter(text[i+2])) return true;
        return false;
    }
    private static bool AuthChar(char c)=>Alnum(c)||c is '+' or '/' or '_' or '=' or '-';
    /// <summary>Bearer or Basic, in any case, with the letters that fold to s and i.</summary>
    private static int SchemeWord(string text,int at,string word)
    {
        if(at+word.Length>text.Length) return -1;
        for(int k=0;k<word.Length;k++)
        {
            char c=text[at+k];
            if((char)(c|32)!=word[k]||c>127) if(!(word[k]=='s'&&c=='\u017f'||word[k]=='i'&&c is '\u0130' or '\u0131')) return -1;
        }
        return at+word.Length;
    }
    private static int ShapeAt(string text,int at) { var runs=new Runs(); return ShapeAt(text,at,ref runs); }
    /// <summary>The end of the known shape that starts at at, or -1. at is not after a letter, a digit or '_'.</summary>
    private static int ShapeAt(string text,int at,ref Runs runs)
    {
        int end=-1;
        switch(text[at])
        {
            case 's': case 'p': case 'r':
                if(at+3<text.Length&&text[at+1]=='k'&&text[at+2] is '-' or '_')
                {
                    if(text[at]=='s'&&text[at+2]=='-') end=Keyed(text,at,"sk-",20,ref runs);
                    if(at+8<=text.Length&&text.AsSpan(at+3,4) is "live" or "test" or "prod"&&text[at+7] is '-' or '_') { int run=AlnumRun(text,at+8); if(run-at-8>=20) end=Math.Max(end,run); }
                }
                else if(text[at]=='r') end=Provider(text,at,"r8_",37,37,false,Mixture);
                else if(text[at]=='p')
                {
                    if(at==0||text[at-1] is not ('/' or '.' or '-')) end=Provider(text,at,"pa-",43,43,false,Mixture);
                    if(end<0) end=Provider(text,at,"pplx-",48,60,true,static (t,s,e)=>Any(t,s,e,Low)&&Any(t,s,e,Digit));
                }
                break;
            case 'A':
                if(StartsAt(text,at,"AKIA")||StartsAt(text,at,"ASIA"))
                {
                    int k=at+4; while(k<text.Length&&k<at+20&&(Up(text[k])||Digit(text[k]))) k++;
                    if(k==at+20&&(k==text.Length||!WordChar(text[k]))) end=k;
                }
                else if(StartsAt(text,at,"AIza")) { int run=KeyRun(text,at+4); if(run-at-4>=35) end=at+39; }
                break;
            case 'g':
                if(StartsAt(text,at,"gh")&&at+3<text.Length&&text[at+2] is 'p' or 'o' or 'u' or 's' or 'r'&&text[at+3]=='_') { int run=AlnumRun(text,at+4); if(run-at-4>=36) end=run; }
                else if(StartsAt(text,at,"github_pat_")) { int k=at+11; while(k<text.Length&&WordChar(text[k])) k++; if(k-at-11>=20) end=k; }
                else if(StartsAt(text,at,"glpat-")) end=Keyed(text,at,"glpat-",20,ref runs);
                else end=Provider(text,at,"gsk_",52,52,true,Mixture);
                break;
            case 'x':
                if(StartsAt(text,at,"xox")&&at+4<text.Length&&text[at+3] is 'a' or 'b' or 'p' or 'r' or 's'&&text[at+4]=='-')
                {
                    // One run of letters, digits and '-' is read once, also when a key seems to start after each '-'.
                    if(at>=runs.DashEnd) { int k=at+5; while(k<text.Length&&(Alnum(text[k])||text[k]=='-')) k++; runs.DashEnd=k; }
                    if(runs.DashEnd-at-5>=10) end=runs.DashEnd;
                }
                else end=Provider(text,at,"xai-",80,80,false,Mixture);
                break;
            case 't': end=Provider(text,at,"tgp_v1_",43,43,false,Mixture); break;
            case 'h': end=Provider(text,at,"hf_",34,34,true,static (t,s,e)=>Pair(t,s,e,Up,Up)&&Any(t,s,e,Low)); break;
            case 'f': end=Provider(text,at,"fw_",22,24,true,static (t,s,e)=>e-s!=23&&Any(t,s,e,Digit)&&Any(t,s,e,Low)&&Any(t,s,e,Up)&&(Pair(t,s,e,Up,Up)||Pair(t,s,e,Digit,Low))); break;
            case 'c': end=Provider(text,at,"csk-",48,60,true,static (t,s,e)=>Any(t,s,e,Low)&&Any(t,s,e,Digit)); break;
            case 'b': case 'B':
                int bearer=SchemeWord(text,at,"bearer"), word=bearer>0?bearer:SchemeWord(text,at,"basic");
                if(word<0) break;
                int value=word; while(value<text.Length&&Space(text[value])) value++;
                if(value==word) break;
                int stop=value; while(stop<text.Length&&AuthChar(text[stop])) stop++;
                if(stop-value>=8&&at>=runs.SchemeEnd) runs.SchemeEnd=end=stop;
                int blank=word; while(blank<text.Length&&Blank(text[blank])) blank++;
                if(bearer>0&&blank==value&&at>=runs.BearerEnd)
                {
                    bool digit=false; int k=value;
                    for(;k<text.Length&&(AuthChar(text[k])||text[k] is '.' or '~');k++) digit|=Digit(text[k]);
                    if(digit&&k-value>=16) { runs.BearerEnd=k; end=Math.Max(end,k); }
                }
                break;
        }
        return end;
    }
    private static readonly string[] PublishedKeys=["","RSA ","EC ","OPENSSH "];
    private static int PublishedHeader(string text,int at,string edge)
    {
        foreach(string kind in PublishedKeys) if(StartsAt(text,at+edge.Length,kind+"PRIVATE KEY-----")) return at+edge.Length+kind.Length+16;
        return -1;
    }
    private static int OtherHeader(string text,int at,string edge)
    {
        int start=at+edge.Length,k=start;
        while(k<text.Length&&k-start<=48&&(Up(text[k])||text[k]==' ')) k++;
        if(!StartsAt(text,k,"-----")) return -1;
        var name=text.AsSpan(start,k-start);
        if(name.EndsWith(" BLOCK")) name=name[..^6];
        return name.EndsWith("PRIVATE KEY")&&name.Length<=43?k+5:-1;
    }
    private static bool KeyGap(char c)=>Space(c)||c is '\\' or 'n' or 'r';
    private static bool Base64Line(string text,int at)
    {
        for(int k=0;k<16;k++) if(at+k>=text.Length||!(Alnum(text[at+k])||text[at+k] is '+' or '/')) return false;
        return true;
    }
    /// <summary>Key material follows the header line of a private key: 16 base64 characters, after any "Name: value" lines. work is what
    /// all headers of one text may read; when it is used up a header counts as a key.</summary>
    private static bool KeyBody(string text,int at,ref long work)
    {
        for(int lines=0,from=at;lines<64;lines++,work-=at-from,from=at)
        {
            if(work<0) return true;
            int gap=at; while(gap<text.Length&&KeyGap(text[gap])) gap++;
            int start=gap; while(start>at&&text[start-1] is 'n' or 'r') start--;
            if(Base64Line(text,start)) return true;
            int name=gap; while(name<text.Length&&(Letter(text[name])||text[name]=='-')) name++;
            if(name==start||!StartsAt(text,name,": ")) return false;
            int most=name+4096;
            for(at=name+2;at<text.Length&&at<most&&!LineBreak(text[at]);at++) if(KeyGap(text[at])&&Base64Line(text,at+1)) return true;
        }
        return false;
    }
    /// <summary>A key of the first kinds: hidden to its END line, or to the end of the text.</summary>
    private static int PublishedKeyAt(string text,int at)
    {
        int body=PublishedHeader(text,at,"-----BEGIN ");
        if(body<0) return -1;
        for(int k=text.IndexOf("-----END ",body,StringComparison.Ordinal);k>=0;k=text.IndexOf("-----END ",k+1,StringComparison.Ordinal))
            if(PublishedHeader(text,k,"-----END ") is var end&&end>0) return end;
        return text.Length;
    }
    /// <summary>Every other private key, only when key material follows the header line: hidden to the next END line.</summary>
    private static int OtherKeyAt(string text,int at,ref long work)
    {
        int body=OtherHeader(text,at,"-----BEGIN ");
        if(body<0||!KeyBody(text,body,ref work)) return -1;
        int close=text.IndexOf("-----END ",body,StringComparison.Ordinal);
        if(close<0) return text.Length;
        return OtherHeader(text,close,"-----END ") is var stop&&stop>0?stop:close;
    }
    /// <summary>Every known shape in text. Spans can overlap.</summary>
    internal static List<(int Start,int End)> Shapes(string text)
    {
        var found=new List<(int Start,int End)>();
        // A JWT is three runs joined by dots; a run that failed once is not read again for a later start inside it.
        int failedRun=-1; var runs=new Runs();
        for(int i=0;i<text.Length;)
        {
            if(!WordChar(text[i])) { i++; continue; }
            int end;
            if(text[i]=='e')
            {
                end=-1;
                if(StartsAt(text,i,"eyJ")&&i>=failedRun)
                {
                    int first=KeyRun(text,i+3);
                    if(first-i-3>=8) end=JwtEnd(text,first);
                    if(end<0) failedRun=first; else failedRun=end;
                }
            }
            else end=ShapeAt(text,i,ref runs);
            if(end>0)
            {
                // A shorter key inside the last one ends where it ends.
                if(found.Count==0||end>found[^1].End||i>=found[^1].End) found.Add((i,end));
            }
            while(i<text.Length&&WordChar(text[i])) i++;
        }
        int published=0,other=0; long work=16L*text.Length+4_000_000;
        for(int at=text.IndexOf("-----BEGIN ",StringComparison.Ordinal);at>=0&&published<text.Length;at=text.IndexOf("-----BEGIN ",at+1,StringComparison.Ordinal))
        {
            if(at>=published&&PublishedKeyAt(text,at) is var end&&end>0) found.Add((at,published=end));
            if(at>=other&&OtherKeyAt(text,at,ref work) is var stop&&stop>0) found.Add((at,other=stop));
        }
        return found;
    }
    private static int JwtEnd(string text,int first)
    {
        if(first>=text.Length||text[first]!='.') return -1;
        int second=KeyRun(text,first+1);
        if(second-first-1<8||second>=text.Length||text[second]!='.') return -1;
        int third=KeyRun(text,second+1);
        return third-second-1>=8?third:-1;
    }
    /// <summary>The whole word is one known shape.</summary>
    private static bool WholeShape(string word)
    {
        if(word.Length<8) return false;
        if(word.StartsWith("-----BEGIN ",StringComparison.Ordinal)) { long work=word.Length; return PublishedKeyAt(word,0)==word.Length||OtherKeyAt(word,0,ref work)==word.Length; }
        if(word.StartsWith("eyJ",StringComparison.Ordinal)) return KeyRun(word,3) is var first&&first>=11&&JwtEnd(word,first)==word.Length;
        return WordChar(word[0])&&ShapeAt(word,0)==word.Length;
    }
}
