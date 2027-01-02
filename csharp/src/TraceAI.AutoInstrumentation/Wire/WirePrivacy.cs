using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace TraceAI.AutoInstrumentation.Wire;

/// <summary>Shared by the parser and exporter, so derived content cannot bypass scrubbing.</summary>
internal static class WirePrivacy
{
    internal const string Redacted="<redacted>";
    // Message is virtual. Read only the BCL's stored text, never an application's
    // override (including overrides nested inside AggregateException.Message).
    internal static string ErrorMessage(Exception error)=>RuntimeLayout.ExceptionMessage?.GetValue(error) as string??error.GetType().Name;
    /// <summary>Every value under this name is replaced. The newer names (pass, pin, pwd, passphrase, passcode) are not among them: they are
    /// decided together with their value (HidesValue).</summary>
    internal static bool CredentialKey(string key)=>PrivacyCatalog.CredentialName(key);
    /// <summary>The value is a credential under this name. Only such a value is learned from a request: {"pass": "The answer is right."}
    /// must not hide that sentence in every later span. user: a user name stands next to it.</summary>
    internal static bool HidesValue(string key,string value,bool user=false)=>CredentialKey(key)||CredentialRule.Leaf(value,key,user);
    internal static string[] HeaderSecrets(IEnumerable<KeyValuePair<string,string>> headers) => headers
        .Where(h=>HidesValue(h.Key,h.Value.Trim(' ','\t'))).SelectMany(h=>PrivacyCatalog.Leaf(h.Key).EndsWith("authorization",StringComparison.Ordinal)
            ?new[] { h.Value.Trim(' ','\t'),AfterScheme(h.Value.Trim(' ','\t')) }:new[] { h.Value.Trim(' ','\t') })
        .Where(s=>s.Length>=8).Distinct().OrderByDescending(s=>s.Length).ToArray();
    // Learn both the encoded and decoded query values: providers can echo either.
    // Overflow is reported on the observation, never encoded as a fake credential.
    internal static string[] QuerySecrets(string? url,RequestData? observation=null)
    {
        var secrets=new HashSet<string>(StringComparer.Ordinal);
        try
        {
            if(url==null) return [];
            if(url.Length>PrivacyCatalog.MaxText) throw new InvalidDataException("Credential query budget");
            var pairs=PrivacyCatalog.QueryPairs(url);
            if(pairs.Length>4096) throw new InvalidDataException("Credential query budget");
            bool user=pairs.Any(pair=>pair.DecodedValue.Length>0&&CredentialRule.IsUserName(pair.DecodedName));
            foreach(var pair in pairs)
            {
                if(pair.Separator.Length==0||!PrivacyCatalog.SignedName(pair.DecodedName)&&!HidesValue(pair.DecodedName,pair.DecodedValue,user)) continue;
                string raw=pair.Value,decoded=pair.DecodedValue;
                if(raw.Length>KnownSecrets.MaxLength||decoded.Length>KnownSecrets.MaxLength) throw new InvalidDataException("Credential value budget");
                if(raw.Length>=8) secrets.Add(raw);
                if(decoded.Length>=8) secrets.Add(decoded);
                if(secrets.Count>128) throw new InvalidDataException("Credential query budget");
            }
        }
        catch { if(observation!=null) observation.CredentialDiscoveryIncomplete=true; }
        return secrets.OrderByDescending(s=>s.Length).ToArray();
    }
    internal static string[] RequestSecrets(RequestData request,ReadOnlyMemory<byte>? buffered=null)
    {
        var secrets=new HashSet<string>(StringComparer.Ordinal);
        try
        {
            int remaining=PrivacyCatalog.MaxNodes,characters=PrivacyCatalog.MaxText;
            void Add(string secret)
            {
                if(secret.Length<8) return;
                if(secret.Length>4096 || (secrets.Add(secret) && secrets.Count>128)) throw new InvalidDataException("Credential budget");
            }
            void TextBudget(string text)
            { if((characters-=text.Length)<0) throw new InvalidDataException("Credential text budget"); }
            void Collect(JsonNode? node,int depth,string path="",bool user=false)
            {
                if(depth>PrivacyCatalog.MaxDepth || --remaining<0) throw new InvalidDataException("Credential traversal budget");
                if(node is JsonObject obj)
                {
                    user=obj.Any(member=>CredentialRule.IsUserName(member.Key)&&WireCore.S(member.Value) is { Length:>0 } name&&!name.Contains(' '));
                    foreach(var (key,value) in obj)
                    {
                        TextBudget(key);
                        Collect(value,depth+1,path.Length>0?path+"."+key:key,user);
                    }
                }
                else if(node is JsonArray array) for(int i=0;i<array.Count;i++) Collect(array[i],depth+1,path+"."+i,user);
                else if(WireCore.S(node) is {} text)
                {
                    TextBudget(text);
                    if(HidesValue(path,text,user)) Add(text);
                    else Nested(text,path,depth);
                }
            }
            // JSON written in a string of the request. A text that is none ("[INST] Hello"), repeats a name or is very deep is a text like
            // any other: the credential rule reads it when it is exported, and the rest of the request is still learned from.
            void Nested(string text,string path,int depth)
            {
                if(depth<PrivacyCatalog.MaxDepth && text.AsSpan().TrimStart() is ['{' or '[',..] && JsonPart.Parse(text,0,()=>{ if(--remaining<0) throw new InvalidDataException("Credential traversal budget"); },out _) is {} root)
                    Part(root,path,depth+1,false);
            }
            void Part(JsonPart part,string path,int depth,bool user)
            {
                if(part.Kind=='{')
                {
                    user=part.Names.Where((name,i)=>part.Items[i] is { Kind:'"',Text.Length:>0 } item&&!item.Text.Contains(' ')&&CredentialRule.IsUserName(name.Text)).Any();
                    for(int i=0;i<part.Items.Count;i++) Part(part.Items[i],path.Length>0?path+"."+part.Names[i].Text:part.Names[i].Text,depth,user);
                }
                else if(part.Kind=='[') for(int i=0;i<part.Items.Count;i++) Part(part.Items[i],path+"."+i,depth,user);
                else if(part.Kind=='"')
                {
                    TextBudget(part.Text);
                    if(PrivacyCatalog.PatternName(path)||CredentialRule.Leaf(part.Text,path,user)) Add(part.Text);
                    else Nested(part.Text,path,depth);
                }
            }
            foreach(string secret in HeaderSecrets(request.Headers).Concat(QuerySecrets(request.Url,request))) Add(secret);
            // A parsed multipart body is represented by its bounded text fields.
            // Never inspect file bytes (or charge their size to credential work).
            if(buffered.HasValue || request.Body!=null && request.Fields==null)
            {
                ReadOnlyMemory<byte> body=buffered??request.Body!;
                if(body.Length>4*1024*1024) throw new InvalidDataException("Credential body budget");
                if(PrivacyJson(Encoding.UTF8.GetString(body.Span)) is {} node) Collect(node,0);
            }
            bool named=request.Fields?.Any(pair=>pair.Value.Length>0&&CredentialRule.IsUserName(pair.Key))==true;
            foreach(var pair in request.Fields??[])
            {
                if(--remaining<0) throw new InvalidDataException("Credential field budget");
                TextBudget(pair.Key); TextBudget(pair.Value);
                if(HidesValue(pair.Key,pair.Value,named)) Add(pair.Value);
                else Nested(pair.Value,pair.Key,0);
            }
        }
        catch { request.CredentialDiscoveryIncomplete=true; }
        // Keep already discovered credentials available to later echoes. An exhausted
        // request walk is not a registry failure: never register a fabricated secret
        // that permanently disables every unrelated span and resource in the process.
        return secrets.OrderByDescending(s=>s.Length).ToArray();
    }
    internal static bool ObserveField(string name,string value,bool complete=true)
    {
        // Publish fields as soon as the real-send parser sees them, including
        // duplicate names that a later part can overwrite. No response/span is
        // needed before unrelated telemetry gets the same process-wide protection.
        if(!complete && HidesValue(name,value)) return true;
        var request=new RequestData { Fields=new() { [name]=value } };
        KnownSecrets.Register(RequestSecrets(request));
        return request.CredentialDiscoveryIncomplete;
    }
    private static string AfterScheme(string value)
    { int split=value.IndexOfAny([' ','\t']); return split<0?value:value[(split+1)..].Trim(); }
    internal const int MaxAttributeNodes=4096;
    internal static object Scrub(object value,IEnumerable<string>? secrets=null,string path="",Dictionary<string,PrivacyCatalog.Hint>? hints=null,bool framed=true,bool shapes=true)
    {
        try
        {
            int remaining=MaxAttributeNodes,characters=4*1024*1024;
            Inspect(value,0,new HashSet<object>(ReferenceEqualityComparer.Instance),ref remaining,ref characters);
            remaining=MaxAttributeNodes;
            return ScrubValue(value,secrets,0,new HashSet<object>(ReferenceEqualityComparer.Instance),ref remaining,path,hints,framed,shapes)!;
        }
        catch { return Redacted; }
    }
    // Preflight before copying or rendering: shared references to a large string
    // must not multiply into gigabytes of temporary sanitized output. Only closed
    // framework containers are inspected, never an application's enumerable/getter.
    private static void Inspect(object? value,int depth,HashSet<object> ancestors,ref int nodes,ref int characters)
    {
        if(depth>=64 || --nodes<0) throw new InvalidDataException("Privacy value budget");
        if(value is string text)
        { if((characters-=text.Length)<0) throw new InvalidDataException("Privacy text budget"); }
        else if(value is byte[]) return;
        else if(value is Array array)
        {
            if(array.Length>nodes || !ancestors.Add(array)) throw new InvalidDataException("Privacy array budget");
            try { foreach(var item in array) Inspect(item,depth+1,ancestors,ref nodes,ref characters); }
            finally { ancestors.Remove(array); }
        }
        else if(value is JsonElement element)
        {
            if(element.ValueKind==JsonValueKind.Object)
                foreach(var property in element.EnumerateObject())
                {
                    if((characters-=property.Name.Length)<0) throw new InvalidDataException("Privacy key budget");
                    Inspect(property.Value,depth+1,ancestors,ref nodes,ref characters);
                }
            else if(element.ValueKind==JsonValueKind.Array)
            {
                if(element.GetArrayLength()>nodes) throw new InvalidDataException("Privacy JSON array budget");
                foreach(var item in element.EnumerateArray()) Inspect(item,depth+1,ancestors,ref nodes,ref characters);
            }
            else if(element.ValueKind==JsonValueKind.String && (characters-=element.GetString()!.Length)<0) throw new InvalidDataException("Privacy JSON text budget");
        }
        else if(value is JsonNode node && node.GetType().Assembly==typeof(JsonNode).Assembly)
        {
            if(node is JsonObject obj) foreach(var pair in obj)
            {
                if((characters-=pair.Key.Length)<0) throw new InvalidDataException("Privacy key budget");
                Inspect(pair.Value,depth+1,ancestors,ref nodes,ref characters);
            }
            else if(node is JsonArray items)
            {
                if(items.Count>nodes) throw new InvalidDataException("Privacy JSON array budget");
                foreach(var item in items) Inspect(item,depth+1,ancestors,ref nodes,ref characters);
            }
            else if(node is JsonValue scalar)
            {
                if(scalar.TryGetValue<string>(out var str) && (characters-=str.Length)<0) throw new InvalidDataException("Privacy JSON text budget");
                if(scalar.TryGetValue<JsonElement>(out var json)) Inspect(json,depth+1,ancestors,ref nodes,ref characters);
            }
        }
    }
    private static object? ScrubValue(object? value,IEnumerable<string>? secrets,int depth,HashSet<object> ancestors,ref int remaining,
        string path,Dictionary<string,PrivacyCatalog.Hint>? hints,bool framed=true,bool shapes=true)
    {
        if(depth>PrivacyCatalog.MaxDepth || --remaining<0) throw new InvalidDataException("Privacy traversal limit");
        if(CredentialKey(path)) return Redacted;
        if(value is Array array && value is not byte[])
        {
            if(array.Rank!=1||array.Length>remaining||!ancestors.Add(array)) throw new InvalidDataException("Privacy array limit");
            try
            {
                if(PrivacyCatalog.Context(path,hints).Payload&&array.Length>0&&array.Cast<object?>().All(IsNumericOrBool)) return PrivacyCatalog.OtherMedia;
                var values=new object?[array.Length]; bool sameType=true;
                for(int i=0;i<array.Length;i++)
                {
                    var original=array.GetValue(i+array.GetLowerBound(0));
                    values[i]=ScrubValue(original,secrets,depth+1,ancestors,ref remaining,path+"."+i,hints,framed,shapes);
                    sameType&=original?.GetType()==values[i]?.GetType();
                }
                if(!sameType) return values;
                var copy=Array.CreateInstance(array.GetType().GetElementType()!,array.Length);
                for(int i=0;i<values.Length;i++) copy.SetValue(values[i],i);
                return copy;
            }
            finally { ancestors.Remove(array); }
        }
        return value switch {
            null=>null,
            string text=>CarryTextShape(text,PrivacyCatalog.String(text,path,hints,secrets,framed,shapes:shapes)),
            JsonNode node when node.GetType().Assembly==typeof(JsonNode).Assembly=>MarkNative(PrivacyCatalog.Native(SafeJson(node,depth,ref remaining),path,hints,secrets,framed,shapes)),
            JsonElement element=>MarkNative(PrivacyCatalog.Native(JsonNode.Parse(element.GetRawText()),path,hints,secrets,framed,shapes)),
            double number when !double.IsFinite(number)=>PrivacyCatalog.String(number.ToString(System.Globalization.CultureInfo.InvariantCulture),path,hints,secrets,framed,shapes:shapes),
            float number when !float.IsFinite(number)=>PrivacyCatalog.String(number.ToString(System.Globalization.CultureInfo.InvariantCulture),path,hints,secrets,framed,shapes:shapes),
            bool or byte or sbyte or short or ushort or int or uint or long or ulong or float or double or decimal=>PrivacyCatalog.Context(path,hints).Payload?PrivacyCatalog.OtherMedia
                :value is not bool&&CredentialRule.LeafNumber(Convert.ToString(value,System.Globalization.CultureInfo.InvariantCulture)!,path)?Redacted:value,
            byte[]=>Redacted,
            _=>PrivacyCatalog.String(value.GetType().FullName??value.GetType().Name,path,hints,secrets,framed,shapes:shapes)
        };
    }
    private static bool IsNumericOrBool(object? value)=>value is bool or byte or sbyte or short or ushort or int or uint or long or ulong or float or double or decimal;
    // JsonValue.Create<T> can wrap arbitrary application objects. Never ask the DOM
    // to serialize them: even a public getter can block Activity.Stop indefinitely.
    private static JsonNode? SafeJson(JsonNode? node,int depth,ref int remaining)
    {
        if(depth>=64 || --remaining<0) throw new InvalidDataException("Privacy JSON limit");
        if(node is JsonObject obj)
        {
            var safe=new JsonObject();
            foreach(var pair in obj) safe[pair.Key]=SafeJson(pair.Value,depth+1,ref remaining);
            return safe;
        }
        if(node is JsonArray array)
        {
            if(array.Count>remaining) throw new InvalidDataException("Privacy JSON limit");
            var safe=new JsonArray();
            foreach(var item in array) safe.Add(SafeJson(item,depth+1,ref remaining));
            return safe;
        }
        if(node is not JsonValue value) return null;
        // TryGetValue only unboxes the stored value; it does not run its serializer.
        if(value.TryGetValue<JsonElement>(out var element))
        {
            var parsed=JsonNode.Parse(element.GetRawText());
            return element.ValueKind is JsonValueKind.Object or JsonValueKind.Array?SafeJson(parsed,depth+1,ref remaining):parsed;
        }
        if(value.TryGetValue<string>(out var text)) return JsonValue.Create(text);
        if(value.TryGetValue<bool>(out var boolean)) return JsonValue.Create(boolean);
        if(value.TryGetValue<byte>(out var u8)) return JsonValue.Create(u8);
        if(value.TryGetValue<sbyte>(out var i8)) return JsonValue.Create(i8);
        if(value.TryGetValue<short>(out var i16)) return JsonValue.Create(i16);
        if(value.TryGetValue<ushort>(out var u16)) return JsonValue.Create(u16);
        if(value.TryGetValue<int>(out var i32)) return JsonValue.Create(i32);
        if(value.TryGetValue<uint>(out var u32)) return JsonValue.Create(u32);
        if(value.TryGetValue<long>(out var i64)) return JsonValue.Create(i64);
        if(value.TryGetValue<ulong>(out var u64)) return JsonValue.Create(u64);
        if(value.TryGetValue<float>(out var f32)) return float.IsFinite(f32)?JsonValue.Create(f32):JsonValue.Create(f32.ToString(System.Globalization.CultureInfo.InvariantCulture));
        if(value.TryGetValue<double>(out var f64)) return double.IsFinite(f64)?JsonValue.Create(f64):JsonValue.Create(f64.ToString(System.Globalization.CultureInfo.InvariantCulture));
        if(value.TryGetValue<decimal>(out var number)) return JsonValue.Create(number);
        var type=value.GetType().GenericTypeArguments.FirstOrDefault();
        return JsonValue.Create(type?.FullName??Redacted);
    }
    internal static string ScrubString(string value,IEnumerable<string>? secrets=null,string path="",Dictionary<string,PrivacyCatalog.Hint>? hints=null,bool framed=true,bool shapes=true)
    {
        try
        {
            if(value.Length>PrivacyCatalog.MaxText) return Redacted;
            return PrivacyCatalog.String(value,path,hints,secrets,framed,shapes:shapes);
        }
        catch { return Redacted; }
    }
    // Scrub's public representation of a native JSON value is already a string. Keep a
    // weak type bit, not the source DOM or its contents: BASE masks, budgets, mapping and
    // projection must still see exactly WireCore.J's bytes. Ordinary JSON *text* has no bit.
    private static readonly System.Runtime.CompilerServices.ConditionalWeakTable<string,object> NativeJson=new();
    private static readonly object JsonType=new();
    private static string MarkNative(string text)
    {
        NativeJson.GetValue(text,static _=>JsonType);
        return text;
    }
    private static string RenderNative(JsonNode? node)=>MarkNative(WireCore.J(node));

    private static string CarryTextShape(string source,string result)
    {
        if(!ReferenceEquals(source,result) && source.Length>0 && result.Length>0 &&
            source[0]==result[0] && result[0] is ('{' or '[' or '"') && NativeJson.TryGetValue(source,out _)) MarkNative(result);
        return result;
    }

    // Both arguments are detached scrub results. Never inspect a host DOM, array or
    // iterator again. Carry only the representation, never a less-redacted value.
    internal static void CarryNativeShape(object? before,object? after)
    {
        if(ReferenceEquals(before,after)) return;
        if(before is string source && after is string result) CarryTextShape(source,result);
        else if(before is object[] a && after is object[] b && a.Length==b.Length)
            for(int i=0;i<a.Length;i++) CarryNativeShape(a[i],b[i]);
    }

    // Final emit. secrets is the registry snapshot the exporter already read for this batch (the same array instance for every
    // value, never a second registry read); charge charges the span's budget. Every enclosing value (a name, a key, a tag value,
    // a native JSON value as a whole) gets one PrivacyCatalog.Budget, and running out of it, or of the span's budget, replaces
    // that value with the placeholder, never the span. A text with no backslash takes none of this: it is returned as it is.
    private static string[] Final(string[]? secrets)=>secrets??[];

    private static JsonNode? EmitNode(JsonNode? node,string[] secrets,PrivacyCatalog.Budget budget)
    {
        if(node is JsonObject obj)
        {
            var result=new JsonObject();
            foreach(var (key,item) in obj)
            {
                // The key's escaped spellings are edited before the collision check.
                var name=FinalKey(key,secrets,budget);
                result[name]=result.ContainsKey(name)?JsonValue.Create(Redacted):EmitNode(item,secrets,budget);
            }
            return result;
        }
        if(node is JsonArray array)
        {
            var result=new JsonArray();
            foreach(var item in array) result.Add(EmitNode(item,secrets,budget));
            return result;
        }
        return node is JsonValue scalar && scalar.TryGetValue<string>(out var leaf)
            ?JsonValue.Create(FinalString(leaf,IsDocument(leaf),secrets,budget)):node?.DeepClone();
    }

    private static string EmitTagString(string text,string[] secrets,Action<int>? charge)
    {
        if(!text.Contains('\\') || !NativeJson.TryGetValue(text,out _)) return EmitString(text,secrets,charge);
        try
        {
            // One budget for the whole native value: a member that runs it out withholds the value, never publishes the rest.
            var before=JsonNode.Parse(text);
            var after=EmitNode(before,secrets,new PrivacyCatalog.Budget(charge));
            return JsonNode.DeepEquals(before,after)?text:RenderNative(after);
        }
        catch { return Redacted; }
    }

    private static bool IsDocument(string value)
    {
        if(!value.Contains('\\')) return false;
        try { return PrivacyJson(value) is JsonObject or JsonArray; } catch(JsonException) { return false; }
    }
    // A string leaf containing JSON is one document: its logical strings get their escaped-spelling edits in place. The
    // escaped-spelling read throws when the enclosing value's budget runs out (the caller withholds that value).
    private static string FinalString(string value,bool document,string[] secrets,PrivacyCatalog.Budget budget)
        =>document?DocumentSpellings(value,secrets,budget):FinalKey(value,secrets,budget);
    private static string FinalKey(string key,string[] secrets,PrivacyCatalog.Budget budget)
        =>PrivacyCatalog.ApplyEdits(key,PrivacyCatalog.EscapedSpellingEdits(key,secrets,budget));

    internal static string EmitString(string value,string[]? secrets=null,Action<int>? charge=null)
    {
        if(!value.Contains('\\')) return value;
        bool document=false;
        try { document=PrivacyJson(value) is JsonObject or JsonArray; } catch(JsonException) { }
        try { return FinalString(value,document,Final(secrets),new PrivacyCatalog.Budget(charge)); } catch { return Redacted; }
    }
    internal static string EmitKey(string key,string[]? secrets=null,Action<int>? charge=null)
    {
        if(!key.Contains('\\')) return key;
        try { return FinalKey(key,Final(secrets),new PrivacyCatalog.Budget(charge)); } catch { return Redacted; }
    }
    internal static object? Emit(object? value,string[]? secrets=null,Action<int>? charge=null)
    {
        if(value is string text) return EmitTagString(text,Final(secrets),charge);
        if(value is not object[] items) return value;
        // The base walk detached these arrays. Preserve the element type for
        // serializers that distinguish a string[] or jagged array from object[].
        object?[]? copy=null;
        for(int i=0;i<items.Length;i++)
        {
            var item=Emit(items[i],secrets,charge);
            if(!ReferenceEquals(item,items[i])) (copy??=(object?[])items.Clone())[i]=item;
        }
        return copy??items;
    }
    internal static Dictionary<string,object?> EmitTags(IEnumerable<KeyValuePair<string,object?>> tags,string[]? secrets=null,Action<int>? charge=null)
    {
        var result=new Dictionary<string,object?>(StringComparer.Ordinal);
        foreach(var pair in tags)
        {
            string name=EmitKey(pair.Key,secrets,charge);
            result[name]=result.ContainsKey(name)?Redacted:Emit(pair.Value,secrets,charge);
        }
        return result;
    }

    /// <summary>A JSON text document with the escaped-spelling edits of its logical strings written in place (DocumentEdits).</summary>
    private static string DocumentSpellings(string document,string[] secrets,PrivacyCatalog.Budget budget)=>
        PrivacyCatalog.ApplyEdits(document,DocumentEdits(document,secrets,budget));
    /// <summary>The escaped-spelling edits of a JSON text document's logical strings (object keys and string leaves), each read on
    /// its own and never across the document's syntax, as sorted, disjoint edits of the document's source spelling: every other
    /// byte of the document (whitespace, numbers, other strings and their escapes) is kept. A leaf that is itself a JSON document
    /// is not read whole: its own logical strings are, the same way. When the edits make two keys of one object equal, the
    /// document is read again as nodes and written as the reference writes JSON, one key kept with the placeholder as its value
    /// (one edit over the whole text). The document is valid JSON (the caller parsed it).</summary>
    private static List<PrivacyCatalog.SourceEdit> DocumentEdits(string document,string[] secrets,PrivacyCatalog.Budget budget)
    {
        var edits=new List<PrivacyCatalog.SourceEdit>();
        // One entry per open container: the keys read so far in an object (with whether that key was edited), null for an array.
        var containers=new Stack<Dictionary<string,bool>?>();
        bool collision=false;
        for(int i=0;i<document.Length;i++)
        {
            char c=document[i];
            if(c=='{') { containers.Push(new Dictionary<string,bool>(StringComparer.Ordinal)); continue; }
            if(c=='[') { containers.Push(null); continue; }
            if(c is '}' or ']') { if(containers.Count>0) containers.Pop(); continue; }
            if(c!='"') continue;
            int open=i+1,close=open;
            while(close<document.Length&&document[close]!='"') close+=document[close]=='\\'?2:1;
            if(close>=document.Length) throw new InvalidDataException("Unterminated JSON string");
            int after=close+1;
            while(after<document.Length&&document[after] is ' ' or '\t' or '\n' or '\r') after++;
            bool key=after<document.Length&&document[after]==':'&&containers.Count>0&&containers.Peek()!=null;
            var (logical,source)=JsonStringSource(document,open,close);
            List<PrivacyCatalog.SourceEdit> found;
            if(!logical.Contains('\\')) found=new List<PrivacyCatalog.SourceEdit>();
            else if(!key&&IsDocument(logical)) found=DocumentEdits(logical,secrets,budget);
            else found=PrivacyCatalog.EscapedSpellingEdits(logical,secrets,budget);
            foreach(var edit in found) edits.Add(new(source[edit.Start],source[edit.End],JsonStringText(edit.Replacement)));
            if(key)
            {
                var keys=containers.Peek()!;
                string name=PrivacyCatalog.ApplyEdits(logical,found);
                bool edited=found.Count>0;
                // Keys that were equal before any edit are left as the document wrote them.
                if(keys.TryGetValue(name,out bool earlier)) { collision|=edited||earlier; keys[name]=edited||earlier; }
                else keys[name]=edited;
            }
            i=close;
        }
        if(collision)
            return new List<PrivacyCatalog.SourceEdit> { new PrivacyCatalog.SourceEdit(0,document.Length,PrivacyText.Dumps(DocumentNode(JsonNode.Parse(document),secrets,budget))) };
        return edits;
    }
    private static JsonNode? DocumentNode(JsonNode? node,string[] secrets,PrivacyCatalog.Budget budget)
    {
        string Edit(string text)=>PrivacyCatalog.ApplyEdits(text,PrivacyCatalog.EscapedSpellingEdits(text,secrets,budget));
        string Leaf(string text)=>IsDocument(text)?DocumentSpellings(text,secrets,budget):Edit(text);
        if(node is JsonObject obj)
        {
            var result=new JsonObject();
            foreach(var (key,item) in obj)
            {
                string name=Edit(key);
                result[name]=result.ContainsKey(name)?JsonValue.Create(Redacted):DocumentNode(item,secrets,budget);
            }
            return result;
        }
        if(node is JsonArray array)
        {
            var result=new JsonArray();
            foreach(var item in array) result.Add(DocumentNode(item,secrets,budget));
            return result;
        }
        return node is JsonValue scalar && scalar.TryGetValue<string>(out var leaf)?JsonValue.Create(Leaf(leaf)):node?.DeepClone();
    }
    /// <summary>The logical text of the JSON string whose characters are document[open..close) (between its quotes), and for each
    /// logical position k the source index where character k starts (source[logical.Length] is close).</summary>
    private static (string Logical,int[] Source) JsonStringSource(string document,int open,int close)
    {
        var logical=new StringBuilder(close-open); var source=new List<int>(close-open+1);
        for(int k=open;k<close;)
        {
            source.Add(k);
            if(document[k]!='\\') { logical.Append(document[k]); k++; continue; }
            char escape=document[k+1];
            if(escape=='u')
            {
                if(k+6>close) throw new InvalidDataException("Truncated JSON escape");
                logical.Append((char)Convert.ToInt32(document.Substring(k+2,4),16)); k+=6; continue;
            }
            logical.Append(escape switch { 'b'=>'\b','f'=>'\f','n'=>'\n','r'=>'\r','t'=>'\t','"' or '\\' or '/'=>escape,
                _=>throw new InvalidDataException("Invalid JSON escape") });
            k+=2;
        }
        source.Add(close);
        return (logical.ToString(),source.ToArray());
    }
    /// <summary>A replacement written inside a JSON string's source: '"', '\' and control characters escaped (placeholders and
    /// omission markers have none, so they are written as they are).</summary>
    internal static string JsonStringText(string text)
    {
        if(!text.Any(c=>c is '"' or '\\' or < ' ')) return text;
        var output=new StringBuilder(text.Length+8);
        foreach(char c in text)
        {
            if(c is '"' or '\\') output.Append('\\').Append(c);
            else if(c<' ') output.Append("\\u").Append(((int)c).ToString("x4",System.Globalization.CultureInfo.InvariantCulture));
            else output.Append(c);
        }
        return output.ToString();
    }

    private static string[]? Snapshot(IEnumerable<string>? secrets)=>secrets==null?null:secrets as string[]??secrets.ToArray();
    internal static object ExportScrub(object value,IEnumerable<string>? secrets=null,string path="",Dictionary<string,PrivacyCatalog.Hint>? hints=null,bool framed=true)=>
        Emit(Scrub(value,secrets,path,hints,framed),Snapshot(secrets))!;
    internal static string ExportScrubString(string value,IEnumerable<string>? secrets=null,string path="",Dictionary<string,PrivacyCatalog.Hint>? hints=null,bool framed=true)=>
        EmitString(ScrubString(value,secrets,path,hints,framed),Snapshot(secrets));
    private static JsonNode? PrivacyJson(string value)
    {
        var text=value.AsSpan().TrimStart();
        return text.Length>0 && text[0] is '{' or '[' ? JsonNode.Parse(value) : null;
    }
}
