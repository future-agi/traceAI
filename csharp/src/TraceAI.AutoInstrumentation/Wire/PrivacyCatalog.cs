using System.Text;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace TraceAI.AutoInstrumentation.Wire;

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
    // Credential-shaped values are redacted wherever they appear in exported text,
    // independent of names. They never exempt anything.
    // The jwt shape is scanned by JwtScan.Replace (exactly equivalent to its catalog regex, in time linear in the text); every other
    // shape runs as its catalog regex. A jwt regex that differs from the one JwtScan implements runs as a regex.
    private const string JwtRegex=@"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}";
    // Each shape gives the spans it matches, left to right and not overlapping, as Regex.Matches reads them.
    private static readonly Func<string,List<(int Start,int End)>>[] ValueShapes=Credentials["value_shapes"]!.AsArray().Select<JsonNode?,Func<string,List<(int Start,int End)>>>(n=>{
        string pattern=n!["regex"]!.GetValue<string>(), flags=n["flags"]!.GetValue<string>();
        if(flags=="" && n["id"]?.GetValue<string>()=="jwt" && pattern==JwtRegex) return JwtScan.Spans;
        Regex rule=flags switch {
            ""=>Rx(ShapePattern(pattern,false)),
            "i"=>new Regex(ShapePattern(pattern,true),RegexOptions.CultureInvariant|RegexOptions.IgnoreCase,TimeSpan.FromMilliseconds(250)),
            _=>throw new InvalidDataException("Unsupported value shape flags")
        };
        return v=>rule.Matches(v).Select(m=>(m.Index,m.Index+m.Length)).ToList();
    }).ToArray();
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
    /// <summary>A catalog value shape as the reference's regular expressions read it: \s is the reference's whitespace (U+001C-U+001F
    /// included), \b is the reference's word boundary (PythonWord: Python's word characters, not .NET's), and under the i flag the letters s, i and k also match the characters that fold to them (U+017F, U+0130, U+0131,
    /// U+212A). Each change only widens what a shape matches.</summary>
    internal static string ShapePattern(string pattern,bool ignoreCase)
    {
        var result=new StringBuilder(pattern.Length+32); bool inClass=false,negated=false;
        for(int k=0;k<pattern.Length;k++)
        {
            char c=pattern[k];
            if(c=='\\'&&k+1<pattern.Length)
            {
                char next=pattern[++k];
                if(next=='s') result.Append(inClass?PrivacyText.SpaceClass:"["+PrivacyText.SpaceClass+"]");
                // The catalog's \b opens a shape before a word character (sk-, AKIA, eyJ, Bearer) or closes one after a word
                // character class: there the reference's boundary is "no word character before" or "none after", written so that
                // the engine still finds the shape's first letter before it reads the assertion.
                else if(next=='b'&&!inClass) result.Append(k==1?"\uFFFF":k==pattern.Length-1?PythonWord.NotBeforeWord:PythonWord.Boundary);
                else result.Append(c).Append(next);
                continue;
            }
            if(c=='['&&!inClass)
            {
                inClass=true; negated=k+1<pattern.Length&&pattern[k+1]=='^'; result.Append(c);
                if(negated) result.Append(pattern[++k]);
                // At the start of the class, where no '-' before them can make a range.
                else if(ignoreCase) result.Append("\\u017F\\u0130\\u0131\\u212A");
                continue;
            }
            if(c==']'&&inClass) { inClass=false; result.Append(c); continue; }
            if(ignoreCase&&!inClass&&char.ToLowerInvariant(c) is 's' or 'i' or 'k')
            {
                result.Append(char.ToLowerInvariant(c) switch { 's'=>"[sS\\u017F]", 'i'=>"[iI\\u0130\\u0131]", _=>"[kK\\u212A]" });
                continue;
            }
            result.Append(c);
        }
        return LeadingBoundary(result.ToString());
    }
    /// <summary>A shape that opens with \b (marked U+FFFF) and a word character: its first atom (a character, a class or a group) is
    /// matched first and then checked to start after no word character, so the engine searches for the atom, not the assertion.</summary>
    private static string LeadingBoundary(string pattern)
    {
        if(pattern.Length==0||pattern[0]!='\uFFFF') return pattern;
        int end=1, depth=0; bool inClass=false;
        do
        {
            char c=pattern[end];
            if(c=='\\') end++;
            else if(inClass) inClass=c!=']';
            else if(c=='[') inClass=true;
            else if(c=='(') depth++;
            else if(c==')') depth--;
            end++;
        } while(depth>0||inClass);
        string atom=pattern[1..end];
        return atom+PythonWord.NotAfterWordBefore(atom)+pattern[end..];
    }
    private static Regex Rx(string pattern)=>new(pattern,RegexOptions.CultureInvariant,TimeSpan.FromMilliseconds(250));
    private const string OmissionPattern=@"<omitted: (?:[0-9]+ base64 chars|media|data URI)>";
    private static readonly Regex Omission=Rx(@"\A"+OmissionPattern+@"\z"), SplitPath=Rx(@"[.\[\]]+");
    // Whitespace in these patterns is the reference's (PrivacyText.SpaceClass); the URL and data patterns ignore case throughout.
    private const string DataPattern="(?<![A-Za-z0-9+.\\-_:])data:[^"+PrivacyText.SpaceClass+"\"'<>\\\\]*(?:[\\r\\n]+[A-Za-z0-9+/_=\\-]+)*";
    private const string UrlPattern="(?:https?://|(?<![^"+PrivacyText.SpaceClass+"])[/?])(?:<redacted>|"+OmissionPattern+"|[^"+PrivacyText.SpaceClass+"\"<>\\\\])+";
    private static Regex Ri(string pattern)=>new(pattern,RegexOptions.CultureInvariant|RegexOptions.IgnoreCase,TimeSpan.FromSeconds(2));
    private static readonly Regex Data=Ri(DataPattern), Url=Ri(UrlPattern), ExactUrl=Ri(@"\A(?:"+UrlPattern+@")\z"),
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
    private static bool Excluded(string name)=>Exclusions.Any(e=>e.Rule.IsMatch(name)&&!e.Guards.Any(name.Contains));
    /// <summary>The catalog's name rule: the patterns, exclusions and vocabulary words per path component (an excluded component is
    /// not tested), then on the whole name. A name of more than max_depth components is not read (the whole value is replaced).</summary>
    internal static bool CredentialName(string name)
    {
        PathBudget(name);
        var parts=Parts(name,false); bool excluded=false; var context=new StringBuilder();
        foreach(string part in parts)
        {
            string folded=Normalize(part);
            if(context.Length>0) context.Append('.');
            context.Append(folded);
            if(Excluded(folded)||ContextExclusions.Any(r=>Full(r,context.ToString()))) excluded=true;
            else if(Patterns.Any(folded.Contains)||Vocabulary(part)) return true;
        }
        if(excluded) return false;
        string full=Normalize(name);
        return !Excluded(full)&&(Patterns.Any(full.Contains)||Vocabulary(name));
    }
    internal static bool QueryName(string name)=>Signed.Contains(Normalize(name))||CredentialName(name);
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
    internal static Dictionary<string,Hint> IndexHints(IEnumerable<KeyValuePair<string,object?>> items,string path="",Dictionary<string,Hint>? inherited=null)
    {
        var hints=inherited==null?new Dictionary<string,Hint>(StringComparer.Ordinal):new(inherited,StringComparer.Ordinal);
        var budget=new Budget();
        foreach(var pair in items)
        {
            budget.Node(0); budget.Text(pair.Key.Length);
            string fullName=path.Length>0?path+"."+pair.Key:pair.Key;
            // The hint reads the leaf of the full name through the budgeted path parser.
            if(HoldsString(pair.Value)) PathBudget(fullName);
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
    /// <summary>Only free text needs delimiter-limited, nonrecursive data URI scanning; a framed value that is one data URI is
    /// replaced whole.</summary>
    private static string DataText(string value,bool framed=false)
    {
        if(framed&&DataUri(value) is {} replacement) return replacement;
        return Substitute(Data,value,false,(original,_,_)=>DataUri(original)??original);
    }
    internal static string DecodeQuery(string value)=>Uri.UnescapeDataString(value.Replace('+',' '));
    internal readonly record struct QueryPair(string Name,string Separator,string Value,string DecodedName,string DecodedValue);
    internal static QueryPair[] QueryPairs(string url)=>QueryPairs(url,DecodeQuery);
    private static QueryPair[] QueryPairs(string url,Func<string,string> decode,Budget? budget=null)
    {
        int limit=url.IndexOf('#'); if(limit<0) limit=url.Length;
        int question=url.IndexOf('?',0,limit); if(question<0) return [];
        var result=new List<QueryPair>();
        for(int start=question+1;start<=limit;)
        {
            budget?.Node(0);
            int end=url.IndexOf('&',start,limit-start); if(end<0) end=limit;
            int equals=url.IndexOf('=',start,end-start);
            string name=url[start..(equals<0?end:equals)],value=equals<0?"":url[(equals+1)..end];
            result.Add(new(name,equals<0?"":"=",value,decode(name),decode(value)));
            start=end+1;
        }
        return result.ToArray();
    }
    /// <summary>The export text rules: the URL catalog and data URIs, known secrets, value shapes and the credential pair rule, in
    /// that order, then the overlap union (CloseOverlaps). A pass that does not replace known secrets (shapes: false) runs neither
    /// the shapes nor the pair rule on text that may still hold one. structured: the text is the re-dumped JSON of a structured
    /// string, whose leaves each went through the pair rule on their own, so the rule is not run over it again, and its escapes are
    /// the document's, so the joined edits do not read it. budget: the enclosing value's budget, charged for the joined-edits read
    /// and the overlap union (none when null).
    ///
    /// Joined edits (JoinedEdits): before the raw steps of a text that is not a whole URL value and not a JSON document, an escaped
    /// spelling of a registered secret that shares text with a raw replacement is replaced whole, together with that replacement, as
    /// ONE placeholder; every other text reaches the raw steps unchanged.
    ///
    /// Overlap union: every occurrence of every registered secret in the text as this call receives it (raw at every position, and
    /// escaped through the escaped-spelling view) is grouped into runs of overlapping occurrences (OverlapRuns). Each pass records
    /// its edits on the text it read (a Step), only when there is a run to close; the passes themselves run exactly as before, so
    /// the pair rule reads the names it read before. Each run is then carried through every step by position and written as ONE
    /// placeholder over its image in the result, unless one edit of some step already held the whole run.</summary>
    internal static string Text(string value,IEnumerable<string>? secrets=null,bool framed=true,bool shapes=true,bool structured=false,Budget? budget=null)
    {
        var known=Known(secrets);
        if(framed&&IsUrlValue(value)) return UrlText(value,known,shapes,budget);
        string source=value;
        SpellingView? view=null; List<SourceEdit> joined=[];
        if(!structured&&known.Length>0&&value.Contains('\\'))
        {
            // The joined-edits read is charged before the view is built; the overlap union reuses the same view.
            budget?.Text(value.Length);
            view=ReadSpelling(value,null);
            joined=JoinedEdits(value,view,known);
            value=ApplyEdits(value,joined);
        }
        var runs=OverlapRuns(source,known,budget,view);
        var joinedPairs=new List<SourceEdit>();
        if(!structured&&joined.Count>0)
        {
            var urlSpans=new List<Span>();
            Substitute(TextTokens,source,true,(original,_,start)=>{ urlSpans.Add(new(start,start+original.Length)); return original; });
            var jp=new List<SourceEdit>();
            CredentialPairs(source,urlSpans,null,jp);
            joinedPairs=SeparatorTouchedPairs(source,jp,joined.Select(e=>(e.Start,e.End)).ToList(),false);
        }
        bool recordAll=runs.Count>0||joinedPairs.Count>0;
        var steps=recordAll?new List<Step>():null;
        steps?.Add(new(joined.Select(edit=>(edit.Start,edit.End,edit.Replacement.Length)).ToList(),[]));
        string before=value;
        var written=steps==null?null:new List<(int Start,string Original,bool Url,string Replacement)>();
        value=Substitute(TextTokens,before,true,(original,url,start)=>{
            string token=original,replacement;
            if(!url) replacement=DataText(original);
            else
            {
                // Retain enclosing single quotes in prose without treating internal apostrophes as delimiters.
                string quote="";
                if(start>0&&before[start-1]=='\''&&original.EndsWith('\'')) { original=original[..^1]; quote="'"; }
                replacement=FramedUrl(original).Text+quote;
            }
            if(written!=null&&replacement!=token) written.Add((start,token,url,replacement));
            return replacement;
        });
        if(steps!=null) steps.Add(CatalogStep(before,written!));
        // Known secrets are replaced first, then the credential value shapes on the result, then the pair rule, in this one call.
        var secretRuns=SecretRuns(value,known);
        var prePairs=new List<SourceEdit>();
        var preSweep=new List<SourceEdit>();
        if(!structured&&shapes&&secretRuns.Count>0)
        {
            var pp=new List<SourceEdit>();
            CredentialPairs(value,null,null,pp);
            prePairs=SeparatorTouchedPairs(value,pp,secretRuns,false);
            if(value.Contains('\\')) preSweep=SeparatorTouchedPairs(value,SweepEdits(value),secretRuns,true);
        }
        if(steps==null&&(prePairs.Count>0||preSweep.Count>0)) steps=[];
        int pairStepStart=steps?.Count??0;
        value=ReplaceRuns(value,secretRuns,[]).Value; steps?.Add(Placeholders(secretRuns));
        if(!shapes) return CloseOverlaps(value,runs,steps);
        foreach(var shape in ValueShapes) { var matched=shape(value); value=ReplaceRuns(value,matched,[]).Value; steps?.Add(Placeholders(matched)); }
        if(structured) return CloseOverlaps(value,runs,steps);
        var pairWrites=steps==null?null:new List<(int Start,int End,int Written)>();
        value=CredentialPairs(value,null,pairWrites);
        if(steps!=null) steps.Add(new(pairWrites!,[]));
        if(steps==null) return value;
        var (closed,closeWrites)=CloseOverlapsEdits(value,runs,steps);
        value=closed;
        if(closeWrites.Count>0) steps.Add(new(closeWrites.Select(e=>(e.Start,e.End,e.Replacement.Length)).ToList(),[]));
        if(joinedPairs.Count>0)
        {
            var (jpOut,jpWrites)=ClosePairEdits(value,joinedPairs,steps,0,null);
            value=jpOut;
            if(jpWrites.Count>0) steps.Add(new(jpWrites.Select(e=>(e.Start,e.End,e.Replacement.Length)).ToList(),[]));
        }
        if(prePairs.Count>0)
        {
            var (ppOut,ppWrites)=ClosePairEdits(value,prePairs,steps,pairStepStart,null);
            value=ppOut;
            if(ppWrites.Count>0) steps.Add(new(ppWrites.Select(e=>(e.Start,e.End,e.Replacement.Length)).ToList(),[]));
        }
        if(preSweep.Count>0)
        {
            value=ClosePairEdits(value,preSweep,steps,pairStepStart,SweepEdits(value)).Value;
        }
        return value;
    }
    /// <summary>A whole URL value at a framed site: the catalog pass records by position each span it replaced; known secrets and
    /// value shapes move those spans (a span one of them overlaps is gone), and the pair rule then runs over the URL text, skipping
    /// only the spans still recorded. The skip never looks at placeholder text. The overlap union reads the raw occurrences of the
    /// value (no escaped spellings); the catalog's rewrite is one step over the whole value (CatalogStep).</summary>
    private static string UrlText(string value,string[] known,bool shapes,Budget? budget)
    {
        var runs=OverlapRuns(value,known,budget,null);
        var (url,spans)=FramedUrl(value);
        var secretRuns=SecretRuns(url,known);
        var prePairs=new List<SourceEdit>();
        if(shapes&&secretRuns.Count>0)
        {
            var pp=new List<SourceEdit>();
            CredentialPairs(url,spans,null,pp);
            prePairs=SeparatorTouchedPairs(url,pp,secretRuns,false);
        }
        var steps=(runs.Count>0||prePairs.Count>0)?new List<Step>():null;
        if(runs.Count>0)
        {
            var catalog=new List<(int Start,string Original,bool Url,string Replacement)>();
            if(url!=value) catalog.Add((0,value,true,url));
            steps!.Add(CatalogStep(value,catalog));
        }
        int pairStepStart=steps?.Count??0;
        (url,spans)=ReplaceRuns(url,secretRuns,spans); steps?.Add(Placeholders(secretRuns));
        if(!shapes) return CloseOverlaps(url,runs,steps);
        foreach(var shape in ValueShapes) { var matched=shape(url); (url,spans)=ReplaceRuns(url,matched,spans); steps?.Add(Placeholders(matched)); }
        var pairWrites=steps==null?null:new List<(int Start,int End,int Written)>();
        url=CredentialPairs(url,spans,pairWrites);
        if(steps!=null) steps.Add(new(pairWrites!,[]));
        if(steps==null) return url;
        var (closed,closeWrites)=CloseOverlapsEdits(url,runs,steps);
        url=closed;
        if(closeWrites.Count>0) steps.Add(new(closeWrites.Select(e=>(e.Start,e.End,e.Replacement.Length)).ToList(),[]));
        if(prePairs.Count>0) url=ClosePairEdits(url,prePairs,steps,pairStepStart,null).Value;
        return url;
    }
    /// <summary>The registered secrets of a snapshot that the text rules read: eight characters or more, not the placeholder,
    /// distinct, longest first (then by code point). A registry snapshot is an immutable array shared by every value of an export
    /// batch: it is prepared once, not per value.</summary>
    private static string[] Known(IEnumerable<string>? secrets)=>secrets==null?[]:secrets is string[] snapshot?Prepared.GetValue(snapshot,Prepare):Prepare(secrets.ToArray());
    /// <summary>Known secrets as the raw pass applies them: one at a time, longest first (then by code point), each occurrence of a
    /// secret in the text the earlier secrets left (never across a placeholder) replaced left to right. The spans replaced, by
    /// position, sorted and disjoint.</summary>
    private static List<(int Start,int End)> SecretRuns(string value,string[] known)
    {
        var runs=new List<(int Start,int End)>();
        if(known.Length==0||value.Length<8) return runs;
        int offset=0;
        foreach(string part in value.Split(Redacted,StringSplitOptions.None))
        {
            foreach(var (start,end) in PartRuns(part,known)) runs.Add((offset+start,offset+end));
            offset+=part.Length+Redacted.Length;
        }
        return runs;
    }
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
    private static List<(int Start,int End)> PartRuns(string part,string[] known)
    {
        var runs=new List<(int Start,int End)>();
        foreach(var secret in known)
        {
            if(part.Length<secret.Length||part.IndexOf(secret,StringComparison.Ordinal)<0) continue;
            var added=new List<(int Start,int End)>(); int segment=0;
            for(int k=0;k<=runs.Count;k++)
            {
                int segmentEnd=k<runs.Count?runs[k].Start:part.Length;
                for(int at=segment;segmentEnd-at>=secret.Length;)
                {
                    int found=part.IndexOf(secret,at,segmentEnd-at,StringComparison.Ordinal);
                    if(found<0) break;
                    added.Add((found,found+secret.Length)); at=found+secret.Length;
                }
                if(k<runs.Count) segment=runs[k].End;
            }
            if(added.Count>0) { runs.AddRange(added); runs.Sort(); }
        }
        return runs;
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
    // Source edits, unlike Rewrite.Spans, refer to the unchanged input, not positions in rendered output.
    internal readonly record struct SourceEdit(int Start,int End,string Replacement);
    private static readonly Regex SpellingMarkers=Rx("<redacted>|"+OmissionPattern);

    private sealed record SpellingView(string Text,int[] Source,int[] Blocked,List<int> Omissions)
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
            value=(value<<4)+(c<='9'?c-'0':Upper(c)-'A'+10);
        }
        return value;
    }
    private static SpellingView ReadSpelling(string text,Action<int>? escapeWindow)
    {
        var view=new StringBuilder(text.Length);
        var source=new int[text.Length+1]; var blocked=new int[text.Length+1];
        var omissions=new List<int>();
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
                if(text[i+1]=='o') omissions.Add(i);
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
        return new(view.ToString(),source,blocked,omissions);
    }

    // Only ask for the catalog's userinfo and query writes. Its percent-read decides the name/value;
    // the positions below advance over the *un-percent-decoded* token in the recognition view. A null budget charges nothing
    // (the joined edits and the catalog step read a token as the reference reads it there, without a charge).
    private static IEnumerable<SourceEdit> SpellingUrlEdits(string token,Budget? budget)
    {
        var (target,_,_)=Partition(token,'#');
        int q=target.IndexOf('?');
        var (scheme,end)=UserInfo(q<0?target:target[..q]);
        if(end>0) yield return new(scheme,end-1,Redacted);
        if(q<0) yield break;
        var pairs=QueryPairs(token,PrivacyText.UnquotePlus,budget);
        var hints=IndexHints(pairs.Where(p=>p.Separator.Length!=0).Select(p=>new KeyValuePair<string,object?>(p.DecodedName,p.DecodedValue)));
        int position=q+1;
        questionNames=null;
        try
        {
            foreach(var pair in pairs)
            {
                PathBudget(pair.DecodedName);
                int value=position+pair.Name.Length+pair.Separator.Length,last=value+pair.Value.Length;
                position=last+1;
                if(last==value) continue;
                if(QuestionName(pair.Name)) yield return new(value,last,Redacted);
                else if(MediaString(pair.DecodedValue,pair.DecodedName,hints) is {} media) yield return new(value,last,media);
                else if(SecondQuestionCut(pair.Value) is var cut&&cut>=0&&value+cut<last) yield return new(value+cut,last,Redacted);
            }
        }
        finally { questionNames=null; }
    }

    /// <summary>Read one logical key or leaf, never the enclosing document syntax. Budgets belong to the enclosing value;
    /// propagate exhaustion so a native JSON object cannot publish a partially checked set of members.</summary>
    internal static List<SourceEdit> EscapedSpellingEdits(string text,string[] snapshot,Budget budget,Action<int>? escapeWindow=null)
    {
        if(!text.Contains('\\')) return [];
        budget.Text(text.Length);
        var view=ReadSpelling(text,escapeWindow);
        var known=Prepared.GetValue(snapshot,Prepare);
        var secrets=SecretSpans(view.Text,known,view.Allows).Select(s=>new SourceEdit(view.Source[s.Start],view.Source[s.End],Redacted));
        var urls=new List<SourceEdit>(); int omission=0;
        foreach(var (start,stop,url) in ScanText(TextTokens,view.Text,true))
        {
            if(!url) continue;
            int end=stop;
            if(start>0&&view.Text[start-1]=='\''&&view.Text[end-1]=='\'') end--;
            if(view.Source[end]-view.Source[start]==end-start) continue;
            foreach(var edit in SpellingUrlEdits(view.Text[start..end],budget))
            {
                int first=view.Source[start+edit.Start],last=view.Source[start+edit.End];
                while(omission<view.Omissions.Count&&view.Omissions[omission]<first) omission++;
                if(omission<view.Omissions.Count) last=Math.Min(last,view.Omissions[omission]);
                if(last>first) urls.Add(new(first,last,edit.Replacement));
            }
        }
        return MergeEdits(secrets,urls);
    }

    /// <summary>The sweep (Sweep, not in a document) on text: its output, and its writes as source edits on this same text, in
    /// order, so that a caller can merge them with the escaped-spelling edits read on the same text and write both once.</summary>
    internal static string SweepWrites(string text,out List<SourceEdit> writes)
    {
        var rewrites=new List<(int Start,int End,int Written)>();
        string swept=text.IndexOf('\\')<0?text:Pairs(text,null,rewrites,true);
        // The sweep writes only the placeholder.
        writes=rewrites.Select(r=>new SourceEdit(r.Start,r.End,Redacted)).ToList();
        return swept;
    }

    // Inputs are in source order (including the sweep's zero-width writes). Merge overlapping coverage,
    // not adjacent occurrences; an overlap with conflicting replacements becomes one placeholder.
    internal static List<SourceEdit> MergeEdits(IEnumerable<SourceEdit> left,IEnumerable<SourceEdit> right)
    {
        var result=new List<SourceEdit>();
        using var a=left.GetEnumerator(); using var b=right.GetEnumerator();
        bool moreA=a.MoveNext(),moreB=b.MoveNext();
        while(moreA||moreB)
        {
            bool takeA=!moreB||moreA&&(a.Current.Start<b.Current.Start||a.Current.Start==b.Current.Start&&a.Current.End<=b.Current.End);
            var edit=takeA?a.Current:b.Current;
            if(takeA) moreA=a.MoveNext(); else moreB=b.MoveNext();
            if(result.Count==0||edit.Start>=result[^1].End) result.Add(edit);
            else
            {
                var prior=result[^1];
                result[^1]=new(prior.Start,Math.Max(prior.End,edit.End),prior.Replacement==edit.Replacement?prior.Replacement:Redacted);
            }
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
    // ---- Joined edits and the overlap union -------------------------------------------------------------------------------
    private static readonly Regex OmissionMarkers=Rx(OmissionPattern);
    /// <summary>The joined edits of a text before its raw steps (Text: not a whole URL value, not a JSON document), as sorted,
    /// disjoint source edits that each write the placeholder. Three sets are read on this same text: the escaped runs (the view's
    /// registered-secret matches, with the escaped-spelling decoder, boundaries and secret filter, whose source holds at least one
    /// escape; overlapping ones coalesced), the raw secret runs (SecretRuns), and the URL catalog's userinfo and sensitive query
    /// value edits (SpellingUrlEdits) of each URL token that an escaped run overlaps (enclosing single quotes and omission markers
    /// handled as in EscapedSpellingEdits). They merge by position (overlap joins, touching stays apart); each merged group that
    /// holds an escaped run and a raw replacement is returned, and nothing else, so an escaped run that no raw replacement
    /// overlaps is left to the escaped-spelling edits at export. The caller charges the read and builds the view.</summary>
    private static List<SourceEdit> JoinedEdits(string text,SpellingView view,string[] known)
    {
        var escaped=SecretSpans(view.Text,known,(i,j)=>view.Allows(i,j)&&view.Source[j]-view.Source[i]>j-i)
            .Select(s=>(Start:view.Source[s.Start],End:view.Source[s.End])).ToList();
        if(escaped.Count==0) return [];
        var raw=SecretRuns(text,known);
        List<int>? omissions=null;
        foreach(var (start,stop,url) in ScanText(TextTokens,text,true))
        {
            if(!url||!escaped.Any(run=>run.Start<stop&&start<run.End)) continue;
            int end=stop;
            if(start>0&&text[start-1]=='\''&&text[end-1]=='\'') end--;
            omissions??=OmissionMarkers.Matches(text).Select(m=>m.Index).ToList();
            foreach(var edit in SpellingUrlEdits(text[start..end],null))
            {
                if(edit.Start>=edit.End) continue;
                int first=start+edit.Start,last=start+edit.End;
                foreach(int marker in omissions) if(first<=marker&&marker<last) { last=marker; break; }
                if(last>first) raw.Add((first,last));
            }
        }
        var items=escaped.Select(run=>(run.Start,run.End,Escaped:true)).Concat(raw.Select(run=>(run.Start,run.End,Escaped:false)))
            .OrderBy(item=>item.Start).ThenBy(item=>item.End).ThenBy(item=>item.Escaped).ToList();
        var merged=new List<(int Start,int End,bool Escaped,bool Raw)>();
        foreach(var (first,last,isEscaped) in items)
        {
            if(merged.Count>0&&first<merged[^1].End)
            {
                var held=merged[^1];
                merged[^1]=(held.Start,Math.Max(held.End,last),held.Escaped||isEscaped,held.Raw||!isEscaped);
            }
            else merged.Add((first,last,isEscaped,!isEscaped));
        }
        return merged.Where(group=>group.Escaped&&group.Raw).Select(group=>new SourceEdit(group.Start,group.End,Redacted)).ToList();
    }
    /// <summary>The runs of overlapping registered-secret occurrences in text (as Text receives it) that the overlap union closes,
    /// sorted: maximal groups of overlapping occurrences (runs that only touch stay apart) that hold at least one raw occurrence.
    /// Raw occurrences: each secret at every position (overlapping and self-overlapping matches included), except one that holds a
    /// character of a placeholder already in the text (placeholders found left to right, without overlap). Escaped occurrences, with
    /// view (the escaped-spelling view of this same text): each secret at every position of the view, except a match that holds a
    /// boundary, kept only when its source holds at least one escape; its source interval is the occurrence. A run of escaped
    /// occurrences alone is left to the escaped-spelling edits at export.
    ///
    /// A snapshot with no secret of eight characters or more reads nothing. The read is charged to budget (the text's length)
    /// exactly when one of the returned runs holds two or more occurrences, once per text.</summary>
    private static List<(int Start,int End)> OverlapRuns(string text,string[] known,Budget? budget,SpellingView? view)
    {
        var runs=new List<(int Start,int End)>();
        if(known.Length==0) return runs;
        var held=new List<int>();
        for(int found=text.IndexOf(Redacted,StringComparison.Ordinal);found>=0;found=text.IndexOf(Redacted,found+Redacted.Length,StringComparison.Ordinal)) held.Add(found);
        // At each start: the furthest end, the number of occurrences, and whether one of them is raw.
        int[]? reach=null,count=null; bool[]? raw=null;
        void Add(int start,int end,bool isRaw)
        {
            reach??=new int[text.Length]; count??=new int[text.Length]; raw??=new bool[text.Length];
            reach[start]=Math.Max(reach[start],end); count[start]++; raw[start]|=isRaw;
        }
        foreach(string secret in known)
            for(int at=text.IndexOf(secret,StringComparison.Ordinal);at>=0;at=text.IndexOf(secret,at+1,StringComparison.Ordinal))
            {
                int end=at+secret.Length;
                // The first placeholder that ends after at; the occurrence is kept when there is none or it starts at or after end.
                int k=held.BinarySearch(at-Redacted.Length+1); if(k<0) k=~k;
                if(k==held.Count||held[k]>=end) Add(at,end,true);
            }
        if(view!=null)
            foreach(string secret in known)
                for(int at=view.Text.IndexOf(secret,StringComparison.Ordinal);at>=0;at=view.Text.IndexOf(secret,at+1,StringComparison.Ordinal))
                {
                    int end=at+secret.Length;
                    if(view.Allows(at,end)&&view.Source[end]-view.Source[at]>end-at) Add(view.Source[at],view.Source[end],false);
                }
        if(reach==null) return runs;
        bool charge=false;
        for(int i=0;i<reach.Length;)
        {
            if(reach[i]==0) { i++; continue; }
            int start=i,end=reach[i],occurrences=0; bool hasRaw=false;
            while(i<end)
            {
                if(reach[i]>0) { end=Math.Max(end,reach[i]); occurrences+=count![i]; hasRaw|=raw![i]; }
                i++;
            }
            if(!hasRaw) continue;
            runs.Add((start,end)); charge|=occurrences>=2;
        }
        if(charge) budget?.Text(text.Length);
        return runs;
    }
    /// <summary>One pass's edits on the text it read: sorted, disjoint (start, end, written length) in that text, applying them gives
    /// the pass's result. Opaque: the spans of catalog rewrites whose positions are not known (CatalogStep).</summary>
    private sealed record Step(List<(int Start,int End,int Written)> Edits,List<(int Start,int End)> Opaque);
    /// <summary>A pass that wrote the placeholder over each run (the raw pass, a value shape).</summary>
    private static Step Placeholders(List<(int Start,int End)> runs)=>new(runs.Select(run=>(run.Start,run.End,Redacted.Length)).ToList(),[]);
    /// <summary>The URL and data URI catalog's rewrites of text as one step. written holds each rewritten token (start, original,
    /// whether it is a URL, replacement), in order. A token's edits are exact when they are known by position: a URL token whose
    /// userinfo and sensitive query value edits (SpellingUrlEdits, an enclosing closing single quote outside the token) write exactly
    /// the catalog's replacement gives those edits, and a token the catalog replaced whole with the placeholder or an omission
    /// marker gives one edit over the token. Any other rewrite (a URL path or fragment pair, a data URI inside a query value,
    /// anything else whose positions are not recorded) is one edit over the whole token, listed as opaque too.</summary>
    private static Step CatalogStep(string text,List<(int Start,string Original,bool Url,string Replacement)> written)
    {
        var edits=new List<(int Start,int End,int Written)>(); var opaque=new List<(int Start,int End)>();
        foreach(var (start,original,url,full) in written)
        {
            int closing=url&&start>0&&text[start-1]=='\''&&original.EndsWith('\'')?1:0;
            int end=start+original.Length-closing;
            string replacement=full[..(full.Length-closing)];
            if(url)
            {
                string core=original[..(original.Length-closing)];
                var (rewritten,_,fine)=FramedUrlWithEdits(core);
                if(rewritten==replacement&&ApplyEdits(core,fine)==replacement)
                {
                    foreach(var edit in fine) edits.Add((start+edit.Start,start+edit.End,edit.Replacement.Length));
                    continue;
                }
            }
            edits.Add((start,end,replacement.Length));
            if(!Full(SpellingMarkers,replacement)) opaque.Add((start,end));
        }
        return new(edits,opaque);
    }
    /// <summary>The index of the last edit whose start is at or before position, or -1.</summary>
    private static int LastAtOrBefore(List<(int Start,int End,int Written)> edits,int position)
    {
        int low=0,high=edits.Count;
        while(low<high) { int middle=(low+high)/2; if(edits[middle].Start<=position) low=middle+1; else high=middle; }
        return low-1;
    }
    /// <summary>The image of each non-empty span of a text in the text the sorted, disjoint edits write from it: the smallest span of
    /// the written text that holds every character the span's characters became. A span end inside an edit's source moves to that
    /// edit's written start (a start) or written end (an end); every other position moves by the length change of the edits before
    /// it. An edit that writes at a position without reading (start == end) is inside an image only when the span holds the
    /// characters on both sides of that position.</summary>
    private static List<(int Start,int End)> MapSpans(List<(int Start,int End)> spans,List<(int Start,int End,int Written)> edits)
    {
        if(edits.Count==0) return spans;
        var shifts=new int[edits.Count+1];
        for(int k=0;k<edits.Count;k++) shifts[k+1]=shifts[k]+edits[k].Written-(edits[k].End-edits[k].Start);
        int Image(int position,bool isEnd)
        {
            int character=isEnd?position-1:position;
            int k=LastAtOrBefore(edits,character);
            if(k>=0&&character<edits[k].End) return edits[k].Start+shifts[k]+(isEnd?edits[k].Written:0);
            return character+shifts[k+1]+(isEnd?1:0);
        }
        return spans.Select(span=>(Image(span.Start,false),Image(span.End,true))).ToList();
    }
    /// <summary>The overlap union, after every step of Text: each run (OverlapRuns, on the text Text received) becomes ONE
    /// placeholder in value, and nothing outside the runs' images changes. Each run is carried through every step by position
    /// (MapSpans), so its image holds exactly what its characters became; it is written as one placeholder over its image unless at
    /// some step one edit's source holds the whole run (the run is then inside that edit's placeholder, omission marker or quoted
    /// placeholder). A run that overlaps an opaque catalog edit is never kept at that step: its image then widens to the whole
    /// written token (the URL or data URI token, or the whole URL value), which becomes one placeholder together with the rest of
    /// the run. Images that overlap are written as one placeholder; images that touch stay apart.</summary>
    private static string CloseOverlaps(string value,List<(int Start,int End)> runs,List<Step>? steps)
        =>CloseOverlapsEdits(value,runs,steps).Value;
    private static (string Value,List<SourceEdit> Writes) CloseOverlapsEdits(string value,List<(int Start,int End)> runs,List<Step>? steps)
    {
        if(runs.Count==0||steps==null) return (value,[]);
        var spans=runs; var keep=new bool[spans.Count];
        foreach(var step in steps)
        {
            var edits=step.Edits;
            for(int i=0;i<spans.Count;i++)
            {
                var (start,end)=spans[i];
                if(step.Opaque.Any(o=>o.Start<end&&start<o.End)) continue;
                int k=LastAtOrBefore(edits,start);
                if(k>=0&&edits[k].Start<=start&&end<=edits[k].End&&edits[k].Written>=Redacted.Length) keep[i]=true;
            }
            spans=MapSpans(spans,edits);
        }
        var writes=new List<SourceEdit>();
        for(int i=0;i<spans.Count;i++)
        {
            var (start,end)=spans[i];
            if(keep[i]||start>=end) continue;
            if(writes.Count>0&&start<writes[^1].End) writes[^1]=writes[^1] with { End=Math.Max(writes[^1].End,end) };
            else writes.Add(new(start,end,Redacted));
        }
        writes.RemoveAll(w=>w.End-w.Start==Redacted.Length&&string.CompareOrdinal(value,w.Start,Redacted,0,Redacted.Length)==0);
        return (ApplyEdits(value,writes),writes);
    }
    private static (string Value,List<SourceEdit> Writes) ClosePairEdits(string value,List<SourceEdit> pairEdits,List<Step> steps,int fromStep,List<SourceEdit>? covered)
    {
        if(pairEdits.Count==0) return (value,[]);
        var spans=pairEdits.Select(e=>(e.Start,e.End)).ToList();
        var reps=pairEdits.Select(e=>e.Replacement).ToArray();
        var keep=new bool[spans.Count];
        var touched=new bool[spans.Count];
        for(int s=fromStep;s<steps.Count;s++)
        {
            var step=steps[s];
            var edits=step.Edits;
            if(edits.Count==0) continue;
            for(int i=0;i<spans.Count;i++)
            {
                if(keep[i]) continue;
                var (start,end)=spans[i];
                if(step.Opaque.Any(o=>o.Start<end&&start<o.End)) { touched[i]=true; continue; }
                int k=LastAtOrBefore(edits,start);
                if(k>=0&&edits[k].Start<=start&&end<=edits[k].End) { keep[i]=true; continue; }
                if((k>=0&&edits[k].End>start)||(k+1<edits.Count&&edits[k+1].Start<end)) touched[i]=true;
            }
            spans=MapSpans(spans,edits);
        }
        if(covered!=null&&covered.Count>0)
        {
            var covEdits=covered.Select(e=>(e.Start,e.End,e.Replacement.Length)).ToList();
            for(int i=0;i<spans.Count;i++)
            {
                if(keep[i]) continue;
                var (start,end)=spans[i];
                int k=LastAtOrBefore(covEdits,start);
                if(k>=0&&covEdits[k].Start<=start&&end<=covEdits[k].End) keep[i]=true;
            }
        }
        var writes=new List<SourceEdit>();
        for(int i=0;i<spans.Count;i++)
        {
            var (start,end)=spans[i];
            if(keep[i]||start>=end) continue;
            string written=touched[i]?Redacted:reps[i];
            if(writes.Count>0&&start<writes[^1].End) writes[^1]=writes[^1] with { End=Math.Max(writes[^1].End,end), Replacement=Redacted };
            else writes.Add(new(start,end,written));
        }
        writes.RemoveAll(w=>w.End-w.Start==w.Replacement.Length&&string.CompareOrdinal(value,w.Start,w.Replacement,0,w.Replacement.Length)==0);
        return (ApplyEdits(value,writes),writes);
    }
    /// <summary>One enclosing value's budget. charge, when given, also charges each text read to the budget of the span that holds
    /// the value (export emit); either running out ends the read with an exception.</summary>
    internal sealed class Budget(Action<int>? charge=null)
    {
        private int nodes=MaxNodes,characters=MaxText;
        /// <summary>A budget that a top-level string's own text was already charged to, as the enclosing value's budget is when a
        /// structure is scrubbed (the charge itself never throws; a later read does once the budget is out).</summary>
        internal static Budget Charged(int length) { var budget=new Budget(); budget.characters-=length; return budget; }
        internal void Node(int depth) { if(depth>MaxDepth||--nodes<0) throw new InvalidDataException("Privacy structure budget"); }
        internal void Text(int length)
        {
            if((characters-=length)<0) throw new InvalidDataException("Privacy text budget");
            charge?.Invoke(length);
        }
    }
    internal static JsonNode? Scrub(JsonNode? value,string path="",Dictionary<string,Hint>? hints=null,IEnumerable<string>? secrets=null,bool framed=true,Budget? budget=null,int depth=0,bool media=false,bool audio=false,bool shapes=true)
    {
        budget??=new(); budget.Node(depth);
        if(CredentialName(path)) return JsonValue.Create(Redacted);
        if(value is JsonObject obj)
        {
            budget.Text(obj.Sum(p=>p.Key.Length));
            hints=IndexHints(obj.Select(p=>new KeyValuePair<string,object?>(p.Key,p.Value)),path,hints);
            var result=new JsonObject();
            foreach(var pair in obj)
            {
                string child=path.Length>0?path+"."+pair.Key:pair.Key;
                // Preserve the pre-S6 embedding-vector export policy. This is not
                // a credential/media recognition list and never affects harvesting.
                var cleaned=pair.Key.ToLowerInvariant() is "embedding" or "embeddings" && pair.Value is JsonObject or JsonArray
                    ?JsonValue.Create(Redacted):Scrub(pair.Value,child,hints,secrets,true,budget,depth+1,media,audio,shapes);
                string key=MapKey(pair.Key,secrets,shapes,budget);
                // Two keys that are one after scrubbing: one key is kept, in the first one's place, and its value is the placeholder.
                result[key]=result.ContainsKey(key)?JsonValue.Create(Redacted):cleaned;
            }
            return result;
        }
        var context=Context(path,hints,media,audio);
        if(value is JsonArray array)
        {
            if(context.Payload&&array.Count>0&&array.All(IsNumberOrBool)) return JsonValue.Create(OtherMedia);
            var result=new JsonArray();
            for(int i=0;i<array.Count;i++) result.Add(Scrub(array[i],path+"."+i,hints,secrets,true,budget,depth+1,media,audio,shapes));
            return result;
        }
        if(WireCore.S(value) is not {} text) return value!=null&&context.Payload?JsonValue.Create(OtherMedia):value?.DeepClone();
        budget.Text(text.Length);
        return JsonValue.Create(String(text,path,hints,secrets,framed,budget,depth,media,audio,shapes));
    }
    /// <summary>A map key goes through the export rules of a string value at a framed site that need no context: a whole data URI
    /// or magic-byte media value, then the URL catalog and data URIs, known secrets, value shapes and the pair rule (with the joined
    /// edits and the overlap union, charged to the enclosing value's budget).</summary>
    internal static string MapKey(string name,IEnumerable<string>? secrets,bool shapes=true,Budget? budget=null)
    {
        if(MediaString(name,"",null,true) is {} media) return media;
        return Text(name,secrets,true,shapes,false,budget);
    }
    private static bool IsNumberOrBool(JsonNode? value)=>value is JsonValue scalar&&(scalar.GetValueKind() is System.Text.Json.JsonValueKind.Number or System.Text.Json.JsonValueKind.True or System.Text.Json.JsonValueKind.False);
    internal static string String(string value,string path="",Dictionary<string,Hint>? hints=null,IEnumerable<string>? secrets=null,bool framed=true,Budget? budget=null,int depth=0,bool media=false,bool audio=false,bool shapes=true)
    {
        if(CredentialName(path)) return Redacted;
        if(MediaString(value,path,hints,framed,media,audio) is {} replacement) return replacement;
        // A string scrubbed on its own (no enclosing value's budget) reads the text rules with a budget its own text was already
        // charged to, as a structure's string is (Scrub charges it before calling here).
        var textBudget=budget??Budget.Charged(value.Length);
        string trimmed=PrivacyText.TrimStart(value); bool structured=false;
        if(trimmed.Length>0&&trimmed[0] is '{' or '[')
        {
            // Invalid/deep serialized JSON fails closed at S1 rather than being treated as prose.
            var parsed=JsonNode.Parse(value); var context=Context(path,hints,media,audio);
            structured=parsed is JsonObject or JsonArray;
            var clean=Scrub(parsed,"",null,secrets,true,budget,depth+1,context.Media,context.Audio,shapes);
            // Re-dumped as the reference writes JSON text; each leaf went through the pair rule on its own.
            if(!JsonNode.DeepEquals(parsed,clean)) value=PrivacyText.Dumps(clean);
        }
        return Text(value,secrets,framed,shapes,structured,textBudget);
    }
}
