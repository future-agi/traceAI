using System.Text;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace TraceAI.AutoInstrumentation.Wire;

/// <summary>A name of more than limits.max_depth components: the whole exported value becomes the placeholder (fail closed).</summary>
internal sealed class PrivacyPathBudgetException : Exception
{
    internal PrivacyPathBudgetException() : base("Privacy path budget") { }
}

/// <summary>S6 recognition contract loaded from the byte-identical shipping catalog.
/// Transport discovery and the detached export boundary use these same predicates.</summary>
internal static partial class PrivacyCatalog
{
    private static readonly JsonNode Catalog=Load();
    private static JsonNode Load()
    {
        using var stream=typeof(PrivacyCatalog).Assembly.GetManifestResourceStream("TraceAI.AutoInstrumentation.Wire.privacy.json")
            ??throw new InvalidDataException("Privacy catalog unavailable");
        return JsonNode.Parse(stream)!;
    }
    private static readonly JsonNode Credentials=Catalog["credentials"]!, Media=Catalog["media"]!, Mime=Media["mime_siblings"]!, Audio=Media["audio"]!;
    private static string[] Strings(JsonNode node)=>node.AsArray().Select(n=>n!.GetValue<string>()).ToArray();
    private static readonly string[] Patterns=Credentials["patterns"]!.AsArray().Select(n=>n!["contains"]!.GetValue<string>()).ToArray();
    // Exclusions are read with Java's Pattern semantics: '.' matches no line terminator (LF, CR, U+0085, U+2028, U+2029).
    private static readonly (Regex Rule,string[] Guards)[] Exclusions=Credentials["exclusions"]!.AsArray().Select(n=>(Rx(@"\A(?:"+n!["regex"]!.GetValue<string>().Replace(".","[^\n\r\u0085\u2028\u2029]")+@")\z"),
        n["unless_contains_patterns"] is {} guards?Strings(guards).Select(id=>Credentials["patterns"]!.AsArray().First(p=>p!["id"]!.GetValue<string>()==id)!["contains"]!.GetValue<string>()).ToArray():Array.Empty<string>())).ToArray();
    private static readonly Regex[] ContextExclusions=Credentials["contextual_exclusions"]!.AsArray().Select(n=>Rx(n!["path_regex"]!.GetValue<string>())).ToArray();
    private static readonly HashSet<string> Signed=Strings(Catalog["signed_url"]!["parameters"]!).Select(Normalize).ToHashSet(StringComparer.Ordinal);
    private static readonly HashSet<char> Alphabet=Media["base64_alphabet"]!.GetValue<string>().ToHashSet();
    private static readonly HashSet<string> Unrecognized=Strings(Media["unrecognized_base64_fields"]!).ToHashSet(StringComparer.Ordinal);
    private static readonly HashSet<string> MimeNames=Strings(Mime["names"]!).ToHashSet(StringComparer.Ordinal), MimePayload=Strings(Mime["payload_fields"]!).ToHashSet(StringComparer.Ordinal);
    private static readonly string[] MimePrefixes=Strings(Mime["prefixes"]!), MimeExact=Strings(Mime["exact"]!);
    private static readonly HashSet<string> AudioFields=Strings(Audio["fields"]!).ToHashSet(StringComparer.Ordinal), AudioPayload=Strings(Audio["payload_fields"]!).ToHashSet(StringComparer.Ordinal),
        AudioTypes=Strings(Audio["type_names"]!).ToHashSet(StringComparer.Ordinal), Metadata=Strings(Audio["metadata_fields"]!).ToHashSet(StringComparer.Ordinal);
    private sealed record MagicTest(int Offset,byte[] Bytes,byte[] Mask);
    private static readonly MagicTest[][] Magic=Media["magic"]!.AsArray().Select(rule=>rule!["tests"]!.AsArray().Select(test=>{
        var bytes=Convert.FromHexString(test!["hex"]!.GetValue<string>());
        return new MagicTest(test["offset"]!.GetValue<int>(),bytes,test["mask"] is {} mask?Convert.FromHexString(mask.GetValue<string>()):Enumerable.Repeat((byte)255,bytes.Length).ToArray());
    }).ToArray()).ToArray();
    // Per signature, how many characters of the original value (CR/LF included) it needs.
    private static readonly int[] MagicMinChars=Media["magic"]!.AsArray().Select(rule=>rule!["min_chars"]?.GetValue<int>()??0).ToArray();
    internal static readonly int MaxDepth=Catalog["limits"]!["max_depth"]!.GetValue<int>(), MaxNodes=Catalog["limits"]!["max_nodes"]!.GetValue<int>(), MaxText=Catalog["limits"]!["max_text_chars"]!.GetValue<int>();
    private static readonly int PrefixBytes=Media["base64_prefix_decoded_bytes"]!.GetValue<int>(), Threshold=Media["unrecognized_base64_min_chars_exclusive"]!.GetValue<int>();
    internal static readonly string Redacted=Credentials["replacement"]!.GetValue<string>(), OtherMedia=Media["other_replacement"]!.GetValue<string>();
    private static readonly string DataOther=Media["data_uri"]!["other_replacement"]!.GetValue<string>();
    private static Regex Rx(string pattern)=>new(pattern,RegexOptions.CultureInvariant,TimeSpan.FromMilliseconds(250));
    private const string OmissionPattern=@"<omitted: (?:[0-9]+ base64 chars|media|data URI)>";
    private static readonly Regex Omission=Rx(@"\A"+OmissionPattern+@"\z"), SplitPath=Rx(@"[.\[\]]+");
    // Whitespace in these patterns is the reference's (PrivacyText.SpaceClass); the URL and data patterns ignore case throughout.
    private const string DataPattern="(?<![A-Za-z0-9+.\\-_:])data:[^"+PrivacyText.SpaceClass+"\"'<>\\\\]*(?:[\\r\\n]+[A-Za-z0-9+/_=\\-]+)*";
    private const string UrlPattern="(?:https?://|(?<![^"+PrivacyText.SpaceClass+"])[/?])(?:<redacted>|"+OmissionPattern+"|[^"+PrivacyText.SpaceClass+"\"<>\\\\])+";
    private static Regex Ri(string pattern)=>new(pattern,RegexOptions.CultureInvariant|RegexOptions.IgnoreCase,TimeSpan.FromSeconds(2));
    private static readonly Regex Data=Ri(DataPattern), ExactUrl=Ri(@"\A(?:"+UrlPattern+@")\z"),
        TextTokens=Ri("(?<url>"+UrlPattern+")|(?<data>"+DataPattern+")");
    internal static string Normalize(string name)
    {
        var result=new StringBuilder(name.Length);
        foreach(char c in name) if(c is not ('-' or '_' or '.')) result.Append(c is >= 'A' and <= 'Z'?(char)(c+32):c);
        return result.ToString();
    }
    private static bool Numeric(string part)=>PrivacyText.Decimal(part);
    private static string[] Parts(string path,bool indices=true)=>SplitPath.Split(path).Where(p=>p.Length>0&&(indices||!Numeric(p))).ToArray();
    internal static string Leaf(string path)=>Normalize(Parts(path,false).LastOrDefault()??"");
    private static bool Full(Regex rule,string name) { var m=rule.Match(name); return m.Success&&m.Length==name.Length; }
    internal static bool Excluded(string name)=>Exclusions.Any(e=>e.Rule.IsMatch(name)&&!e.Guards.Any(name.Contains));
    /// <summary>A name of more than max_depth components (each non-empty run between '.', '[' and ']') is not read.</summary>
    internal static void PathBudget(string name)
    {
        int marks=0; foreach(char c in name) if(c is '.' or '[' or ']') marks++;
        if(marks<MaxDepth) return;
        int parts=0; bool inside=false;
        foreach(char c in name)
        {
            if(c is '.' or '[' or ']') inside=false;
            else if(!inside) { inside=true; parts++; }
        }
        if(parts>MaxDepth) throw new PrivacyPathBudgetException();
    }
    /// <summary>The catalog's name rule for the path of a whole value: a value under such a name is replaced whatever it holds. The newer
    /// words (pass, pin, pwd, passphrase, passcode) are not part of it: they are decided together with the value (CredentialRule). A
    /// name of more than max_depth components is not read (the whole value is replaced).</summary>
    internal static bool CredentialName(string name)
    {
        PathBudget(name);
        return PatternName(name);
    }
    /// <summary>The patterns and exclusions per path component (an excluded component is not tested), then on the whole name.</summary>
    internal static bool PatternName(string name)
    {
        string full=Normalize(name);
        if(!HasPattern(full)) return false;
        bool excluded=false; var context=ContextExclusions.Length==0?null:new StringBuilder();
        foreach(string part in Parts(name,false))
        {
            string folded=Normalize(part);
            if(context!=null) { if(context.Length>0) context.Append('.'); context.Append(folded); }
            if(Excluded(folded)||context!=null&&ContextExclusions.Any(r=>Full(r,context.ToString()))) excluded=true;
            else if(HasPattern(folded)) return true;
        }
        return !excluded&&!Excluded(full);
    }
    private static bool HasPattern(string folded)
    {
        foreach(string pattern in Patterns) if(folded.Contains(pattern,StringComparison.Ordinal)) return true;
        return false;
    }
    internal static bool SignedName(string name)=>Signed.Contains(Normalize(name));
    internal static bool QueryName(string name)=>SignedName(name)||CredentialName(name);
    private static bool Encoded(string value)=>value.Length>0&&value.All(Alphabet.Contains);
    private static string Omitted(int count)=>Media["replacement"]!.GetValue<string>().Replace("{length}",count.ToString(System.Globalization.CultureInfo.InvariantCulture),StringComparison.Ordinal);
    private static bool HasMagic(string value)
    {
        if(!Encoded(value)) return false;
        // Only decode the catalog's prefix budget, even for multi-megabyte media.
        int chars=(PrefixBytes*8+5)/6;
        var prefix=new StringBuilder(chars+3);
        foreach(char c in value)
        {
            if(c is '\r' or '\n') continue;
            prefix.Append(c=='-'?'+':c=='_'?'/':c);
            if(prefix.Length==chars) break;
        }
        // The reference pads the prefix to a multiple of four and accepts padding already in it: decode the characters before a
        // trailing '=' run, padded again.
        int data=prefix.Length; while(data>0&&prefix[data-1]=='=') data--;
        if(data<prefix.Length) prefix.Length=data;
        if(prefix.Length%4==1) return false;                                                                       // never base64; no exception for "2"
        while(prefix.Length%4!=0) prefix.Append('=');
        byte[] decoded;
        try { decoded=Convert.FromBase64String(prefix.ToString()); } catch(FormatException) { return false; }
        int length=Math.Min(decoded.Length,PrefixBytes);
        return Magic.Where((_,index)=>value.Length>=MagicMinChars[index]).Any(rule=>rule.All(test=>test.Offset+test.Bytes.Length<=length&&Enumerable.Range(0,test.Bytes.Length).All(i=>(decoded[test.Offset+i]&test.Mask[i])==(test.Bytes[i]&test.Mask[i]))));
    }
    internal readonly record struct Hint(bool Media,bool Audio);
    private static Hint GetHint(string name,object? value,Budget budget)
    {
        string leaf=Leaf(name);
        if(!MimeNames.Contains(leaf)&&leaf!="type") return default;
        if(value is JsonValue json) value=WireCore.S(json);
        if(value is JsonArray array)
        {
            if(array.Count>MaxNodes) throw new InvalidDataException("Privacy hint budget");
            return HintStrings(leaf,array.Select(v=>{ budget.Node(0); return WireCore.S(v); }).OfType<string>(),budget);
        }
        if(value is Array values)
        {
            if(values.Length>MaxNodes) throw new InvalidDataException("Privacy hint budget");
            return HintStrings(leaf,values.Cast<object?>().Select(v=>{ budget.Node(0); return v as string; }).OfType<string>(),budget);
        }
        return value is string text?ScalarHint(leaf,text,budget):default;
    }
    private static Hint HintStrings(string leaf,IEnumerable<string> values,Budget budget)=>Combine(values.Select(text=>ScalarHint(leaf,text,budget)));
    private static Hint ScalarHint(string leaf,string text,Budget budget)
    {
        budget.Text(text.Length);
        if(text.Length>MaxText) throw new InvalidDataException("Privacy hint text budget");
        string mime=text.Split(';',2)[0].Trim().ToLowerInvariant();
        if(MimeNames.Contains(leaf)) return new(MimePrefixes.Any(p=>mime.StartsWith(p,StringComparison.Ordinal))||MimeExact.Contains(mime),mime.StartsWith("audio/",StringComparison.Ordinal));
        return new(false,leaf=="type"&&AudioTypes.Contains(Normalize(text)));
    }
    private static Hint Combine(IEnumerable<Hint> hints) { bool media=false,audio=false; foreach(var hint in hints) { media|=hint.Media; audio|=hint.Audio; } return new(media,audio); }
    /// <summary>inside: the items are members of a document whose depth is already limited, so their names need no limit of their own.</summary>
    internal static Dictionary<string,Hint> IndexHints(IEnumerable<KeyValuePair<string,object?>> items,string path="",Dictionary<string,Hint>? inherited=null,bool inside=false)
    {
        var hints=inherited==null?new Dictionary<string,Hint>(StringComparer.Ordinal):new(inherited,StringComparer.Ordinal);
        var budget=new Budget();
        foreach(var pair in items)
        {
            budget.Node(0); budget.Text(pair.Key.Length);
            string fullName=path.Length>0?path+"."+pair.Key:pair.Key;
            // The hint reads the leaf of the full name through the budgeted path parser.
            if(!inside&&HoldsString(pair.Value)) PathBudget(fullName);
            var hint=GetHint(pair.Key,pair.Value,budget); if(!hint.Media&&!hint.Audio) continue;
            var parts=Parts(fullName).ToList();
            while(parts.Count>0&&Numeric(parts[^1])) parts.RemoveAt(parts.Count-1);
            if(parts.Count>0) parts.RemoveAt(parts.Count-1);
            string parent=string.Join('.',parts); hints.TryGetValue(parent,out var previous);
            hints[parent]=new(previous.Media||hint.Media,previous.Audio||hint.Audio);
        }
        return hints;
    }
    private static bool HoldsString(object? value)=>value switch {
        string=>true,
        JsonValue json=>WireCore.S(json)!=null,
        JsonArray array=>array.Any(v=>WireCore.S(v)!=null),
        Array values=>values.Cast<object?>().Any(v=>v is string),
        _=>false
    };
    internal static (bool Media,bool Audio,bool Payload) Context(string path,Dictionary<string,Hint>? hints=null,bool media=false,bool audio=false)
    {
        hints??=[]; hints.TryGetValue("",out var root); media|=root.Media; audio|=root.Audio;
        bool payload=false,direct=false; var prefix=new List<string>();
        foreach(string part in Parts(path))
        {
            prefix.Add(part); string name=Normalize(part);
            if(!Numeric(part))
            {
                if(Metadata.Contains(name)) { media=false; audio=false; payload=false; }
                direct=AudioFields.Contains(name); audio|=direct;
                if(media&&MimePayload.Contains(name)||audio&&AudioPayload.Contains(name)) payload=true;
            }
            if(hints.TryGetValue(string.Join('.',prefix),out var hint)) { media|=hint.Media; audio|=hint.Audio; }
        }
        return (media,audio,payload||direct);
    }
    internal static string? DataUri(string value)
    {
        if(!value.StartsWith("data:",StringComparison.OrdinalIgnoreCase)) return null;
        int comma=value.IndexOf(','); if(comma<0) return null;
        string metadata=value[5..comma],payload=Uri.UnescapeDataString(value[(comma+1)..]);
        return metadata.EndsWith(";base64",StringComparison.OrdinalIgnoreCase)&&(payload.Length==0||Encoded(payload))?Omitted(payload.Length):DataOther;
    }
    // The only media predicate; path context, magic bytes and exact data URI boundaries
    // are independent rules. Stable omission markers never count as payload bytes.
    internal static string? MediaString(string value,string path="",Dictionary<string,Hint>? hints=null,bool framed=true,bool media=false,bool audio=false)
    {
        if(value==Redacted||value==FIInstrumentation.TraceConfig.RedactedValue||Full(Omission,value)) return null;
        if(framed&&DataUri(value) is {} data) return data;
        bool encoded=Encoded(value);
        if(HasMagic(value)||Context(path,hints,media,audio).Payload) return encoded?Omitted(value.Length):OtherMedia;
        return encoded&&Unrecognized.Contains(Leaf(path))&&value.Length>Threshold?Omitted(value.Length):null;
    }
    internal static string DecodeQuery(string value)=>Uri.UnescapeDataString(value.Replace('+',' '));
    internal readonly record struct QueryPair(string Name,string Separator,string Value,string DecodedName,string DecodedValue);
    internal static QueryPair[] QueryPairs(string url)
    {
        int limit=url.IndexOf('#'); if(limit<0) limit=url.Length;
        int question=url.IndexOf('?',0,limit); if(question<0) return [];
        var result=new List<QueryPair>();
        for(int start=question+1;start<=limit;)
        {
            int end=url.IndexOf('&',start,limit-start); if(end<0) end=limit;
            int equals=url.IndexOf('=',start,end-start);
            string name=url[start..(equals<0?end:equals)],value=equals<0?"":url[(equals+1)..end];
            result.Add(new(name,equals<0?"":"=",value,DecodeQuery(name),DecodeQuery(value)));
            start=end+1;
        }
        return result.ToArray();
    }
    /// <summary>One enclosing value's budget. charge, when given, also charges each text read to the budget of the span that holds
    /// the value (export emit); either running out ends the read with an exception.</summary>
    internal sealed class Budget(Action<int>? charge=null)
    {
        private int nodes=MaxNodes,characters=MaxText;
        internal void Node(int depth) { if(depth>MaxDepth||--nodes<0) throw new InvalidDataException("Privacy structure budget"); }
        internal void Text(int length)
        {
            if((characters-=length)<0) throw new InvalidDataException("Privacy text budget");
            charge?.Invoke(length);
        }
    }
}
