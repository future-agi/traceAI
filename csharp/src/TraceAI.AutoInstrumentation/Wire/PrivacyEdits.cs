using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace TraceAI.AutoInstrumentation.Wire;

/// <summary>How one exported value is changed. Media, known secrets and the credential rule each read the unchanged text and say which
/// part of it goes; overlapping parts become one, and all of them are written once. A text without such a part is returned as it is,
/// and in a changed one every other character stays: blanks, numbers, escapes, the order and the names of JSON.</summary>
internal static partial class PrivacyCatalog
{
    /// <summary>Text[Start..End] becomes Replacement. Positions refer to the text that was read.</summary>
    internal readonly record struct SourceEdit(int Start,int End,string Replacement);

    /// <summary>A string value under the attribute or member name path. shapes false: a pass that runs before the known secrets are
    /// replaced. It then only applies the attribute name and media, since the credential rule could cut a known secret in two.</summary>
    internal static string String(string value,string path="",Dictionary<string,Hint>? hints=null,IEnumerable<string>? secrets=null,bool framed=true,bool shapes=true)
    {
        if(CredentialName(path)||CredentialRule.Leaf(value,path)) return Redacted;
        if(MediaString(value,path,hints,framed) is {} replacement) return replacement;
        var context=value.Length>0&&FirstCharacter(value,out _) is '{' or '['?Context(path,hints):default;
        return new Reader(Known(secrets),shapes,value.Length).Apply(value,framed,context.Media,context.Audio);
    }
    /// <summary>A native JSON value, as the JSON text that is exported for it.</summary>
    internal static string Native(JsonNode? node,string path="",Dictionary<string,Hint>? hints=null,IEnumerable<string>? secrets=null,bool framed=true,bool shapes=true)
    {
        if(CredentialName(path)) return WireCore.J(JsonValue.Create(Redacted));
        if(WireCore.S(node) is {} text) return WireCore.J(JsonValue.Create(String(text,path,hints,secrets,framed,shapes)));
        string json=WireCore.J(node);
        if(node is JsonValue scalar&&(Context(path,hints).Payload||scalar.GetValueKind()==JsonValueKind.Number&&CredentialRule.LeafNumber(json,path)))
            return WireCore.J(JsonValue.Create(Context(path,hints).Payload?OtherMedia:Redacted));
        if(node is not (JsonObject or JsonArray)) return json;
        return new Reader(Known(secrets),shapes,json.Length).ApplyNative(json,path,hints);
    }
    private static char FirstCharacter(string text,out int at)
    {
        at=0; while(at<text.Length&&CredentialRule.Space(text[at])) at++;
        return at<text.Length?text[at]:'\0';
    }

    /// <summary>Reads one exported value and everything written inside it. deep: a document over the depth limit, read for media alone.</summary>
    private sealed class Reader(string[] known,bool rule,int length,bool deep=false)
    {
        private readonly Budget budget=new();
        private readonly CredentialRule.Scan scan=new(length);
        internal string Apply(string text,bool framed,bool media,bool audio)
        {
            var edits=new List<SourceEdit>();
            budget.Text(text.Length);
            Read(text,framed,media,audio,edits,true);
            return ApplyEdits(text,Join(edits));
        }
        internal string ApplyNative(string json,string path,Dictionary<string,Hint>? hints)
        {
            var edits=new List<SourceEdit>();
            budget.Text(json.Length);
            // Deeper than the JSON limit: withheld, as for any structure over a limit.
            var root=JsonPart.Parse(json,0,Node,out _)??throw new InvalidDataException("Privacy structure budget");
            Document(json,root,path,hints,false,false,edits,true);
            return ApplyEdits(json,Join(edits));
        }
        private void Node()=>budget.Node(0);
        /// <summary>raw: known secrets are searched in this text as it is written. A string of a JSON text that has no escapes was
        /// already searched as part of the whole.</summary>
        private void Read(string text,bool framed,bool media,bool audio,List<SourceEdit> edits,bool raw)
        {
            char first=FirstCharacter(text,out int at);
            // A text without its closing bracket is cut, however long: it is no document.
            int last=text.Length-1; while(last>at&&CredentialRule.Space(text[last])) last--;
            if(last>at&&(first,text[last]) is ('{','}') or ('[',']') or ('"','"'))
            {
                if(JsonPart.Parse(text,at,Node,out bool over) is {} root)
                {
                    Document(text,root,"",null,media,audio,edits,raw);
                    return;
                }
                // Deeper than the limit: the credential rule reads it like a cut document. Media needs the names around it, so the
                // document is walked for media alone; one that is deeper still is withheld.
                if(over)
                {
                    if(JsonPart.Parse(text,at,Node,out over,1024) is {} document) new Reader(known,false,text.Length,true).Document(text,document,"",null,media,audio,edits,raw);
                    else if(over) throw new InvalidDataException("Privacy structure budget");
                }
            }
            MediaEdits(text,framed,budget,edits);
            Secrets(text,edits,raw);
            if(rule) CredentialRule.TextEdits(scan,text,first is '{' or '[',edits);
        }
        private void Secrets(string text,List<SourceEdit> edits,bool raw)
        {
            if(known.Length==0) return;
            if(raw) foreach(var (start,end) in RawSecrets(text,known)) edits.Add(new(start,end,Redacted));
            if(!text.Contains('\\')) return;
            budget.Text(text.Length);
            var view=ReadSpelling(text,null);
            foreach(var (start,end) in SecretSpans(view.Text,known,(i,j)=>view.Allows(i,j)&&view.Source[j]-view.Source[i]>j-i))
                edits.Add(new(view.Source[start],view.Source[end],Redacted));
        }

        // ---- JSON --------------------------------------------------------------------------------------------------------------
        /// <summary>A JSON text: the value of every member under a name of the catalog, whatever its type; strings and numbers under a newer
        /// name by their value; and in every other string what the rules find in it.</summary>
        private void Document(string text,JsonPart root,string mediaPath,Dictionary<string,Hint>? hints,bool media,bool audio,List<SourceEdit> edits,bool raw)
        {
            var secrets=raw&&known.Length>0?RawSecrets(text,known):[];
            foreach(var (start,end) in secrets) edits.Add(new(start,end,Redacted));
            var walk=new Walk(text,secrets,edits,rule&&text.Contains("-----BEGIN ",StringComparison.Ordinal));
            Part(walk,root,"",mediaPath,null,hints,media,audio);
            if(!rule) return;
            // A private key without its END line: nothing after it is shown, and the open brackets are closed.
            foreach(var (start,end,closers) in walk.Values)
            {
                if(!CredentialRule.CutPrivateKey(text,start,end)||text[end..].Trim(' ','\t','\r','\n')==closers) continue;
                edits.RemoveAll(edit=>edit.Start>=end);
                edits.Add(new(end,text.Length,closers));
                return;
            }
            CredentialRule.MemberPairs(scan,text,edits);
        }
        private sealed class Walk(string text,List<(int Start,int End)> secrets,List<SourceEdit> edits,bool keys)
        {
            internal readonly string Text=text;
            internal readonly List<SourceEdit> Edits=edits;
            /// <summary>Only for a text with a private key: every string and hidden value, with the brackets that are open around it.</summary>
            internal readonly List<(int Start,int End,string Closers)> Values=[];
            internal string Closers="";
            internal void Value(JsonPart part) { if(keys) Values.Add((part.Start,part.End,Closers)); }
            internal string Open(JsonPart part) { string outer=Closers; if(keys) Closers=(part.Kind=='{'?"}":"]")+outer; return outer; }
            internal void Replace(JsonPart part,string replacement)
            {
                if(part.Kind=='"'&&part.End-part.Start>2) Edits.Add(new(part.Start+1,part.End-1,WirePrivacy.JsonStringText(replacement)));
                else Edits.Add(new(part.Start,part.End,"\""+WirePrivacy.JsonStringText(replacement)+"\""));
            }
            internal bool HoldsSecret(JsonPart part)
            {
                int low=0,high=secrets.Count;
                while(low<high) { int middle=(low+high)/2; if(secrets[middle].End<=part.Start) low=middle+1; else high=middle; }
                return low<secrets.Count&&secrets[low].Start>=part.Start&&secrets[low].End<=part.End;
            }
        }
        private void Part(Walk walk,JsonPart part,string name,string mediaPath,JsonPart? parent,Dictionary<string,Hint>? hints,bool media,bool audio)
        {
            // Without the rule no name is applied: {"key": "password", "value": "x"} must reach the rule with both of its values.
            bool named=rule&&name.Length>0;
            if(named&&scan.PatternName(name)) { walk.Replace(part,Redacted); walk.Value(part); return; }
            switch(part.Kind)
            {
                case '"':
                    budget.Text(part.Text.Length);
                    if(named&&part.Text.Length>0&&CredentialRule.NewName(name)&&CredentialRule.Leaf(part.Text,scan.KindOf(name),CredentialRule.UserMember(walk.Text,parent))) walk.Replace(part,Redacted);
                    else if(MediaString(part.Text,mediaPath,hints,true,media,audio) is {} omitted) walk.Replace(part,omitted);
                    else
                    {
                        var inner=new List<SourceEdit>();
                        var context=FirstCharacter(part.Text,out _) is '{' or '['?Context(mediaPath,hints,media,audio):default;
                        Read(part.Text,true,context.Media,context.Audio,inner,part.Escaped);
                        foreach(var edit in Join(inner)) walk.Edits.Add(new(part.Source(edit.Start),part.Source(edit.End),WirePrivacy.JsonStringText(edit.Replacement)));
                    }
                    walk.Value(part);
                    return;
                case '{':
                    string outer=walk.Open(part);
                    foreach(var member in part.Names) budget.Text(member.Text.Length);
                    hints=IndexHints(part.Items.Select((item,index)=>new KeyValuePair<string,object?>(part.Names[index].Text,
                        item.Kind=='"'?item.Text:item.Kind=='['?item.Items.Where(static entry=>entry.Kind=='"').Select(static entry=>entry.Text).ToArray():null)),mediaPath,hints,deep);
                    var merged=Names(walk,part);
                    for(int i=0;i<part.Items.Count;i++)
                    {
                        string member=part.Names[i].Text; var item=part.Items[i];
                        if(merged!=null&&merged[i]!=i)
                        {
                            // Its name became the name of an earlier member: that one stays, without its value.
                            if(merged[i]>=0) walk.Edits.Add(new(part.Items[i-1].End,item.End,""));
                            else walk.Replace(item,Redacted);
                            continue;
                        }
                        // Embedding vectors are never exported. This is no credential or media rule.
                        if(item.Kind is '{' or '['&&member.ToLowerInvariant() is "embedding" or "embeddings") { walk.Replace(item,Redacted); walk.Value(item); continue; }
                        Part(walk,item,name.Length>0?name+"."+member:member,mediaPath.Length>0?mediaPath+"."+member:member,part,hints,media,audio);
                    }
                    walk.Closers=outer;
                    return;
                case '[':
                    if(part.Items.Count>0&&part.Items.All(static item=>item.Kind is '0' or 't')&&Context(mediaPath,hints,media,audio).Payload) { walk.Replace(part,OtherMedia); return; }
                    string around=walk.Open(part);
                    for(int i=0;i<part.Items.Count;i++) Part(walk,part.Items[i],name,mediaPath+"."+i,parent,hints,media,audio);
                    walk.Closers=around;
                    return;
                case 'n': return;
            }
            // A number, true or false.
            if(Context(mediaPath,hints,media,audio).Payload) walk.Replace(part,OtherMedia);
            else if(part.Kind=='0'&&(walk.HoldsSecret(part)||named&&CredentialRule.NewName(name)
                &&CredentialRule.LeafNumber(walk.Text[part.Start..part.End],scan.KindOf(name),CredentialRule.UserMember(walk.Text,parent)))) walk.Replace(part,Redacted);
        }
        /// <summary>The names of an object: media, known secrets and known shapes; the other rules never read a name. The result is null, or,
        /// when an edit made two names equal, for each member its own index, the index of the earlier member with its name, or -1 for
        /// that earlier member.</summary>
        private int[]? Names(Walk walk,JsonPart part)
        {
            Dictionary<int,string>? changed=null;
            for(int i=0;i<part.Names.Count;i++)
            {
                var name=part.Names[i];
                if(name.Text.Length<8) continue;
                if(MediaString(name.Text) is {} omitted) { walk.Replace(name,omitted); (changed??=[])[i]=omitted; continue; }
                var edits=new List<SourceEdit>();
                Secrets(name.Text,edits,true);
                if(rule) foreach(var (start,end) in CredentialRule.Shapes(name.Text)) edits.Add(new(start,end,Redacted));
                if(edits.Count==0) continue;
                edits=Join(edits);
                foreach(var edit in edits) walk.Edits.Add(new(name.Source(edit.Start),name.Source(edit.End),Redacted));
                (changed??=[])[i]=ApplyEdits(name.Text,edits);
            }
            if(changed==null) return null;
            var places=new int[part.Names.Count]; var first=new Dictionary<string,int>(StringComparer.Ordinal); bool equal=false;
            for(int i=0;i<places.Length;i++)
            {
                places[i]=i;
                bool edited=changed.TryGetValue(i,out var text); text??=part.Names[i].Text;
                if(!first.TryGetValue(text,out int earlier)) { first[text]=i; continue; }
                if(!edited&&!changed.ContainsKey(earlier)) continue;                                               // the document wrote them so
                places[i]=earlier; places[earlier]=-1; equal=true;
            }
            return equal?places:null;
        }
    }

    // ---- Media in text ----------------------------------------------------------------------------------------------------------
    /// <summary>Data URIs anywhere in a text, and media in the query values of its URLs.</summary>
    private static void MediaEdits(string text,bool framed,Budget budget,List<SourceEdit> edits)
    {
        if(!text.Contains("data:",StringComparison.OrdinalIgnoreCase))
        {
            foreach(var (start,end) in CredentialRule.Urls(text)) UrlMedia(text,start,end,budget,edits);
            return;
        }
        if(framed&&IsUrlValue(text)) { UrlMedia(text,0,text.Length,budget,edits); return; }
        foreach(var (start,stop,url) in ScanText(TextTokens,text,true))
        {
            if(!url) { if(DataUri(text[start..stop]) is {} omitted) edits.Add(new(start,stop,omitted)); continue; }
            // Retain enclosing single quotes in prose without treating internal apostrophes as delimiters.
            UrlMedia(text,start,start>0&&text[start-1]=='\''&&text[stop-1]=='\''?stop-1:stop,budget,edits);
        }
    }
    /// <summary>Every name that has a meaning for media, folded.</summary>
    private static readonly HashSet<string> MediaNames=new([..MimeNames,..MimePayload,..AudioFields,..AudioPayload,..Unrecognized,"type"],StringComparer.Ordinal);
    private static void UrlMedia(string text,int start,int end,Budget budget,List<SourceEdit> edits)
    {
        int hash=text.IndexOf('#',start,end-start),target=hash<0?end:hash,question=text.IndexOf('?',start,target-start);
        void Literal(int from,int to)
        {
            if(to-from<6) return;
            string part=text[from..to];
            if(!part.Contains("data:",StringComparison.OrdinalIgnoreCase)) return;
            foreach(var (s,e,_) in ScanText(Data,part,false)) if(DataUri(part[s..e]) is {} omitted) edits.Add(new(from+s,from+e,omitted));
        }
        Literal(start,question<0?target:question);
        if(hash>=0) Literal(hash+1,end);
        if(question<0||text.IndexOf('=',question,target-question)<0) return;
        var pairs=new List<(int Start,int End,string Name,string Value)>();
        for(int at=question+1;at<=target;)
        {
            budget.Node(0);
            int stop=text.IndexOf('&',at,target-at); if(stop<0) stop=target;
            int equals=text.IndexOf('=',at,stop-at);
            if(equals>=0) pairs.Add((equals+1,stop,PrivacyText.UnquotePlus(text[at..equals]),PrivacyText.UnquotePlus(text[(equals+1)..stop])));
            at=stop+1;
        }
        // Most queries hold no name that says anything about media: then only the values themselves are looked at.
        var hints=pairs.TrueForAll(static pair=>pair.Name.AsSpan().IndexOfAny('.','[',']')<0&&!MediaNames.Contains(Normalize(pair.Name)))?null
            :IndexHints(pairs.Select(pair=>new KeyValuePair<string,object?>(pair.Name,pair.Value)));
        foreach(var (from,to,name,value) in pairs)
        {
            if(value.Length==0) continue;
            if((hints!=null?MediaString(value,name,hints):DataUri(value)??(HasMagic(value)?Omitted(value.Length):null)) is {} omitted)
            {
                if(!QueryName(name)) edits.Add(new(from,to,omitted));
                continue;
            }
            if(!value.Contains("data:",StringComparison.OrdinalIgnoreCase)||QueryName(name)) continue;
            var (decoded,starts,ends)=PrivacyText.UnquotePlusPositions(text[from..to]);
            foreach(var (s,e,_) in ScanText(Data,decoded,false)) if(DataUri(decoded[s..e]) is {} inner) edits.Add(new(from+starts[s],from+ends[e-1],inner));
        }
    }
    /// <summary>The matches of pattern (Data, or TextTokens with its data group) in text, left to right and not overlapping, with
    /// each data URI cut where a continuation line stops belonging to it: (start, end, whether the match is a URL).</summary>
    private static IEnumerable<(int Start,int End,bool Url)> ScanText(Regex pattern,string text,bool tokens)
    {
        int position=0;
        while(position<=text.Length)
        {
            var match=pattern.Match(text,position);
            if(!match.Success) yield break;
            bool url=tokens&&match.Groups["url"].Success;
            int end=url?match.Index+match.Length:DataUriEnd(text,match.Index,match.Index+match.Length);
            yield return (match.Index,end,url);
            position=end>match.Index?end:match.Index+1;
        }
    }
    private const string Base64Index="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    private static int Base64Value(char c)=>c=='-'?62:c=='_'?63:Base64Index.IndexOf(c);
    private static bool Base64Alphabet(char c)=>c is (>= 'A' and <= 'Z') or (>= 'a' and <= 'z') or (>= '0' and <= '9') or '+' or '/' or '_' or '-';
    private static bool Padding(string body,int pad,bool base64,bool padded,int count)
    {
        if(!base64||padded||pad>2||body.Length==0||body.StartsWith('-')||(count+body.Length+pad)%4!=0) return false;
        return Base64Value(body[^1])%(pad==1?4:16)==0;
    }
    /// <summary>The end of the data URI matched at text[start..end]: a base64 continuation line belongs to it only if its '='
    /// characters are trailing base64 padding, and a line followed by a separator is a pair name, never base64.</summary>
    private static int DataUriEnd(string text,int start,int end)
    {
        int head=start+5;
        while(head<end&&text[head] is not ('\r' or '\n')) head++;
        string header=text[(start+5)..head];
        int comma=header.IndexOf(',');
        string metadata=comma<0?header:header[..comma], payload=comma<0?"":header[(comma+1)..];
        bool base64=comma>=0&&metadata.EndsWith(";base64",StringComparison.OrdinalIgnoreCase);
        string decoded=PrivacyText.Unquote(payload);
        int count=decoded.Count(Base64Alphabet); bool padded=decoded.Contains('=');
        int position=head;
        while(position<end)
        {
            int p=position;
            while(p<end&&text[p] is '\r' or '\n') p++;
            if(p==position) break;
            int groupStart=p;
            while(p<end&&(Base64Alphabet(text[p])||text[p]=='=')) p++;
            if(p==groupStart) break;
            int gap=p;
            while(gap<text.Length&&(PrivacyText.Space(text[gap])&&text[gap] is not ('\n' or '\r' or '\u0085' or '\u2028' or '\u2029' or '\f' or '\v')||EncodedSpace(text,gap)!=0)) gap+=Math.Max(1,EncodedSpace(text,gap));
            if(gap<text.Length&&(text[gap] is '=' or ':'||PrivacyText.StartsAt(text,gap,"%3D")||PrivacyText.StartsAt(text,gap,"%3d"))) break;
            string group=text[groupStart..p], body=group.TrimEnd('=');
            int pad=group.Length-body.Length;
            if(body.StartsWith("--",StringComparison.Ordinal)||body.Contains('=')||(pad>0&&!Padding(body,pad,base64,padded,count))) break;
            count+=body.Length; padded=padded||pad>0; position=p;
        }
        return position;
    }
    /// <summary>The length of a blank that is written percent-encoded or as a JSON escape at at, or 0.</summary>
    private static int EncodedSpace(string text,int at)
    {
        if(text[at]=='%')
        {
            foreach(string blank in EncodedSpaces) if(string.Compare(text,at,blank,0,blank.Length,StringComparison.OrdinalIgnoreCase)==0) return blank.Length;
            return 0;
        }
        if(text[at]!='\\'||at+1>=text.Length) return 0;
        if(text[at+1] is 't' or 'n' or 'r' or 'f' or 'b') return 2;
        return UnicodeUnit(text.AsSpan(at,Math.Min(6,text.Length-at))) is var unit&&unit>=0&&PrivacyText.Space((char)unit)?6:0;
    }
    private static readonly string[] EncodedSpaces=["%20","%09","%0A","%0B","%0C","%0D","%C2%A0"];
    private static readonly Regex UrlStart=new(@"\A(?:https?://|[/?])",RegexOptions.CultureInvariant|RegexOptions.IgnoreCase);
    private static (string Head,bool Found,string Tail) Partition(string text,char separator)
    {
        int at=text.IndexOf(separator);
        return at<0?(text,false,""):(text[..at],true,text[(at+1)..]);
    }
    /// <summary>Validates the whole URL, not just a URL prefix in captured prose. A literal data-URI query value owns its payload's
    /// delimiters: only those values are masked for the lexical check.</summary>
    private static bool IsUrlValue(string value)
    {
        if(!UrlStart.IsMatch(value)) return false;
        if(Full(ExactUrl,value)) return true;
        var (target,hashmark,fragment)=Partition(value,'#');
        var (path,question,rawQuery)=Partition(target,'?');
        if(!question) return false;
        var pairs=rawQuery.Split('&').Select(pair=>{
            var (rawName,equals,rawValue)=Partition(pair,'=');
            if(equals&&DataUri(PrivacyText.UnquotePlus(rawValue))!=null) rawValue=DataOther;
            return rawName+(equals?"=":"")+rawValue;
        });
        string candidate=path+"?"+string.Join('&',pairs)+(hashmark?"#"+fragment:"");
        return candidate!=value&&Full(ExactUrl,candidate);
    }

    // ---- Known secrets ------------------------------------------------------------------------------------------------------------
    /// <summary>The registered secrets of a snapshot that the text rules read: eight characters or more, not the placeholder,
    /// distinct, longest first (then by code point). A registry snapshot is an immutable array shared by every value of an export
    /// batch: it is prepared once, not per value.</summary>
    private static string[] Known(IEnumerable<string>? secrets)=>secrets==null?[]:secrets is string[] snapshot?Prepared.GetValue(snapshot,Prepare):Prepare(secrets.ToArray());
    private static readonly System.Runtime.CompilerServices.ConditionalWeakTable<string[],string[]> Prepared=new();
    private static string[] Prepare(string[] secrets)
    {
        var known=secrets.Where(s=>s.Length>=8&&s!=Redacted).Distinct(StringComparer.Ordinal).ToArray();
        Array.Sort(known,(a,b)=>a.Length!=b.Length?b.Length.CompareTo(a.Length):CodePointOrder(a,b));
        return known;
    }
    /// <summary>Python's string order: by code point (an ordinal UTF-16 compare differs only above U+D7FF).</summary>
    private static int CodePointOrder(string a,string b)
    {
        var x=a.EnumerateRunes().GetEnumerator(); var y=b.EnumerateRunes().GetEnumerator();
        while(true)
        {
            bool more=x.MoveNext(), other=y.MoveNext();
            if(!more||!other) return more==other?0:more?1:-1;
            int c=x.Current.Value.CompareTo(y.Current.Value); if(c!=0) return c;
        }
    }
    /// <summary>Every occurrence of every known secret in text as it is written, except one that holds a character of a placeholder
    /// that is already there. Overlapping ones are merged; ones that only touch stay apart.</summary>
    private static List<(int Start,int End)> RawSecrets(string text,string[] known)
    {
        var held=new List<int>();
        for(int found=text.IndexOf(Redacted,StringComparison.Ordinal);found>=0;found=text.IndexOf(Redacted,found+Redacted.Length,StringComparison.Ordinal)) held.Add(found);
        return SecretSpans(text,known,held.Count==0?null:(start,end)=>{
            // The first placeholder that ends after start.
            int k=held.BinarySearch(start-Redacted.Length+1); if(k<0) k=~k;
            return k==held.Count||held[k]>=end;
        });
    }
    /// <summary>Every occurrence of every known secret in part, overlapping occurrences merged into one span, sorted.</summary>
    private static List<(int Start,int End)> SecretSpans(string part,string[] known,Func<int,int,bool>? allowed=null)
    {
        // Keep only the furthest end at each start; do not store and sort every overlapping occurrence.
        int[]? reach=null;
        foreach(string secret in known)
            for(int at=part.IndexOf(secret,StringComparison.Ordinal);at>=0;at=part.IndexOf(secret,at+1,StringComparison.Ordinal))
            {
                int end=at+secret.Length;
                if(allowed!=null&&!allowed(at,end)) continue;
                reach??=new int[part.Length];
                reach[at]=Math.Max(reach[at],end);
            }
        var spans=new List<(int Start,int End)>();
        if(reach==null) return spans;
        for(int i=0;i<reach.Length;)
        {
            if(reach[i]==0) { i++; continue; }
            int start=i,end=reach[i++];
            while(i<end) end=Math.Max(end,reach[i++]);
            spans.Add((start,end));
        }
        return spans;
    }
    private static readonly Regex SpellingMarkers=Rx("<redacted>|"+OmissionPattern);

    private sealed record SpellingView(string Text,int[] Source,int[] Blocked)
    {
        // A UTF-16 search may not start or finish in the middle of a scalar. Source[i] and Source[j]
        // then delimit the original spelling of [i,j), including both escapes of a surrogate pair.
        private bool ScalarEdge(int i)=>i==0||i==Text.Length||!char.IsSurrogatePair(Text,i-1);
        internal bool Allows(int i,int j)=>Blocked[i]==Blocked[j]&&ScalarEdge(i)&&ScalarEdge(j);
    }
    private static int UnicodeUnit(ReadOnlySpan<char> spelling)
    {
        if(spelling.Length<6||spelling[0]!='\\'||spelling[1]!='u') return -1;
        int value=0;
        for(int k=2;k<6;k++)
        {
            char c=spelling[k];
            if(!PrivacyText.Hex(c)) return -1;
            value=(value<<4)+(c<='9'?c-'0':(c|32)-'a'+10);
        }
        return value;
    }
    private static SpellingView ReadSpelling(string text,Action<int>? escapeWindow)
    {
        var view=new StringBuilder(text.Length);
        var source=new int[text.Length+1]; var blocked=new int[text.Length+1];
        var marker=SpellingMarkers.Match(text);
        void Put(char c,int end,bool boundary=false)
        {
            view.Append(c);
            source[view.Length]=end;
            blocked[view.Length]=blocked[view.Length-1]+(boundary?1:0);
        }
        for(int i=0;i<text.Length;)
        {
            if(marker.Success&&marker.Index==i)
            {
                int end=i+marker.Length;
                while(i<end) { Put(text[i],i+1,true); i++; }
                marker=marker.NextMatch(); continue;
            }
            if(text[i]!='\\') { Put(text[i],i+1); i++; continue; }
            var window=text.AsSpan(i,Math.Min(12,text.Length-i));
            escapeWindow?.Invoke(window.Length);
            char escaped=window.Length>1?window[1]:'\0';
            char simple=escaped switch { '"' or '\\' or '/'=>escaped,'b'=>'\b','f'=>'\f','n'=>'\n','r'=>'\r','t'=>'\t',_=>'\0' };
            if(simple!='\0') { i+=2; Put(simple,i); continue; }
            int unit=UnicodeUnit(window);
            if(unit<0) { Put('\\',++i,true); continue; }
            if(!char.IsSurrogate((char)unit)) { i+=6; Put((char)unit,i); continue; }
            int low=char.IsHighSurrogate((char)unit)?UnicodeUnit(window[6..]):-1;
            if(low is >=0xdc00 and <=0xdfff)
            {
                i+=6; Put((char)unit,i); i+=6; Put((char)low,i); continue;
            }
            // The six source characters of an unpaired surrogate are one opaque region.
            for(int end=i+6;i<end;i++) Put(text[i],i+1,true);
        }
        return new(view.ToString(),source,blocked);
    }
    /// <summary>The known secrets that are written with escapes in one logical key or leaf, never across the enclosing document's
    /// syntax. Budgets belong to the enclosing value; propagate exhaustion so a native JSON object cannot publish a partially checked
    /// set of members.</summary>
    internal static List<SourceEdit> EscapedSpellingEdits(string text,string[] snapshot,Budget budget,Action<int>? escapeWindow=null)
    {
        if(!text.Contains('\\')) return [];
        budget.Text(text.Length);
        var view=ReadSpelling(text,escapeWindow);
        return SecretSpans(view.Text,Prepared.GetValue(snapshot,Prepare),view.Allows).Select(s=>new SourceEdit(view.Source[s.Start],view.Source[s.End],Redacted)).ToList();
    }

    // ---- Edits --------------------------------------------------------------------------------------------------------------------
    /// <summary>Sorted, disjoint edits. Overlapping ones become one over all of them with the replacement of the first; one that touches
    /// media in part becomes the placeholder.</summary>
    private static List<SourceEdit> Join(List<SourceEdit> edits)
    {
        var result=new List<SourceEdit>();
        foreach(var edit in edits.Where(static edit=>edit.Start<edit.End).OrderBy(static edit=>edit.Start).ThenByDescending(static edit=>edit.End).ThenByDescending(static edit=>edit.Replacement.Length))
        {
            if(result.Count==0||edit.Start>=result[^1].End) { result.Add(edit); continue; }
            var last=result[^1];
            if(edit.End>last.End) result[^1]=new(last.Start,edit.End,last.Replacement.StartsWith("<omitted",StringComparison.Ordinal)?Redacted:last.Replacement);
        }
        return result;
    }
    internal static string ApplyEdits(string source,IReadOnlyList<SourceEdit> edits)
    {
        if(edits.Count==0) return source;
        var output=new StringBuilder(source.Length); int copied=0;
        foreach(var edit in edits)
        {
            output.Append(source,copied,edit.Start-copied).Append(edit.Replacement);
            copied=edit.End;
        }
        return output.Append(source,copied,source.Length-copied).ToString();
    }
}
