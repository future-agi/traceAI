using System.Buffers;
using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;
using SourceEdit=TraceAI.AutoInstrumentation.Wire.PrivacyCatalog.SourceEdit;

namespace TraceAI.AutoInstrumentation.Wire;

/// <summary>Free text: known shapes, URLs, pairs, command lines and the other ways to write a credential. The text is read as it is and
/// then with one level of its escapes undone, up to four levels; every edit is placed on the original text.</summary>
internal static partial class CredentialRule
{
    /// <summary>All edits of one text. cut: the text begins with '{' or '[' and is no JSON (a cut document, a Python mapping).</summary>
    internal static void TextEdits(Scan scan,string text,bool cut,List<SourceEdit> edits)
    {
        int[]? start=null,end=null;
        for(int level=0;;level++)
        {
            foreach(var edit in PageEdits(scan,text,cut,level))
                if(edit.Start<edit.End) edits.Add(new(start==null?edit.Start:start[edit.Start],end==null?edit.End:end[edit.End-1],edit.Replacement));
            if(level==4||!Undo(text,ref start,ref end,out string next)) return;
            scan.Charge(text.Length);
            text=next;
        }
    }
    private static List<SourceEdit> PageEdits(Scan scan,string text,bool cut,int level)
    {
        var page=new Page(scan,text); var found=new List<SourceEdit>();
        var shapes=Shapes(text);
        foreach(var (start,end) in shapes) found.Add(new(start,end,Mark));
        UserInformation(page,found);
        page.Urls=Urls(text);
        foreach(var (start,end) in page.Urls) UrlQuery(page,start,end,found);
        if(shapes.Count>0)
        {
            // A known shape is one word for the URL steps, its blanks included: ?a=Basic abc&token=x is read to its end.
            var whole=new StringBuilder(text);
            foreach(var (start,end) in shapes) for(int i=start;i<end;i++) whole[i]='x';
            var second=new Page(scan,whole.ToString());
            UserInformation(second,found);
            foreach(var (start,end) in Urls(second.Text)) UrlQuery(second,start,end,found);
        }
        if(cut) { if(level==0) CutMembers(page,found); else LooseMembers(page,found); }
        page.Places=Places(text);
        Pairs(page,found);
        Flags(page,found);
        OtherForms(page,found);
        return found;
    }

    /// <summary>One view of a text, with what is asked about its lines again and again.</summary>
    private sealed class Page(Scan scan,string text)
    {
        internal readonly Scan Scan=scan;
        internal readonly string Text=text;
        internal List<(int Start,int End)> Urls=[],Places=[];
        private int lineStart=0,lineEnd=-1;
        private char[]? quotes,brackets; private int stateStart=-1;
        internal char At(int index)=>(uint)index<(uint)Text.Length?Text[index]:'\0';
        internal bool Is(int index,string value)=>StartsAt(Text,index,value);
        /// <summary>Text ends with value at end.</summary>
        internal bool Before(int end,char value)=>end>0&&end<=Text.Length&&Text[end-1]==value;
        private void Line(int index)
        {
            if(index>=lineStart&&index<=lineEnd) return;
            int start=index; while(start>0&&!LineBreak(Text[start-1])) start--;
            int end=Text.AsSpan(index).IndexOfAny('\r','\n');
            lineStart=start; lineEnd=end<0?Text.Length:index+end;
        }
        internal int LineStart(int index) { Line(index); return lineStart; }
        internal int LineEnd(int index) { if(index>=Text.Length) return index; Line(index); return lineEnd; }
        // Which quote and which bracket is open before each character of a line. An apostrophe or an inch mark after a letter or a digit
        // opens nothing.
        private void State(int index)
        {
            Line(index);
            if(stateStart==lineStart&&quotes!=null) return;
            int length=lineEnd-lineStart;
            if(quotes==null||quotes.Length<=length) { quotes=new char[Math.Max(256,length+1)]; brackets=new char[quotes.Length]; }
            Scan.Charge(length);
            char quote='\0';
            for(int k=0;k<=length;k++)
            {
                quotes[k]=quote;
                if(k==length) break;
                char c=Text[lineStart+k];
                if(c=='\\') { quotes[++k]=quote; continue; }
                if(c is not ('"' or '\'')) continue;
                if(quote==c) quote='\0';
                else if(quote=='\0'&&!(lineStart+k>0&&Alnum(Text[lineStart+k-1]))) quote=c;
            }
            var open=new Stack<char>();
            for(int k=0;k<=length;k++)
            {
                brackets![k]=open.Count>0?open.Peek():'\0';
                if(k==length) break;
                char c=Text[lineStart+k];
                if(c is '(' or '[' or '{') open.Push(c);
                else if(c is ')' or ']' or '}'&&open.Count>0) open.Pop();
            }
            stateStart=lineStart;
        }
        internal char OpenQuote(int index) { State(index); return quotes![index-lineStart]; }
        internal char OpenBracket(int index) { State(index); return brackets![index-lineStart]; }
        private int pathStart=-1,pathEnd;
        /// <summary>The first '?' or '#' of an address, or its end.</summary>
        internal int PathEnd((int Start,int End) address)
        {
            if(pathStart==address.Start) return pathEnd;
            pathStart=address.Start; int mark=Text.AsSpan(address.Start,address.End-address.Start).IndexOfAny('?','#');
            return pathEnd=mark<0?address.End:address.Start+mark;
        }
        private int sectionEnd=-1;
        /// <summary>A [section] line stands before index.</summary>
        internal bool InSection(int index)
        {
            if(sectionEnd<0) { var m=SectionLine.Match(Text); sectionEnd=m.Success?m.Index+m.Length:int.MaxValue; }
            return sectionEnd<=index;
        }
        private int defaultFrom=-1,defaultLine; private Match defaultMatch=Match.Empty;
        /// <summary>The next default value (os.getenv("X", "secret"), a or "secret") at or after index and before line, the end of its line.</summary>
        internal Match NextDefault(int index,int line)
        {
            if(defaultFrom>=0&&defaultLine==line&&defaultFrom<=index&&(!defaultMatch.Success||defaultMatch.Index>=index)) return defaultMatch;
            defaultFrom=index; defaultLine=line;
            return defaultMatch=Text.AsSpan(index,line-index).IndexOfAny('"','\'','`')<0?Match.Empty:Default.Match(Text,index,line-index);
        }
        // Where the last very long value ended that was no credential, and under which kind of name. A name inside it is not asked again.
        internal int LongEnd=-1; internal NameClass LongClass;
        // name=value words from the start of a line: env A=1 B=2
        private int settingLine=-1,settingEnd; private bool settingBroken;
        internal bool SettingsBefore(int index)
        {
            int line=LineStart(index);
            if(settingLine!=line||settingEnd>index)
            {
                settingLine=line; settingBroken=false;
                int k=line; while(k<index&&Blank(Text[k])) k++;
                if(Is(k,"$ ")||Is(k,"> ")) k+=2;
                if(Is(k,"env")&&Blank(At(k+3))) { k+=3; while(k<index&&Blank(Text[k])) k++; }
                settingEnd=k;
            }
            int stop=lineEnd;
            while(settingEnd<index&&!settingBroken)
            {
                int k=settingEnd;
                if(!(Up(Text[k])||Text[k]=='_')) { settingBroken=true; break; }
                while(k<stop&&(Up(Text[k])||Digit(Text[k])||Text[k]=='_')) k++;
                if(k==stop||Text[k]!='=') { settingBroken=true; break; }
                while(k<stop&&!Blank(Text[k])) k++;
                if(k==stop) { settingBroken=true; break; }
                while(k<stop&&Blank(Text[k])) k++;
                Scan.Charge(k-settingEnd);
                if(k>index) return false;                                                                      // inside this word
                settingEnd=k;
            }
            return settingEnd==index&&!settingBroken;
        }
    }
    private static readonly Regex SectionLine=Rx(@"(?:^|\n)[ \t]*\[[A-Za-z0-9_. :""-]+\][ \t]*\r?\n");
    private static int Blanks(string text,int at,int most=128) { int stop=Math.Min(text.Length,(int)Math.Min((long)at+most,int.MaxValue)); while(at<stop&&Blank(text[at])) at++; return at; }
    private static int AllBlanks(string text,int at)=>Blanks(text,at,int.MaxValue);

    // ---- Views ---------------------------------------------------------------------------------------------------------------
    private const string QuoteForms="\u201c\u201d\u201e\u00ab\u00bb\u2018\u2019\u201a\uff1d\uff1a", QuotePlain="\"\"\"\"\"'''=:",
        OtherBlanks="\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000", NoWidth="\u200b\u200c\u200d\u2060\ufeff";
    private static readonly SearchValues<char> EscapeStarts=SearchValues.Create("\\%&\x1b<"+NoWidth+QuoteForms+OtherBlanks);
    private static readonly string[] Entities=["quot;","amp;","lt;","gt;","apos;","nbsp;"], FormatTags=["b","strong","i","em","u","code","span","font","kbd"];
    private const string EntityPlain="\"&<>' ";
    private static int Hex(string text,int at,int count)
    {
        if(at+count>text.Length) return -1;
        int value=0;
        for(int k=at;k<at+count;k++)
        {
            char c=text[k];
            if(!PrivacyText.Hex(c)) return -1;
            value=value*16+(c<='9'?c-'0':(c|32)-'a'+10);
        }
        return value;
    }
    /// <summary>The escape that starts at at: its length (0: none) and what it stands for (-1: nothing, -2: it stays as it is).</summary>
    private static int EscapeAt(string text,int at,out int plain)
    {
        plain=-2;
        char c=text[at],next=at+1<text.Length?text[at+1]:'\0';
        static int Shown(int code)=>code is >= 32 and < 127 or 160?code:-2;
        switch(c)
        {
            case '\\':
                if(next is 'u' or 'x')
                {
                    int count=next=='u'?4:2,unit=Hex(text,at+2,count);
                    if(unit<0) return 0;
                    plain=Shown(unit); return count+2;
                }
                if(next is not ('"' or '\'' or '/' or '\\' or 'n' or 'r' or 't' or '`')) return 0;
                plain=next switch { 'n'=>'\n','r'=>'\r','t'=>'\t',_=>next };
                return 2;
            case '%':
                int encoded=next is >= '2' and <= '7'?Hex(text,at+1,2):-1;
                if(encoded<0) return 0;
                plain=Shown(encoded); return 3;
            case '&':
                for(int k=0;k<Entities.Length;k++) if(StartsAt(text,at+1,Entities[k])) { plain=EntityPlain[k]; return Entities[k].Length+1; }
                if(next!='#') return 0;
                bool hex=at+2<text.Length&&text[at+2]=='x'; int first=at+(hex?3:2),end=first;
                while(end<text.Length&&end-first<5&&(hex?PrivacyText.Hex(text[end]):Digit(text[end]))) end++;
                if(end==first||end>=text.Length||text[end]!=';') return 0;
                plain=Shown(hex?Hex(text,first,end-first):int.Parse(text.AsSpan(first,end-first),CultureInfo.InvariantCulture));
                return end+1-at;
            case '\x1b':
                if(next!='[') return 0;
                int colour=at+2; while(colour<text.Length&&colour-at-2<16&&(Digit(text[colour])||text[colour]==';')) colour++;
                if(colour>=text.Length||text[colour]!='m') return 0;
                plain=-1; return colour+1-at;
            case '<':
                int name=next=='/'?at+2:at+1;
                foreach(string tag in FormatTags)
                {
                    if(!StartsAt(text,name,tag)) continue;
                    int close=name+tag.Length;
                    if(close<text.Length&&Blank(text[close])) { int limit=Math.Min(text.Length,close+201); close++; while(close<limit&&text[close] is not ('<' or '>')) close++; }
                    if(close<text.Length&&text[close]=='>') { plain=-1; return close+1-at; }
                }
                return 0;
        }
        if(NoWidth.Contains(c)) plain=-1;
        else plain=QuoteForms.IndexOf(c) is var form&&form>=0?QuotePlain[form]:' ';
        return 1;
    }
    /// <summary>Undoes one level of escapes. Each character of the result keeps where it came from: start (of its first source
    /// character) and end (after its last). False when nothing changes.</summary>
    private static bool Undo(string text,ref int[]? start,ref int[]? end,out string result)
    {
        result=text;
        int at=text.AsSpan().IndexOfAny(EscapeStarts);
        while(at>=0&&(EscapeAt(text,at,out int plain)==0||plain==-2)) { int step=text.AsSpan(at+1).IndexOfAny(EscapeStarts); at=step<0?-1:at+1+step; }
        if(at<0) return false;
        var output=new StringBuilder(text.Length); var starts=new int[text.Length]; var ends=new int[text.Length];
        int[]? s=start,e=end; int copied=0;
        void Copy(int stop)
        {
            for(int k=copied,to=output.Length;k<stop;k++,to++) { starts[to]=s==null?k:s[k]; ends[to]=e==null?k+1:e[k]; }
            output.Append(text,copied,stop-copied); copied=stop;
        }
        for(int i=at;i>=0&&i<text.Length;)
        {
            int length=EscapeAt(text,i,out int plain);
            if(length>0&&plain!=-2)
            {
                Copy(i);
                if(plain>=0) { int to=output.Length; starts[to]=s==null?i:s[i]; ends[to]=e==null?i+length:e[i+length-1]; output.Append((char)plain); }
                copied=i+length;
            }
            i+=Math.Max(length,1);
            if(i>=text.Length) break;
            int step=text.AsSpan(i).IndexOfAny(EscapeStarts);
            i=step<0?-1:i+step;
        }
        Copy(text.Length);
        start=starts; end=ends; result=output.ToString();
        return result!=text;
    }

    // ---- URLs ----------------------------------------------------------------------------------------------------------------
    private static bool UrlStop(char c)=>Space(c)||c is '"' or '<' or '>' or '\\';
    private static bool WordStop(char c)=>UrlStop(c)||c is '\'' or '`';
    /// <summary>The length of a marker of an earlier pass at at, or 0.</summary>
    private static int MarkerAt(string text,int at)
    {
        if(text[at]!='<') return 0;
        if(StartsAt(text,at,Mark)) return Mark.Length;
        if(!StartsAt(text,at,"<omitted: ")) return 0;
        int end=at+10; while(end<text.Length&&end-at-10<=60&&text[end] is not ('<' or '>')) end++;
        return end<text.Length&&text[end]=='>'&&end>at+10&&end-at-10<=60?end+1-at:0;
    }
    private static int UrlEnd(string text,int at)
    {
        while(at<text.Length)
        {
            if(!UrlStop(text[at])) { at++; continue; }
            int marker=MarkerAt(text,at);
            if(marker==0) break;
            at+=marker;
        }
        return at;
    }
    private static bool SchemeChar(char c)=>Alnum(c)||c is '+' or '.' or '-';
    private static int Http(string text,int slashes)
    {
        // slashes: the index of "//" after "http:" or "https:", in any case.
        foreach(string scheme in Web)
            if(slashes>=scheme.Length&&string.Compare(text,slashes-scheme.Length,scheme,0,scheme.Length,StringComparison.OrdinalIgnoreCase)==0) return slashes-scheme.Length;
        return -1;
    }
    private static readonly string[] Web=["https:","http:"];
    /// <summary>The http(s) URLs, and the relative ones (/path, ?query) that start after a blank or at the start.</summary>
    internal static List<(int Start,int End)> Urls(string text)
    {
        var result=new List<(int Start,int End)>(); int last=0;
        for(int at=text.AsSpan().IndexOfAny('/','?');at>=0;)
        {
            int start=-1,body=at+1;
            if(at==0||Space(text[at-1])) start=at;
            else if(text[at]=='/'&&text[at-1]==':'&&at+1<text.Length&&text[at+1]=='/') { start=Http(text,at); body=at+2; }
            int next=at+1;
            if(start>=last)
            {
                int end=UrlEnd(text,body);
                if(end>body) { result.Add((start,end)); last=next=end; }
            }
            if(next>=text.Length) break;
            int step=text.AsSpan(next).IndexOfAny('/','?');
            at=step<0?-1:next+step;
        }
        return result;
    }
    /// <summary>The query values of one URL. A name of the catalog or of the signed URL list hides any value; a newer name decides with
    /// the decoded value.</summary>
    private static void UrlQuery(Page page,int start,int end,List<SourceEdit> found)
    {
        string text=page.Text;
        int hash=text.IndexOf('#',start,end-start); if(hash>=0) end=hash;
        int question=text.IndexOf('?',start,end-start); if(question<0) return;
        bool user=false,userRead=false;
        for(int at=question+1;at<=end;)
        {
            int stop=text.IndexOf('&',at,end-at); if(stop<0) stop=end;
            int equals=text.IndexOf('=',at,stop-at);
            if(equals>=0&&!(stop-equals-1==Mark.Length&&page.Is(equals+1,Mark)))
            {
                string name=PrivacyText.UnquotePlus(text[at..equals]);
                if(PrivacyCatalog.SignedName(name)||page.Scan.PatternName(name)) found.Add(new(equals+1,stop,Mark));
                else if(stop>equals+1&&NewName(name))
                {
                    var kind=page.Scan.KindOf(name);
                    if(kind.Last=="pass")
                    {
                        if(!userRead) { userRead=true; user=QueryHasUser(text,question+1,end); }
                        if(user) kind=kind.WithUser();
                    }
                    if(Leaf(PrivacyText.UnquotePlus(text[(equals+1)..stop]),kind,false)) found.Add(new(equals+1,stop,Mark));
                }
            }
            at=stop+1;
        }
    }
    private static bool QueryHasUser(string text,int start,int end)
    {
        foreach(string pair in text[start..end].Split('&'))
            if(pair.IndexOf('=') is var equals&&equals>=0&&equals+1<pair.Length&&!pair.AsSpan(equals+1).SequenceEqual(Mark)&&IsUserName(PrivacyText.UnquotePlus(pair[..equals]))) return true;
        return false;
    }
    /// <summary>Every place where a name in a path, a fragment or a query is read as part of an address: scheme://... and host.tld/path.</summary>
    private static List<(int Start,int End)> Places(string text)
    {
        var result=new List<(int Start,int End)>(); int last=0;
        int Stop(int at,bool markers)
        {
            while(at<text.Length)
            {
                if(!WordStop(text[at])) { at++; continue; }
                if(markers&&StartsAt(text,at,Mark)) { at+=Mark.Length; continue; }
                break;
            }
            return at;
        }
        for(int at=text.IndexOf('/');at>=0;)
        {
            int start=-1,body=at+1; bool scheme=false;
            if(at>0&&text[at-1]==':'&&at+1<text.Length&&text[at+1]=='/')
            {
                int k=at-1; while(k>last&&SchemeChar(text[k-1])) k--;
                while(k<at-1&&!Letter(text[k])) k++;
                if(k<at-1) { start=k; body=at+2; scheme=true; }
            }
            else if(at>last) start=HostBefore(text,at,last);
            int next=at+1;
            if(start>=last)
            {
                int end=Stop(body,scheme);
                if(end>body) { result.Add((start,end)); last=next=end; }
            }
            at=next<text.Length?text.IndexOf('/',next):-1;
        }
        return result;
    }
    /// <summary>The start of host.tld or host.tld:port that ends at end, or -1.</summary>
    private static int HostBefore(string text,int end,int floor)
    {
        int k=end; while(k>floor&&end-k<=5&&Digit(text[k-1])) k--;
        if(k<end&&end-k<=5&&k>floor&&text[k-1]==':') end=k-1;
        int top=end; while(top>floor&&end-top<=12&&Letter(text[top-1])) top--;
        if(end-top is < 2 or > 12||top<=floor||text[top-1]!='.') return -1;
        int start=top-1;
        if(start<=floor||!(Alnum(text[start-1])||text[start-1]=='-')) return -1;
        while(start>floor&&(Alnum(text[start-1])||text[start-1]=='-'||text[start-1]=='.'&&start-1>floor&&(Alnum(text[start-2])||text[start-2]=='-'))) start--;
        return start>0&&(Alnum(text[start-1])||text[start-1] is '/' or '_' or '.' or '@' or '-')?-1:start;
    }
    private static readonly Regex Port=Whole(@"[0-9]{1,5}|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|\{[A-Za-z_][A-Za-z0-9_]*\}|PORT|<[a-z_]+>"),
        ImageVersion=Rx(@"\A(?:sha256:|v[0-9]|[0-9]+[.][0-9]+[.][0-9]+(?![.0-9]))");
    private static readonly HashSet<string> NounOrPassword=List("nouns").Union(List("password_words")).ToHashSet(StringComparer.Ordinal), NounOrUser=List("nouns").Union(["username","name","benutzer","usuario"]).ToHashSet(StringComparer.Ordinal), Nothing=[];
    /// <summary>The user information of an address: scheme://user:password@. It runs to the last '@' before the path.</summary>
    private static void UserInformation(Page page,List<SourceEdit> found)
    {
        string text=page.Text; int wordEnd=-1,wordAt=-1,covered=0;
        void Hide(int start,int end) { found.Add(new(start,end,Mark)); covered=end; }
        for(int slashes=text.IndexOf("://",StringComparison.Ordinal);slashes>=0;slashes=text.IndexOf("://",slashes+3,StringComparison.Ordinal))
        {
            int first=slashes; bool letter=false;
            while(first>0&&SchemeChar(text[first-1])) letter|=Letter(text[--first]);
            if(!letter) continue;
            int start=slashes+3,stop=start;
            while(stop<text.Length)
            {
                if(page.Is(stop,Mark)) { stop+=Mark.Length; continue; }
                char c=text[stop];
                if(Space(c)||c is '/' or '?' or '#' or '"' or '<' or '>' or '\\') break;
                stop++;
            }
            int at=stop>start?text.LastIndexOf('@',stop-1,stop-start):-1;
            if(at<0)
            {
                // A later '@' of the word counts only when what follows the ':' is no port.
                int port=text.IndexOf(':',start,stop-start);
                if(port<0||text[start]=='['||stop>=text.Length||text[stop] is not ('/' or '?' or '#')||Port.IsMatch(text[(port+1)..stop])) continue;
                if(stop>=wordEnd)
                {
                    wordEnd=stop; while(wordEnd<text.Length&&!WordStop(text[wordEnd])) wordEnd++;
                    wordAt=text.LastIndexOf('@',wordEnd-1,wordEnd-stop);
                }
                if(wordAt<stop) continue;
                at=wordAt;
            }
            if(at<=covered) continue;                                                                          // inside the last one
            page.Scan.Charge(8*(at-start));
            int colon=text.IndexOf(':',start,at-start); string info=text[start..at];
            if(info.Length==0||info==Mark||info.EndsWith(":"+Mark,StringComparison.Ordinal)) continue;
            if(colon<0)
            {
                if(Token(info)||WholeUuid.IsMatch(info)) Hide(start,at);
                continue;
            }
            if(Http(text,slashes+1)<0)
            {
                string user=text[start..colon],password=text[(colon+1)..at];
                if(password.Length==0&&!Token(user)&&!WholeUuid.IsMatch(user)) continue;
                if(ImageVersion.IsMatch(text.Substring(at+1,Math.Min(23,text.Length-at-1)))) continue;            // docker://alpine:3.20@sha256:...
                string low=Lower(password);
                if(password.Length>0&&(Placeholder(password,Fixed)||Placeholder(user,Nothing)&&Nouns.Contains(low)||NounOrPassword.Contains(low)&&NounOrUser.Contains(Lower(user)))) continue;
            }
            Hide(start,at);
        }
    }

    // ---- Cut JSON ------------------------------------------------------------------------------------------------------------
    /// <summary>After the closing quote of the string at at, or -1.</summary>
    private static int QuotedEnd(string text,int at)
    {
        char quote=text[at];
        for(int k=text.IndexOf(quote,at+1);k>=0;k=text.IndexOf(quote,k+1))
        {
            int slashes=k-1; while(slashes>at&&text[slashes]=='\\') slashes--;
            if((k-1-slashes)%2==0) return k+1;
        }
        return -1;
    }
    /// <summary>The end of the object, array or group at at; the end of the text when it stays open. Without groups a round bracket is a
    /// character like any other.</summary>
    private static int MemberEnd(Scan scan,string text,int at,bool groups=true)
    {
        int depth=0,first=at;
        while(at<text.Length)
        {
            char c=text[at];
            if(c is '"' or '\'') { at=QuotedEnd(text,at) is var end&&end>0?end:text.Length; continue; }
            if(c is '{' or '['||groups&&c=='(') depth++;
            else if((c is '}' or ']'||groups&&c==')')&&--depth==0) { at++; break; }
            at++;
        }
        scan.Charge(at-first);
        return at;
    }
    private static int MemberValue(Scan scan,string text,int at)
    {
        if(at>=text.Length) return at;
        if(text[at] is '"' or '\'') return QuotedEnd(text,at) is var end&&end>0?end:text.Length;
        if(text[at] is '{' or '[' or '(') return MemberEnd(scan,text,at);
        while(at<text.Length&&text[at] is not (',' or '}' or ']' or ' ' or '\t' or '\r' or '\n' or '\v' or '\f')) at++;
        return at;
    }
    private static int JsonBlanks(string text,int at) { while(at<text.Length&&text[at] is ' ' or '\t' or '\r' or '\n') at++; return at; }
    /// <summary>One pass over the quoted strings: each name of the catalog loses its value; an open string or bracket runs to the end.</summary>
    private static void CutMembers(Page page,List<SourceEdit> found)
    {
        string text=page.Text;
        for(int at=text.AsSpan().IndexOfAny('"','\'');at>=0;)
        {
            int end=QuotedEnd(text,at); if(end<0) return;
            int colon=JsonBlanks(text,end);
            if(page.At(colon)==':'&&page.Scan.PatternName(text[(at+1)..(end-1)]))
            {
                int value=JsonBlanks(text,colon+1),stop=MemberValue(page.Scan,text,value);
                // An unbalanced round bracket in an object or an array does not end it.
                if(page.At(value) is '{' or '[') stop=Math.Max(stop,MemberEnd(page.Scan,text,value,groups:false));
                found.Add(new(value,stop,text[at]+Mark+text[at]));
                end=stop;
            }
            if(end>=text.Length) return;
            int step=text.AsSpan(end).IndexOfAny('"','\'');
            at=step<0?-1:end+step;
        }
    }
    private static readonly Regex LooseName=Rx("\"([^\"\\\\\r\n]{1,128})\"[ \t\r\n]*:[ \t\r\n]*");
    /// <summary>With the escapes undone the quotes of the outer string are gone: "name": value at any place.</summary>
    private static void LooseMembers(Page page,List<SourceEdit> found)
    {
        string text=page.Text; int at=0;
        for(var match=LooseName.Match(text);match.Success;match=match.NextMatch())
        {
            if(match.Index<at||!page.Scan.PatternName(match.Groups[1].Value)) continue;
            int value=match.Index+match.Length,stop=MemberValue(page.Scan,text,value);
            if(page.At(value)=='"') found.Add(new(value+1,Math.Max(value+1,stop>value+1&&text[stop-1]=='"'?stop-1:stop),Mark));
            else found.Add(new(value,stop,Mark));
            at=stop;
        }
    }
}
